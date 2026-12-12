"""The system service: what the actions, the API and the command line all call.

Nothing here checks permissions; callers do that, through ``Core.perform`` for the API and as
the operator on the machine for the command line. A change goes in three steps:

1. :meth:`Service.plan` checks the change against the stored routes and lets Caddy and
   Tailscale validate it. Nothing is applied; this is the preview.
2. :meth:`Service.apply` runs the plan under a lock file: it changes Tailscale and loads the
   Caddy configuration, and undoes both when a step fails.
3. Only then the new routes are stored, in the caller's audited transaction. If that fails the
   outside world is put back, so the store and the running Caddy do not disagree.

Without a Caddy runtime the domain reads its stored routes and refuses every change.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd.core.context import Core
from mvd.core.domain import Health, Status
from mvd.core.paths import InsecurePathError, ensure_private_dir, ensure_private_file
from mvd.system import actions, discovery, model
from mvd.system.edge import Edge, EdgePort
from mvd.system.errors import RouteError, RuntimeFailure, StateError, SystemProblem
from mvd.system.model import Change, Route, State
from mvd.system.runtime import EXPIRY_WARNING_DAYS, CaddyRuntime, Certificate, Runtime
from mvd.system.store import Intent, Ledger

log = logging.getLogger(__name__)

ENV_CADDY = "MVD_SYSTEM_CADDY"
ENV_TAILSCALE = "MVD_SYSTEM_TAILSCALE"
ENV_DIR = "MVD_SYSTEM_DIR"
ENV_PROXY_PORT = "MVD_SYSTEM_PROXY_PORT"
ENV_PUBLIC_HTTP = "MVD_SYSTEM_PUBLIC_HTTP_PORT"
ENV_PUBLIC_HTTPS = "MVD_SYSTEM_PUBLIC_HTTPS_PORT"
DEFAULT_PROXY_PORT = 8780
DIRECTORY = "system"
LOCK_FILE = "system.lock"
LOCK_WAIT_SECONDS = 30.0
EDGE_MISMATCH = "edge_mismatch"
EDGE_ORPHAN = "edge_orphan"
RESTORE_FAILED = "restore_failed"
UNFINISHED = "unfinished_change"
RECOVERY_ACTOR = "system:recovery"
SUMMARY_MAX = 600


@dataclass(frozen=True)
class Settings:
    """Where Caddy and Tailscale are, and how the outside world is reached.

    Tests replace ``runtime``, ``edge``, ``discover`` and ``clock``.
    """

    caddy: Path | None = None
    tailscale: Path | None = None
    directory: Path | None = None
    proxy_port: int = DEFAULT_PROXY_PORT
    public_http_port: int | None = None
    public_https_port: int | None = None
    runtime: Runtime | None = None
    edge: EdgePort | None = None
    discover: Callable[[], tuple[str, list[dict[str, Any]]]] = discovery.listeners
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    lock_wait: float = LOCK_WAIT_SECONDS


def _port_setting(environ: Mapping[str, str], name: str) -> int | None:
    value = environ.get(name)
    if not value:
        return None
    if not value.isdigit() or not 1024 <= int(value) <= 65535:
        raise SystemProblem("settings_invalid", name)
    return int(value)


def settings_from_env(
    environ: Mapping[str, str], *, caddy: Path | None = None, tailscale: Path | None = None
) -> Settings:
    """The settings from the environment; a flag (``caddy``, ``tailscale``) wins.

    Raises :class:`SystemProblem` (``settings_invalid``) for a port that is not 1024-65535 or
    only one of the two public ports.
    """
    chosen_caddy = caddy or (Path(environ[ENV_CADDY]) if environ.get(ENV_CADDY) else None)
    chosen_ts = tailscale or (Path(environ[ENV_TAILSCALE]) if environ.get(ENV_TAILSCALE) else None)
    public_http = _port_setting(environ, ENV_PUBLIC_HTTP)
    public_https = _port_setting(environ, ENV_PUBLIC_HTTPS)
    if (public_http is None) != (public_https is None):
        raise SystemProblem("settings_invalid", ENV_PUBLIC_HTTPS)
    return Settings(
        caddy=chosen_caddy,
        tailscale=chosen_ts,
        directory=Path(environ[ENV_DIR]) if environ.get(ENV_DIR) else None,
        proxy_port=_port_setting(environ, ENV_PROXY_PORT) or DEFAULT_PROXY_PORT,
        public_http_port=public_http,
        public_https_port=public_https,
    )


@dataclass(frozen=True)
class Plan:
    """A reviewed change: what would happen, and the proof that the review is current."""

    id: str
    change: Change
    old: State
    new: State
    public: bool
    old_config: dict[str, Any]
    new_config: dict[str, Any]
    remove: list[dict[str, Any]]
    add: list[dict[str, Any]]
    notes: tuple[str, ...]
    diff: str

    @property
    def changed(self) -> list[Route]:
        before = self.old.by_id()
        return [r for r in self.new.routes if before.get(r.id) != r]

    @property
    def removed(self) -> list[Route]:
        kept = {r.id for r in self.new.routes}
        return [r for r in self.old.routes if r.id not in kept]

    def to_json(self) -> dict[str, Any]:
        return {
            "plan_id": self.id,
            "revision": self.old.revision,
            "new_revision": self.new.revision,
            "public": self.public,
            "changed": [r.to_json() for r in self.changed],
            "removed": [r.to_json() for r in self.removed],
            "notes": list(self.notes),
            "diff": self.diff,
        }


@dataclass(frozen=True)
class Applied:
    revision: int
    routes: int
    public: bool


@dataclass
class Journal:
    """What one apply did to Tailscale, so an undo touches exactly that and nothing else."""

    removed: list[dict[str, Any]] = field(default_factory=list)  # entries that were switched off
    added: list[dict[str, Any]] = field(default_factory=list)  # ports this call may have changed
    # Called after every change of the lists and before the change they announce, so the
    # operation intent in the store always names what may be live outside.
    save: Callable[[Journal], None] | None = None

    def persist(self) -> None:
        if self.save is not None:
            self.save(self)


def route_effects(plan: Plan) -> str:
    """Per changed or removed route: id, access and edge port (no host names); for the audit."""
    parts = [f"{r.id}:{r.access}:{r.edge_port or '-'}" for r in plan.changed]
    gone = [f"{r.id}:{r.access}:{r.edge_port or '-'}" for r in plan.removed]
    text = ""
    if parts:
        text += " changed=" + ",".join(parts)
    if gone:
        text += " removed=" + ",".join(gone)
    return text


@dataclass(frozen=True)
class Hooks:
    """How a caller makes an apply permitted and audited.

    ``authorize`` runs after the plan is known and before anything changes; ``started`` runs
    the given step (which stores the operation intent) as an audited step, before Caddy or
    Tailscale are touched; ``audited`` runs the store step as the audited action; ``failed``
    records a change that did not happen.
    """

    authorize: Callable[[Plan], None]
    started: Callable[[Plan, Callable[[], None]], None]
    audited: Callable[[Plan, Callable[[], Applied]], Applied]
    failed: Callable[[Plan, str], None]


def summary(plan: Plan) -> str:
    """What an operation intent says about its plan: revisions and route effects, no hosts."""
    text = f"revision={plan.old.revision}>{plan.new.revision} public={str(plan.public).lower()}"
    return (text + route_effects(plan))[:SUMMARY_MAX]


def plan_id(old: State, new: State) -> str:
    body = json.dumps(
        {"from": old.revision, "routes": [r.stored() for r in new.routes]}, sort_keys=True
    )
    return hashlib.sha256(body.encode()).hexdigest()[:32]


def address(route: Route, proxy_port: int) -> str:
    """Where clients reach a route, as text for the screen (not a link)."""
    match route.access:
        case model.LOCAL_HTTP:
            return f"http://{route.domain}:{proxy_port}{route.path}"
        case model.LOCAL_HTTPS:
            return f"https://{route.domain}:{proxy_port + 1}{route.path}"
        case model.PUBLIC:
            return f"https://{route.domain}{route.path}"
    return f"https://{route.domain}:{route.edge_port}{route.path}"


CERT_CACHE_SECONDS = 600.0


class SharedService:
    """One :class:`Service` per core, so the certificate cache survives between requests."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._held: tuple[Core, Service] | None = None

    def get(self, core: Core) -> Service:
        with self._lock:
            if self._held is None or self._held[0] is not core:
                self._held = (core, Service(core, self._settings))
            return self._held[1]


class Service:
    """The routes, domains and certificates of one MVD installation."""

    def __init__(self, core: Core, settings: Settings | None = None) -> None:
        self.core = core
        self._settings = settings or settings_from_env(os.environ)
        self.ledger = Ledger(core.store)
        # Certificate expiry changes slowly and reading it runs openssl per route, so health
        # reuses the last answer for a while instead of reading the store on every call.
        self._expiring: tuple[float, tuple[Route, ...], int] | None = None
        self._expiring_lock = threading.Lock()

    # -- wiring ---------------------------------------------------------------------------

    @property
    def directory(self) -> Path:
        return self._settings.directory or self.core.store.path.parent / DIRECTORY

    def runtime(self) -> Runtime | None:
        s = self._settings
        if s.runtime is not None:
            return s.runtime
        if s.caddy is None:
            return None
        return CaddyRuntime(
            self.directory, s.caddy, s.proxy_port, s.public_http_port, s.public_https_port
        )

    def _need_runtime(self) -> Runtime:
        runtime = self.runtime()
        if runtime is None:
            raise StateError("not_configured")
        return runtime

    def _edge(self) -> EdgePort:
        return self._settings.edge or Edge(self._settings.tailscale)

    def _now(self) -> datetime:
        return self._settings.clock()

    @contextmanager
    def lock(self) -> Iterator[None]:
        """One change at a time on the machine, across processes."""
        try:
            path = ensure_private_file(ensure_private_dir(self.directory) / LOCK_FILE)
            fd = os.open(path, os.O_RDWR)
        except (OSError, InsecurePathError):
            log.warning("the system lock file cannot be used")
            raise RuntimeFailure("runtime_down", "lock") from None
        deadline = time.monotonic() + self._settings.lock_wait
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StateError("busy") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)  # closing releases the lock

    # -- reading --------------------------------------------------------------------------

    def runtime_state(self) -> str:
        """``not_configured``, ``up`` or ``down``."""
        runtime = self.runtime()
        if runtime is None:
            return "not_configured"
        return "up" if runtime.ping() else "down"

    def status(self) -> dict[str, Any]:
        s = self._settings
        state = self.ledger.current()
        return {
            "configured": self.runtime() is not None,
            "runtime": self.runtime_state(),
            "revision": state.revision,
            "routes": len(state.routes),
            "rollback_available": self.ledger.previous() is not None,
            "last_apply": self.ledger.status().to_json(),
            "capabilities": {
                "tailscale": s.tailscale is not None or s.edge is not None,
                "public": s.public_http_port is not None,
            },
        }

    def routes(self) -> dict[str, Any]:
        state = self.ledger.current()
        port = self._settings.proxy_port
        return {
            "revision": state.revision,
            "rollback_available": self.ledger.previous() is not None,
            "routes": [{**r.to_json(), "address": address(r, port)} for r in state.routes],
        }

    def discovery(self) -> dict[str, Any]:
        state, rows = self._settings.discover()
        return {"state": state, "listeners": rows}

    def certificates(self) -> list[dict[str, Any]]:
        runtime = self.runtime()
        now = self._now()
        if runtime is None:
            return []
        routes = self.ledger.current().routes
        return [c.to_json(now) for c in runtime.certificates(routes, now)]

    # -- domains (a list; no DNS or registrar is touched) -----------------------------------

    def domains(self) -> list[dict[str, str]]:
        return self.ledger.domains()

    def save_domain(self, name: str, mode: str) -> dict[str, str]:
        return self.ledger.save_domain(name, mode)

    def remove_domain(self, name: str) -> None:
        self.ledger.remove_domain(name)

    # -- planning -------------------------------------------------------------------------

    def plan(self, change: Change, revision: int) -> Plan:
        """Check a change and have Caddy and Tailscale validate it. Applies nothing."""
        runtime = self._need_runtime()
        if self.ledger.status().frozen_reason is not None:
            raise StateError("frozen")
        old = self.ledger.current()
        if old.revision != revision:
            raise StateError("stale")
        if change.action == "rollback":
            previous = self.ledger.previous()
            if previous is None:
                raise StateError("no_previous")
            new = State(old.revision + 1, previous.routes)
            model.check_state(new.routes)
        else:
            new = model.propose(old, change)
        if new.routes == old.routes:
            raise StateError("nothing_changed")
        old_config = runtime.config(old)
        new_config = runtime.config(new)
        runtime.validate(new_config)
        remove, add = self._edge().plan(old, new)
        public = model.exposed(old, new)
        notes = ["validated", "own_caddy"]
        before = old.by_id()
        touched = [r for r in new.routes if before.get(r.id) != r]
        if public:
            notes.append("public")
        if any(r.access in model.EDGE_ACCESS for r in touched):
            notes.append("tailnet_name")
        if any(r.access == model.LOCAL_HTTPS for r in touched):
            notes.append("internal_ca")
        if any(r.access == model.PUBLIC for r in touched):
            notes.append("acme")
        return Plan(
            plan_id(old, new),
            change,
            old,
            new,
            public,
            old_config,
            new_config,
            remove,
            add,
            tuple(notes),
            model.diff(old, new),
        )

    # -- applying -------------------------------------------------------------------------

    def apply(
        self,
        change: Change,
        revision: int,
        *,
        plan: str | None,
        acknowledge: bool,
        actor: str,
        hooks: Hooks,
    ) -> Applied:
        """Apply a change; ``plan`` is the id of the preview the caller reviewed (if any)."""
        with self.lock():
            # A change that an earlier process announced and did not finish is undone first;
            # until that works, nothing new is accepted.
            self._reconcile_pending()
            current = self.plan(change, revision)
            if plan is not None and current.id != plan:
                raise StateError("plan_changed")
            hooks.authorize(current)  # before asking for a confirmation nobody may give
            if current.public and not acknowledge:
                raise StateError("acknowledge_public")
            # Announce the change (store and audit, one transaction) before anything outside
            # changes: after a crash the intent says what may be live.
            begun: list[int] = []
            hooks.started(
                current,
                lambda: begun.append(
                    self.ledger.begin_intent(actor, current.new.revision, summary(current))
                ),
            )
            if not begun:
                raise RuntimeError("the start hook did not store the operation intent")
            intent = begun[0]
            journal = Journal(save=lambda j: self.ledger.save_journal(intent, j.added, j.removed))
            try:
                self._execute(current, journal)
            except SystemProblem as problem:
                self.ledger.record_apply(False, problem.detail or problem.code)
                if problem.code != RESTORE_FAILED:
                    self.ledger.finish_intent(intent, "aborted")  # undone: nothing is left
                hooks.failed(current, problem.code)
                raise
            except BaseException:
                # Not a problem we know; the undo succeeded (else restore_failed was raised).
                self.ledger.record_apply(False, "unexpected")
                self.ledger.finish_intent(intent, "aborted")
                self._audit_failed(hooks, current, "unexpected")
                raise
            try:
                return hooks.audited(current, lambda: self._commit(current, actor, intent))
            except BaseException:
                self._undo_or_freeze(current, journal)
                self.ledger.finish_intent(intent, "aborted")
                self.ledger.record_apply(False, "commit")
                raise

    @staticmethod
    def _audit_failed(hooks: Hooks, plan: Plan, code: str) -> None:
        try:
            hooks.failed(plan, code)
        except Exception:  # noqa: BLE001 - auditing must not hide the original error
            log.error("the failed change could not be audited")

    def _commit(self, plan: Plan, actor: str, intent: int) -> Applied:
        # The intent is closed in the same transaction as the routes and their audit entry.
        self.ledger.commit(plan.new, actor)
        self.ledger.finish_intent(intent, "done")
        self.ledger.record_apply(True)
        return Applied(plan.new.revision, len(plan.new.routes), plan.public)

    def _execute(self, plan: Plan, journal: Journal) -> None:
        runtime = self._need_runtime()
        edge = self._edge()
        try:
            for mapping in plan.remove:
                if edge.owned_now(mapping):
                    journal.removed.append(mapping)
                    journal.persist()
                edge.change(mapping, False)  # an entry that is already gone counts as done
            runtime.load(plan.new_config)
            for mapping in plan.add:
                journal.added.append(mapping)
                journal.persist()
                try:
                    edge.change(mapping, True)
                except SystemProblem as problem:
                    if problem.code == "tailscale_port_used":
                        journal.added.pop()  # not ours: this call never touched that port
                        journal.persist()
                    raise
        except (SystemProblem, OSError) as exc:
            cause = exc.code if isinstance(exc, SystemProblem) else "runtime_down"
            self._undo_or_freeze(plan, journal)
            raise RuntimeFailure("apply_failed", cause) from None
        except BaseException:
            # Not a problem we know (a bug, an interrupt): Tailscale and Caddy may be half
            # changed, so put them back or freeze, then let the error go on.
            self._undo_or_freeze(plan, journal)
            raise

    def _undo_or_freeze(self, plan: Plan, journal: Journal) -> None:
        try:
            self._undo(plan, journal)
        except Exception:  # noqa: BLE001 - whatever went wrong, the old state is not confirmed
            log.error("the previous system configuration could not be confirmed")
            self.ledger.set_frozen(RESTORE_FAILED)
            raise RuntimeFailure("restore_failed") from None
        except BaseException:
            self.ledger.set_frozen(RESTORE_FAILED)
            raise

    def _undo(self, plan: Plan, journal: Journal) -> None:
        """Put the old Caddy configuration and Tailscale entries back (safe to repeat)."""
        runtime = self._need_runtime()
        edge = self._edge()
        for mapping in reversed(journal.added):
            edge.discard(mapping)
        runtime.load(plan.old_config)
        for mapping in reversed(journal.removed):
            if not edge.owned_now(mapping):
                edge.change(mapping, True)

    # -- unfinished changes (recovery after a crash) -----------------------------------------

    def _undo_intents(self, intents: list[Intent]) -> None:
        """Put Tailscale back as the stored routes say, for what the intents may have changed.

        The stored routes are the truth. An entry an intent may have made is switched off unless
        the stored routes want exactly that entry; an entry an intent switched off is made again
        when the stored routes still want it. Safe to repeat.
        """
        edge = self._edge()
        wanted = {m["edge_port"]: m for m in model.ingress(self.ledger.current().routes)}

        def same(a: dict[str, Any], b: dict[str, Any] | None) -> bool:
            return b is not None and (a["edge_port"], a["access"]) == (b["edge_port"], b["access"])

        for intent in reversed(intents):
            for mapping in reversed(intent.added):
                if not same(mapping, wanted.get(mapping["edge_port"])):
                    edge.discard(mapping)
            for mapping in reversed(intent.removed):
                if same(mapping, wanted.get(mapping["edge_port"])) and not edge.owned_now(mapping):
                    edge.change(mapping, True)

    def _close_intents(self, intents: list[Intent]) -> None:
        with self.core.store.atomic():
            for intent in intents:
                self.ledger.finish_intent(intent.id, "recovered")
                self.core.audit.append(
                    RECOVERY_ACTOR,
                    actions.ROUTE_APPLY,
                    f"system intent={intent.id} {intent.summary} recovered"[:900],
                    "ok",
                )

    def _unfinished(self, reason: str | None) -> None:
        """Pause changes because a change did not finish (never replaces a stricter pause)."""
        if reason is None:
            self.ledger.set_frozen(UNFINISHED)

    def _reconcile_pending(self) -> None:
        """Undo what an unfinished change left behind (call with the lock held).

        Tailscale first, then Caddy gets the stored routes. On failure changes are paused
        (``unfinished_change``) and the call raises; the intent stays pending so the next try
        starts again.
        """
        intents = self.ledger.pending_intents()
        if not intents:
            return
        try:
            runtime = self._need_runtime()
            self._undo_intents(intents)
            runtime.load(runtime.config(self.ledger.current()))
        except Exception:  # noqa: BLE001 - any failure leaves the change unfinished
            log.error("an unfinished system change could not be undone")
            self._unfinished(self.ledger.status().frozen_reason)
            raise StateError("unfinished_change") from None
        self._close_intents(intents)
        if self.ledger.status().frozen_reason == UNFINISHED:
            self.ledger.set_frozen(None)

    def revision(self) -> int:
        return self.ledger.current().revision

    def apply_as_operator(self, change: Change, *, acknowledge: bool) -> Applied:
        """Apply a change as the operator on the machine (the command line).

        There is no sign-in on this path, so it is audited as ``operator:cli``, under the
        publish action when the change makes a route public (which needs ``acknowledge``).
        """
        actor = "operator:cli"
        base = actions.ROUTE_ROLLBACK if change.action == "rollback" else actions.ROUTE_APPLY

        def action_of(plan: Plan) -> str:
            return actions.ROUTE_PUBLISH if plan.public else base

        def audited(plan: Plan, run: Callable[[], Applied]) -> Applied:
            with self.core.store.atomic():
                done = run()
                self.core.audit.append(
                    actor,
                    action_of(plan),
                    f"system revision={plan.old.revision} revision={done.revision}"
                    f" routes={done.routes} public={str(done.public).lower()}"
                    + route_effects(plan),
                    "ok",
                )
            return done

        def started(plan: Plan, record: Callable[[], None]) -> None:
            with self.core.store.atomic():
                record()
                self.core.audit.append(
                    actor,
                    action_of(plan),
                    (f"system revision={plan.old.revision} started" + route_effects(plan))[:900],
                    "ok",
                )

        def failed(plan: Plan, code: str) -> None:
            self.core.audit.append(
                actor, action_of(plan), f"system revision={plan.old.revision} {code}", "failed"
            )

        hooks = Hooks(lambda plan: None, started, audited, failed)
        return self.apply(
            change, self.revision(), plan=None, acknowledge=acknowledge, actor=actor, hooks=hooks
        )

    # -- start and stop (``mvd serve``) -----------------------------------------------------

    def start_runtime(self) -> CaddyRuntime | None:
        """Start (or adopt) the managed Caddy with the stored routes and check Tailscale.

        Returns the runtime when this call started the process, so the caller stops it at the
        end; None when there is none to stop.

        All of it runs under the same lock as an apply, so a change that commits meanwhile is
        never overwritten by the routes read before it: the stored routes are read after the
        lock is taken. When the lock cannot be taken in time the call raises ``busy`` and
        nothing is started or loaded (the server still comes up and the domain reports
        ``down``); that is safer than loading routes that may be out of date.

        A change that an earlier process announced and did not finish (an operation intent
        that is still pending) is undone first: the Tailscale entries it may have made are
        switched off, then Caddy gets the stored routes. If that fails, changes are paused
        (``unfinished_change``) and stay paused.

        Tailscale is reconciled with the stored routes next. An entry that is not as the
        routes expect pauses changes and Caddy starts without the Tailscale routes (the other
        routes keep serving). An entry of MVD's shape that no stored route accounts for pauses
        changes too. A pause from a restore that could not be confirmed stays until the
        entries are proven to match the stored routes exactly. A pause is lifted only after
        Caddy has started with the routes.
        """
        runtime = self.runtime()
        if not isinstance(runtime, CaddyRuntime):
            return None
        with self.lock():
            return self._start_locked(runtime)

    def _start_locked(self, runtime: CaddyRuntime) -> CaddyRuntime | None:
        intents = self.ledger.pending_intents()
        recovered = True
        if intents:
            try:
                self._undo_intents(intents)
            except Exception:  # noqa: BLE001 - any failure leaves the change unfinished
                log.error("an unfinished system change could not be undone")
                recovered = False
        state = self.ledger.current()
        edge = self._edge()
        mismatch = False
        if model.ingress(state.routes):
            try:
                edge.plan(state, state)
            except SystemProblem:
                mismatch = True
        readable = True
        orphans: list[int] = []
        try:
            orphans = edge.orphans(state)
        except SystemProblem as problem:
            readable = problem.code == "tailscale_off"  # no Tailscale: nothing of ours there
        before = self.ledger.status().frozen_reason
        reason: str | None = None
        lift = False
        if mismatch or orphans:
            if before == RESTORE_FAILED:
                reason = RESTORE_FAILED
            else:
                reason = EDGE_MISMATCH if mismatch else EDGE_ORPHAN
        elif not recovered:
            reason = before or UNFINISHED
        elif before is not None and not readable:
            # Any pause (a failed restore, an orphan, a mismatch) stays until the Tailscale
            # status can be read and compared.
            log.warning("changes stay paused: the Tailscale status cannot be compared")
        else:
            lift = before is not None
        if reason is not None:
            self.ledger.set_frozen(reason)  # pausing is safe at any time
        if mismatch:
            state = replace(state, routes=tuple(r for r in state.routes if r.edge_port is None))
        started = runtime.start(state)
        # Only now that Caddy runs with the stored routes is the unfinished change closed and
        # a pause lifted: a start that failed leaves both as they were.
        if intents and recovered:
            self._close_intents(intents)
        if lift:
            self.ledger.set_frozen(None)
        return runtime if started else None

    # -- health ---------------------------------------------------------------------------

    def health(self) -> Health:
        try:
            runtime = self.runtime()
        except SystemProblem:
            return Health(Status.WARNING, "a system setting is not valid")
        if runtime is None:
            # Not running a Caddy is a valid choice for an installation, not a problem.
            return Health(Status.OK, "no Caddy runtime is configured; routes are read only")
        if not runtime.ping():
            return Health(Status.DOWN, "the managed Caddy does not answer")
        last = self.ledger.status()
        if last.frozen_reason is not None:
            return Health(Status.DOWN, "changes are paused: " + last.frozen_reason)
        soon = self._expiring_count(runtime)
        if soon:
            return Health(Status.WARNING, f"{soon} certificate(s) expire within 14 days")
        if last.last_ok is False:
            return Health(Status.WARNING, "the last change was not applied")
        return Health(Status.OK)

    def _expiring_count(self, runtime: Runtime) -> int:
        routes = tuple(self.ledger.current().routes)
        with self._expiring_lock:
            clock = time.monotonic()
            cached = self._expiring
            if (
                cached is not None
                and cached[1] == routes
                and clock - cached[0] < CERT_CACHE_SECONDS
            ):
                return cached[2]
            now = self._now()
            count = sum(
                1
                for c in runtime.certificates(routes, now)
                if c.expires is not None and (c.days_left(now) or 0) <= EXPIRY_WARNING_DAYS
            )
            self._expiring = (clock, routes, count)
            return count


def check_environment(environ: Mapping[str, str]) -> None:
    """Refuse a broken system setting at start; raises :class:`SystemProblem`."""
    settings_from_env(environ)


__all__ = [
    "Applied",
    "Certificate",
    "Change",
    "Hooks",
    "Plan",
    "RouteError",
    "Service",
    "Settings",
    "SharedService",
    "address",
    "check_environment",
    "settings_from_env",
]
