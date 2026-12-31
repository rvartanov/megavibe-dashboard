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
from mvd.system.runtime import CaddyRuntime, Certificate, Runtime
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
EDGE_CONFLICT = "edge_conflict"
RESTORE_FAILED = "restore_failed"
UNFINISHED = "unfinished_change"
RECONCILE_REQUIRED = "reconcile_required"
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
    intent: int | None = None
    # True only once the undo ran to its end (or nothing had been touched yet). An intent is
    # closed as ``aborted`` only then; in every other case it stays ``pending``.
    undone: bool = False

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
        case model.PUBLIC | model.TAILNET_HTTPS:
            return f"https://{route.domain}{route.path}"
    return f"https://{route.domain}:{route.edge_port}{route.path}"


def plan_removed(old: State, new: State) -> tuple[Route, ...]:
    kept = {r.id for r in new.routes}
    return tuple(r for r in old.routes if r.id not in kept)


def _removal_only(old: State, new: State) -> bool:
    """Whether the change only takes routes with a Tailscale port away: nothing is added or
    changed, and every route that stays is exactly as it was."""
    gone = plan_removed(old, new)
    before = old.by_id()
    return (
        bool(gone)
        and all(r.edge_port is not None for r in gone)
        and all(before.get(r.id) == r for r in new.routes)
    )


def _without_edge(state: State) -> State:
    return replace(state, routes=tuple(r for r in state.routes if r.edge_port is None))


def _ports(mappings: tuple[dict[str, Any], ...]) -> list[int]:
    return [int(m["edge_port"]) for m in mappings if "edge_port" in m]


def _intent_json(intent: Intent) -> dict[str, Any]:
    """An unfinished change as the status shows it: its id and the Tailscale ports of its
    journal (never host names)."""
    return {
        "id": intent.id,
        "revision": intent.planned_revision,
        "summary": intent.summary,
        "added_ports": _ports(intent.added),
        "removed_ports": _ports(intent.removed),
    }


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
    def settings(self) -> Settings:
        return self._settings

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
            "pending_changes": len(self.ledger.pending_intents()),
            "paused": self.ledger.status().frozen_reason,
            "pending": [_intent_json(i) for i in self.ledger.pending_intents()],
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
        reason = self.ledger.status().frozen_reason
        if reason is not None and reason != EDGE_MISMATCH:
            raise StateError(RECONCILE_REQUIRED if reason == RECONCILE_REQUIRED else "frozen")
        old = self.ledger.current()
        try:
            new = self._next_state(old, change, revision)
            if reason is not None and not _removal_only(old, new):
                raise StateError("frozen")
        except SystemProblem:
            if reason is not None:
                raise StateError("frozen") from None  # paused: one answer, whatever else is wrong
            raise
        if new.routes == old.routes:
            raise StateError("nothing_changed")
        paused = reason is not None
        # While paused for a Tailscale mismatch Caddy holds only the routes without Tailscale,
        # and a change may only take Tailscale routes away: the configuration stays that small.
        old_config = runtime.config(_without_edge(old) if paused else old)
        new_config = runtime.config(_without_edge(new) if paused else new)
        runtime.validate(new_config)
        if paused:
            remove, add = self._removal_plan(old, new)
        else:
            remove, add = self._edge().plan(old, new)
        public = model.exposed(old, new)
        notes = ["validated", "own_caddy"]
        before = old.by_id()
        touched = [r for r in new.routes if before.get(r.id) != r]
        if public:
            notes.append("public")
        if paused and len(remove) < len(plan_removed(old, new)):
            notes.append("entry_left")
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

    def _next_state(self, old: State, change: Change, revision: int) -> State:
        if old.revision != revision:
            raise StateError("stale")
        if change.action == "rollback":
            previous = self.ledger.previous()
            if previous is None:
                raise StateError("no_previous")
            new = State(old.revision + 1, previous.routes)
            model.check_state(new.routes)
            return new
        return model.propose(old, change)

    def _removal_plan(
        self, old: State, new: State
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Paused for a mismatch: switch off only the entries of removed routes that are
        provably MVD's own. An entry that is foreign, changed or already gone is left alone
        (the route is only dropped from the stored routes); nothing is ever added. Needs a
        readable Tailscale status (``owned_now`` raises otherwise)."""
        edge = self._edge()
        gone = model.ingress(plan_removed(old, new))
        return [m for m in gone if edge.owned_now(m)], []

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
            journal = Journal(
                save=lambda j: self.ledger.save_journal(intent, j.added, j.removed), intent=intent
            )
            try:
                self._execute(current, journal)
            except SystemProblem as problem:
                self.ledger.record_apply(False, problem.detail or problem.code)
                if journal.undone:  # only a confirmed undo closes the intent
                    self.ledger.finish_intent(intent, "aborted")
                hooks.failed(current, problem.code)
                raise
            except BaseException:
                # Not a problem we know. The intent is closed only when the undo is confirmed
                # (an interrupt during the undo leaves it pending for the next recovery).
                self.ledger.record_apply(False, "unexpected")
                if journal.undone:
                    self.ledger.finish_intent(intent, "aborted")
                self._audit_failed(hooks, current, "unexpected")
                raise
            try:
                return hooks.audited(current, lambda: self._commit(current, actor, intent))
            except BaseException:
                if self.ledger.current().revision == current.new.revision:
                    raise  # an interrupt after the commit landed: the change stands, no undo
                code = "commit"
                try:
                    self._undo_or_freeze(current, journal)
                    self.ledger.finish_intent(intent, "aborted")
                except BaseException as undo_error:
                    code = (
                        undo_error.code if isinstance(undo_error, SystemProblem) else "unexpected"
                    )
                    if isinstance(undo_error, Exception):  # not an interrupt or a dying process
                        self.ledger.record_apply(False, code)
                        self._audit_failed(hooks, current, code)
                    raise
                self.ledger.record_apply(False, code)
                self._audit_failed(hooks, current, code)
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
        try:
            runtime = self._need_runtime()
            edge = self._edge()
        except BaseException:
            journal.undone = True  # nothing has been touched yet
            raise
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
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the old state is not confirmed
            log.error("the previous system configuration could not be confirmed")
            if isinstance(exc, RuntimeFailure) and exc.code == EDGE_CONFLICT:
                self._freeze_for(EDGE_CONFLICT)
                self._audit_conflict(journal.intent)
            else:
                self.ledger.set_frozen(RESTORE_FAILED)
            raise RuntimeFailure("restore_failed") from None
        except BaseException:
            self.ledger.set_frozen(RESTORE_FAILED)
            raise
        journal.undone = True

    def _undo(self, plan: Plan, journal: Journal) -> None:
        """Put the old Caddy configuration and Tailscale entries back (safe to repeat).

        Three phases, in this order: switch off the entries this apply made (only entries that
        are provably MVD's own), put the old Caddy configuration back, and only then switch on
        the entries this apply had switched off. When a phase fails the next ones do not run,
        so an old entry never points at a Caddy that still holds the new configuration.
        """
        runtime = self._need_runtime()
        edge = self._edge()
        try:
            for mapping in reversed(journal.added):
                edge.discard(mapping)
        except Exception:
            # Phase a failed: the candidate configuration must not stay loaded. Load what is
            # safe of the old state (best effort), skip phase c and report the failure.
            try:
                runtime.load(runtime.config(self._safe_state(edge, plan.old)))
            except Exception:  # noqa: BLE001 - the first error is the one to report
                log.error("the reduced configuration could not be loaded")
            raise
        # Phase b loads only the routes whose Tailscale entry is not contradicted by what is
        # live now; the full old state only when the entries are confirmed after phase c.
        safe = self._safe_state(edge, plan.old)
        runtime.load(plan.old_config if safe == plan.old else runtime.config(safe))
        for mapping in reversed(journal.removed):
            if not edge.owned_now(mapping):
                self._switch_on(edge, mapping)
        if safe != plan.old:
            edge.plan(plan.old, plan.old)  # raises unless every old entry is exactly as stored
            runtime.load(plan.old_config)

    @staticmethod
    def _switch_on(edge: EdgePort, mapping: dict[str, Any]) -> None:
        try:
            edge.change(mapping, True)
        except SystemProblem as problem:
            if problem.code == "tailscale_port_used":  # someone else holds the port now
                raise RuntimeFailure(EDGE_CONFLICT) from None
            raise

    def _audit_conflict(self, intent: int | None) -> None:
        label = "unknown" if intent is None else str(intent)
        try:
            self.core.audit.append(
                RECOVERY_ACTOR,
                actions.ROUTE_APPLY,
                f"system intent={label} {EDGE_CONFLICT}",
                "failed",
            )
        except Exception:  # noqa: BLE001 - auditing must not hide the original error
            log.error("the Tailscale conflict could not be audited")

    def _freeze_for(self, code: str) -> None:
        """Pause changes for a failed recovery, never replacing a stricter pause."""
        before = self.ledger.status().frozen_reason
        if code == EDGE_CONFLICT and before in (None, UNFINISHED):
            self.ledger.set_frozen(EDGE_CONFLICT)
        elif code != EDGE_CONFLICT:
            self._unfinished(before)

    # -- unfinished changes (recovery after a crash) -----------------------------------------

    def _recover(
        self, intents: list[Intent], state: State, load: Callable[[State], object]
    ) -> str | None:
        """Undo what unfinished changes left behind, in three phases (call with the lock held).

        a. switch off the Tailscale entries the intents made, only where the entry is provably
           MVD's own (exactly its proxy target and access type); anything else is left alone;
        b. restore the stored Caddy configuration with ``load``, but only the SAFE state: the
           stored routes minus those whose Tailscale entry is contradicted by what is live now
           (all Tailscale routes when Tailscale cannot be read). The caller loads the full
           state only after it has compared the entries with the stored routes. When phase a
           fails the safe state is still loaded (best effort) so that the configuration of the
           unfinished change does not stay loaded; phase c is skipped;
        c. only then switch on the entries the intents had switched off.

        Stored routes are the truth: an entry that the stored routes want exactly is never
        switched off, and one they want is made again. Safe to repeat; a phase that fails stops
        the ones after it. Returns None when all three worked, else the problem code
        (``edge_conflict`` or ``unfinished_change``); changes are then paused and the intents
        stay pending. An attempt is audited before the first external change and again with
        its outcome (``ok`` or ``failed`` with the phase and the intent).
        """
        ids = ",".join(str(i.id) for i in intents)
        step = {"phase": "start", "intent": ""}
        try:
            self._audit_recovery(f"system recovery started intents={ids}", "ok")
            step["phase"] = "a"
            try:
                self._remove_candidates(intents, step)
            except Exception:
                try:
                    load(self._safe_state(self._edge(), state))
                except Exception:  # noqa: BLE001 - the first error is the one to report
                    log.error("the reduced configuration could not be loaded")
                raise
            step["phase"] = "b"
            load(self._safe_state(self._edge(), state))
            step["phase"] = "c"
            self._restore_removed(intents, step)
        except BaseException as exc:  # audited and paused; an interrupt is passed on
            code = EDGE_CONFLICT if _is_conflict(exc) else UNFINISHED
            log.error("an unfinished system change could not be undone (phase %s)", step["phase"])
            reason = exc.code if isinstance(exc, SystemProblem) else "error"
            who = f" intent={step['intent']}" if step["intent"] else ""
            try:
                self._audit_recovery(
                    f"system recovery intents={ids}{who} failed phase={step['phase']}"
                    f" reason={reason}",
                    "failed",
                )
            except Exception:  # noqa: BLE001 - auditing must not hide the original error
                log.error("the failed recovery could not be audited")
            self._freeze_for(code)
            if not isinstance(exc, Exception):
                raise
            return code
        return None

    def _audit_recovery(self, text: str, outcome: str) -> None:
        self.core.audit.append(RECOVERY_ACTOR, actions.ROUTE_APPLY, text[:900], outcome)

    def _wanted(self) -> dict[int, dict[str, Any]]:
        return {m["edge_port"]: m for m in model.ingress(self.ledger.current().routes)}

    @staticmethod
    def _same(a: dict[str, Any], b: dict[str, Any] | None) -> bool:
        return b is not None and (a["edge_port"], a["access"]) == (b["edge_port"], b["access"])

    def _remove_candidates(self, intents: list[Intent], step: dict[str, str]) -> None:
        edge = self._edge()
        wanted = self._wanted()
        for intent in reversed(intents):
            for mapping in reversed(intent.added):
                stored = wanted.get(mapping["edge_port"])
                if self._same(mapping, stored):
                    continue
                if stored is not None and edge.owned_now(stored):
                    continue  # the entry of the stored route is live (an earlier recovery step)
                step["intent"] = str(intent.id)
                edge.discard(mapping)  # refuses (edge_conflict) what is not provably ours

    def _restore_removed(self, intents: list[Intent], step: dict[str, str]) -> None:
        edge = self._edge()
        wanted = self._wanted()
        for intent in reversed(intents):
            for mapping in reversed(intent.removed):
                if self._same(mapping, wanted.get(mapping["edge_port"])) and not edge.owned_now(
                    mapping
                ):
                    step["intent"] = str(intent.id)
                    self._switch_on(edge, mapping)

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

        The three phases of :meth:`_recover`, then the same comparison as at start: Caddy gets
        the full stored state only when every stored entry is exactly as stored, otherwise the
        reduced one, and a pause is lifted only when the comparison is clean. On failure changes
        are paused (``unfinished_change`` or ``edge_conflict``) and the call raises; the intent
        stays pending so the next try starts again.
        """
        intents = self.ledger.pending_intents()
        if not intents:
            return
        runtime = self._need_runtime()  # before anything outside changes
        state = self.ledger.current()
        loaded: list[State] = []

        def load(safe: State) -> None:
            loaded.append(safe)
            runtime.load(runtime.config(safe))

        failed = self._recover(intents, state, load)
        if failed is not None:
            raise StateError(failed)
        found = self._compare(state)
        final = self._final_state(state, found)
        if final != loaded[-1]:
            try:
                runtime.load(runtime.config(final))
            except Exception:  # noqa: BLE001 - paused as unfinished, whatever the cause
                log.error("the stored configuration could not be loaded after the recovery")
                self._unfinished(self.ledger.status().frozen_reason)
                raise StateError(UNFINISHED) from None
        self._close_intents(intents)
        self._settle(found, True, True)

    def _compare(self, state: State) -> Comparison:
        """Tailscale against the stored routes: a differing entry, entries of MVD's shape that
        no route accounts for, and whether the status could be read at all."""
        edge = self._edge()
        mismatch = False
        if model.ingress(state.routes):
            try:
                edge.plan(state, state)
            except SystemProblem:
                mismatch = True
        readable = True
        orphans: tuple[int, ...] = ()
        try:
            orphans = tuple(edge.orphans(state))
        except SystemProblem as problem:
            readable = problem.code == "tailscale_off"  # no Tailscale: nothing of ours there
        return Comparison(mismatch, orphans, readable)

    @staticmethod
    def _final_state(state: State, found: Comparison) -> State:
        """What Caddy may hold once the entries are compared: the full stored state when they
        match, else only the routes that do not use Tailscale."""
        if found.mismatch:
            return replace(state, routes=tuple(r for r in state.routes if r.edge_port is None))
        return state

    def _settle(self, found: Comparison, recovered: bool, ran: bool) -> None:
        """Set or lift the pause from a fresh comparison (never lifted without one).

        ``ran``: an unfinished change was recovered in this call (a pause from the conflict it
        met is then stale and gives way to what the comparison shows).
        """
        before = self.ledger.status().frozen_reason
        reason: str | None = None
        lift = False
        if found.mismatch or found.orphans:
            if before == RESTORE_FAILED or (before == EDGE_CONFLICT and not (ran and recovered)):
                reason = before
            else:
                reason = EDGE_MISMATCH if found.mismatch else EDGE_ORPHAN
        elif not recovered:
            reason = before or UNFINISHED
        elif before is not None and not found.readable:
            # Any pause (a failed restore, an orphan, a mismatch) stays until the Tailscale
            # status can be read and compared.
            log.warning("changes stay paused: the Tailscale status cannot be compared")
        else:
            lift = before is not None
        if reason is not None:
            if reason != before:
                self.ledger.set_frozen(reason)  # pausing is safe at any time
        elif lift:
            self.ledger.set_frozen(None)

    # -- leaving a pause without a restart ----------------------------------------------------

    def recheck(self) -> dict[str, Any]:
        """Run the comparison of the start again, now (the lock is taken here).

        An unfinished change is recovered first, exactly as before an apply (a failure pauses
        and raises, the intent stays pending). Then Tailscale is compared with the stored
        routes: when it can be read and everything matches, Caddy gets the full stored routes
        and a pause is lifted; otherwise the pause is kept or set to what the comparison shows
        and Caddy keeps only the routes without Tailscale. Nothing in Tailscale is changed
        except by the recovery, under its ownership rules.
        """
        runtime = self._need_runtime()
        with self.lock():
            self._reconcile_pending()
            state = self.ledger.current()
            found = self._compare(state)
            clean = not (found.mismatch or found.orphans)
            # Never an early return while any pause is set (``reconcile_required`` included):
            # Caddy is loaded with the stored routes first, the pause is lifted only after that.
            if clean and self.ledger.status().frozen_reason is None:
                return {"paused": None, "readable": found.readable}
            try:
                runtime.load(runtime.config(self._final_state(state, found)))
            except SystemProblem:
                if not clean:
                    self._settle(found, True, False)  # pausing is safe at any time
                raise
            except Exception:  # noqa: BLE001 - whatever the cause, the pause stays
                log.error("the stored configuration could not be loaded at the recheck")
                if not clean:
                    self._settle(found, True, False)
                raise RuntimeFailure("runtime_down") from None
            self._settle(found, True, False)
            return {"paused": self.ledger.status().frozen_reason, "readable": found.readable}

    def abandon(
        self, intent_id: int, audit: Callable[[str, Callable[[], None]], None]
    ) -> dict[str, Any]:
        """Give up an unfinished change without undoing it (the lock is taken here).

        Only a pending intent. Tailscale and Caddy are NOT touched: whatever the change left
        behind stays, and the operator is responsible for it. ``audit(detail, mark)`` must
        run ``mark`` (which closes the intent as ``abandoned``) together with an audit entry.
        Afterwards Tailscale is compared with the stored routes: what the comparison shows
        (``edge_mismatch``, ``edge_orphan``) becomes the pause. A pause is never lifted here;
        a clean comparison leaves it for :meth:`recheck`, which also loads the full routes.
        Abandoning with no pause set (a crash may have left a candidate loaded in Caddy)
        pauses changes as ``reconcile_required`` in the same transaction as the audit entry;
        a recheck loads the stored routes into Caddy and lifts it. An earlier pause stays.
        """
        with self.lock():
            pending = self.ledger.pending_intents()
            intent = next((i for i in pending if i.id == intent_id), None)
            if intent is None:
                raise StateError("intent_not_pending")
            shown = _intent_json(intent)
            detail = (
                f"intent={intent.id} {intent.summary} added_ports={shown['added_ports']}"
                f" removed_ports={shown['removed_ports']}"
            )
            before = self.ledger.status().frozen_reason

            def mark() -> None:
                self.ledger.finish_intent(intent.id, "abandoned")
                if before is None:  # a stricter or earlier pause is kept as it is
                    self.ledger.set_frozen(RECONCILE_REQUIRED)

            audit(detail[:900], mark)
            found = self._compare(self.ledger.current())
            if found.mismatch or found.orphans:
                self._settle(found, len(pending) == 1, True)
            return {**shown, "paused": self.ledger.status().frozen_reason}

    def abandon_as_operator(self, intent_id: int) -> dict[str, Any]:
        """Abandon as the operator on the machine (the command line): audited as
        ``operator:cli`` under ``system.intent.abandon``."""

        def audit(detail: str, mark: Callable[[], None]) -> None:
            with self.core.store.atomic():
                mark()
                self.core.audit.append(
                    "operator:cli", actions.INTENT_ABANDON, f"system {detail}"[:900], "ok"
                )

        return self.abandon(intent_id, audit)

    def recheck_as_operator(self) -> dict[str, Any]:
        """Recheck as the operator on the machine (the command line), audited."""
        actor = "operator:cli"
        self.core.audit.append(actor, actions.ROUTE_RECHECK, "system recheck started", "ok")
        try:
            done = self.recheck()
        except SystemProblem as problem:
            self.core.audit.append(
                actor, actions.ROUTE_RECHECK, f"system recheck {problem.code}", "failed"
            )
            raise
        self.core.audit.append(
            actor, actions.ROUTE_RECHECK, f"system recheck paused={done['paused']}", "ok"
        )
        return done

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
        that is still pending) is undone first, in three phases: the Tailscale entries it
        made are switched off (only entries that are provably MVD's own), Caddy is started or
        adopted with the stored routes, and only then the entries it had switched off are
        made again. If that fails, changes are paused (``unfinished_change``, or
        ``edge_conflict`` for an entry that is not MVD's) and stay paused.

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
        state = self.ledger.current()
        recovered = True
        begun: list[bool] = []
        loaded: list[State] = []
        try:
            if intents:
                # Phase b of the recovery is the start (or the adoption) of Caddy with the stored
                # routes; it runs after the candidate entries are gone and before any are
                # restored. Caddy is started with the routes whose Tailscale entry is not
                # contradicted by what is live at that moment (after phase a): never a backend
                # behind a foreign entry.
                def start_safely(safe: State) -> None:
                    loaded.append(safe)
                    begun.append(runtime.start(safe))

                recovered = self._recover(intents, state, start_safely) is None
            found = self._compare(state)
            final = self._final_state(state, found)
            if not begun:
                begun.append(runtime.start(final))
            elif final != loaded[0]:  # only a state proven to match (or smaller) is ever loaded
                try:
                    runtime.load(runtime.config(final))
                except SystemProblem as exc:
                    # The safe routes keep serving (sign-in may be one) and the change stays
                    # unfinished: a recheck completes it.
                    log.error("the stored routes could not all be loaded (%s)", exc.code)
                    self._freeze_for(UNFINISHED)
                    return runtime if begun[0] else None
            # Only now that Caddy runs with the stored routes is the unfinished change closed and
            # a pause lifted: a start that failed leaves both as they were.
            if intents and recovered:
                self._close_intents(intents)
            self._settle(found, recovered, bool(intents))
        except BaseException:
            if any(begun):  # nobody gets the runtime, so nobody else would ever stop it
                runtime.stop()
            raise
        return runtime if begun[0] else None

    @staticmethod
    def _safe_state(edge: EdgePort, state: State) -> State:
        """The state without the routes whose edge port holds an entry that is not exactly as
        the route wants it (another access type, another target, another service). A port with
        no entry is fine: nothing is exposed there. When Tailscale cannot be read, every route
        that needs it is left out."""
        wanted = model.ingress(state.routes)
        if not wanted:
            return state
        try:
            bad = edge.contradicted_ports(wanted)  # one status snapshot for all of them
        except SystemProblem:
            return replace(state, routes=tuple(r for r in state.routes if r.edge_port is None))
        return replace(state, routes=tuple(r for r in state.routes if r.edge_port not in bad))

    # -- health ---------------------------------------------------------------------------

    def health(self) -> Health:
        try:
            runtime = self.runtime()
        except SystemProblem:
            return Health(Status.WARNING, "a system setting is not valid")
        if self.ledger.pending_intents():  # no lock: reading the table is enough
            return Health(Status.DOWN, "an unfinished change waits for recovery")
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
            return Health(Status.WARNING, f"{soon} certificate(s) expire soon or have expired")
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
                1 for c in runtime.certificates(routes, now) if c.state in ("expiring", "expired")
            )
            self._expiring = (clock, routes, count)
            return count


@dataclass(frozen=True)
class Comparison:
    """What Tailscale shows against the stored routes."""

    mismatch: bool
    orphans: tuple[int, ...]
    readable: bool


def _is_conflict(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeFailure) and exc.code == EDGE_CONFLICT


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
