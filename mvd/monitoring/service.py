"""The monitoring service: what the actions, the API and the command line all call.

Nothing here checks permissions; callers do that, through ``Core.perform`` for the API and
as the operator on the machine for the command line. The methods that write
(:meth:`Service.apply`, :meth:`Service.record`, :meth:`Service.close_incident`) are meant to
run inside one transaction, so they commit together with their audit entry. Events and mail
go out afterwards, in :meth:`Service.deliver`, so nothing is announced that was rolled back.
"""

from __future__ import annotations

import fcntl
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from mvd.core import mail as core_mail
from mvd.core.care import Care, agents_first, since
from mvd.core.context import Core
from mvd.core.domain import Health
from mvd.core.domain import Status as Health_
from mvd.core.identity import Kind as PrincipalKind
from mvd.core.identity import Principal
from mvd.core.machine_checks import with_agent
from mvd.core.paths import ensure_private_file
from mvd.core.settings import (
    ADDRESS,
    LANGUAGE,
    QUIET_END,
    QUIET_START,
    TIMEZONE,
    Source,
    TopicStatus,
)
from mvd.monitoring import engine, first, notify, runner
from mvd.monitoring.actions import INCIDENT_READ
from mvd.monitoring.catalog import AlreadyInDatabase, Catalog, ImportReport, OtherList
from mvd.monitoring.devices import TYPE as DEVICE
from mvd.monitoring.devices import Devices
from mvd.monitoring.editor import EditError, Editor, Merge
from mvd.monitoring.model import Observation, ObservationError, Status, worst
from mvd.monitoring.monitors import (
    AGENT_EDITABLE,
    PULL,
    PUSH,
    PullType,
    known_types,
    repository,
    usage,
    validate,
)
from mvd.monitoring.monitors.common import setting_int
from mvd.monitoring.registry import (
    ADDRESSES,
    Check,
    Registry,
    RegistryError,
    System,
    digest,
    load,
    read_file,
    without_keys,
)
from mvd.monitoring.rules import Event, Policy, in_quiet_hours
from mvd.monitoring.runner import SILENCE_SOURCES, Measured, Outcome
from mvd.monitoring.store import CHANGED, MOST_OPEN, RECOVERY_ACTOR, Incident, Ledger, Notice
from mvd.monitoring.visits import SiteVisits

log = logging.getLogger(__name__)

ENV_REGISTRY = "MVD_MONITORING_REGISTRY"
ENV_TIMEZONE = "MVD_MONITORING_TIMEZONE"
ENV_RECIPIENT = "MVD_MONITORING_MAIL_RECIPIENT"
# Settings > Notices: the people who get the notices (default: the maintainer).
RECIPIENTS = "monitoring.notices.recipients"
# Settings > AI services: a key per provider, only for reading the usage (type `usage`).
USAGE_KEYS = {name: f"monitoring.ai.{name}_key" for name in usage.PROVIDERS}
MAX_REASON = 500
ORDER = [Status.FAILED, Status.UNKNOWN, Status.DEGRADED, Status.HEALTHY]

# One pass of the checks at a time on the machine: a lock file next to the store, so the
# timer process, the API and any other worker exclude each other.
LOCK_FILE = "monitoring.lock"
# The history views (the Argos page design): incidents of the last week on the timeline,
# 90 days of uptime per system, the latest measurements and a day of response times.
TIMELINE_DAYS = 7
TIMELINE_MAX = 12
UPTIME_DAYS = 90
LATEST_MAX = 8
RESPONSE_MAX = 5000
# How long the command line waits for a pass that is already going.
LOCK_WAIT_SECONDS = 30.0
# Pushed observations of one check come at most this often (or interval / 10, if longer).
MIN_PUSH_SPACING = 10
# The title of a push per kind of notice.
PUSH_TITLES = {"recovered": "push.event.recovered", "reminder": "push.event.still"}
# A notice claimed for sending but never finished (a crash) is free again after this long.
CLAIM_STALE = timedelta(minutes=10)
# The scheduled run comes every minute; past this the page says monitoring has stopped.
RUNNER_STOPPED = timedelta(minutes=10)
# Trying a check: how many at a time in this process, and how long one may wait.
TRY_SECONDS = 30.0
_TRIES = threading.BoundedSemaphore(3)


class NotConfigured(LookupError):
    """No registry is configured."""


class UnknownCheck(LookupError):
    """The registry has no check with this id."""


class UnknownSystem(LookupError):
    """The registry has no system with this id."""


class UnknownIncident(LookupError):
    """There is no incident with this id."""


class NotPushCheck(ValueError):
    """Only a check of a push type takes observations from outside."""


class AlreadyClosed(ValueError):
    """The incident is closed already."""


class Busy(RuntimeError):
    """A pass of the checks is already running."""


class TooSoon(RuntimeError):
    """A pushed observation came sooner after the previous one than the check allows."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TooManyTries(TooSoon):
    """Enough checks are being tried already."""


class BadTimezone(ValueError):
    """``MVD_MONITORING_TIMEZONE`` does not name a time zone."""


@dataclass(frozen=True)
class Settings:
    """Where the registry is and how the outside world is reached. Tests replace the parts."""

    registry: Path | None = None
    pull: Mapping[str, PullType] = field(default_factory=lambda: PULL)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    environ: Mapping[str, str] | None = None
    send: Callable[[notify.Mail, notify.MailConfig], None] = notify.send
    lock_wait: float = LOCK_WAIT_SECONDS
    batch_seconds: float = runner.BATCH_SECONDS
    # How the `github` type reaches a repository; the app fills it in (another domain's work).
    github: Callable[[Core, str, float], AbstractContextManager[repository.Connection]] | None = (
        None
    )
    # Who is on a problem, with the words for who may read them; the app fills it in from the
    # cases and the tasks. Without it nobody ever is.
    on_it: Callable[[Core, int, list[Principal]], Care] | None = None


@dataclass(frozen=True)
class Batch:
    """Measured checks together with the registry they were measured against."""

    registry: Registry
    now: datetime
    measured: list[Measured]


@dataclass(frozen=True)
class Delivery:
    """What happened to the notices of one pass: ``sent``, ``failed`` or ``none``."""

    mail: str = "none"
    error: str | None = None


def load_registry(path: Path) -> Registry:
    """Read and validate a registry file; raises :class:`RegistryError`."""
    registry = load(path, known_types())
    validate(registry)
    return registry


def policy_from(environ: Mapping[str, str]) -> Policy:
    """The notice policy for an environment; :class:`BadTimezone` for an unknown time zone."""
    zone = environ.get(ENV_TIMEZONE)
    if not zone:
        return Policy()
    try:
        return Policy(timezone=zone)
    except (KeyError, ValueError, OSError):  # unknown key (a KeyError), malformed key, no data
        raise BadTimezone(f"{ENV_TIMEZONE} is not a known time zone") from None


def check_environment(environ: Mapping[str, str]) -> None:
    """Refuse a broken monitoring setting at start; raises :class:`BadTimezone`."""
    policy_from(environ)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _after(text: str, cutoff: datetime) -> bool:
    return _moment(text) >= cutoff


class Service:
    def __init__(self, core: Core, settings: Settings | None = None) -> None:
        self.core = core
        self.settings = settings or Settings()
        self.ledger = Ledger(core.store)
        self.catalog = Catalog(core.store)

    # -- configuration ------------------------------------------------------------

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self.settings.environ is None else self.settings.environ

    def registry_path(self) -> Path | None:
        if self.settings.registry is not None:
            return self.settings.registry
        value = self.environ.get(ENV_REGISTRY)
        return Path(value) if value else None

    def file_registry(self) -> Registry | None:
        """The registry file, read afresh; None when none is configured."""
        path = self.registry_path()
        return None if path is None else load_registry(path)

    def registry(self) -> Registry | None:
        """What is watched: the database once the file was imported, until then the file
        (read afresh); None when there is neither."""
        found = self.catalog.read()
        return self.file_registry() if found is None else found

    def registry_source(self) -> str:
        """``database``, ``file`` or ``none``."""
        if self.catalog.active():
            return "database"
        return "none" if self.registry_path() is None else "file"

    def registry_state(self) -> dict[str, Any]:
        """Where the registry is, whether a file is (still) configured, and its size."""
        registry = self.registry()
        return {
            "source": self.registry_source(),
            "file": self.registry_path() is not None,
            "systems": 0 if registry is None else len(registry.systems),
            "checks": 0 if registry is None else len(registry.checks),
        }

    def preview_import(self) -> ImportReport:
        """What :meth:`import_registry` would do; changes nothing."""
        return self._import_report(self._file_to_import(), applied=False)

    def import_registry(self, by: str) -> ImportReport:
        """Move the registry file into the database, once and whole. Run inside one
        transaction. Refused (:class:`OtherList`) when the scheduled run uses another list."""
        registry = self._file_to_import()
        report = self._import_report(registry, applied=True)
        if not report.same_as_last_run:
            raise OtherList
        self.catalog.fill(registry, by, self.now())
        return report

    def _file_to_import(self) -> Registry:
        if self.catalog.active():
            raise AlreadyInDatabase
        registry = self.file_registry()
        if registry is None:
            raise NotConfigured("no registry is configured")
        return registry

    def _import_report(self, registry: Registry, *, applied: bool) -> ImportReport:
        used = self.ledger.last_registry()
        return ImportReport(
            applied,
            len(registry.systems),
            len(registry.checks),
            used == digest(registry) or (used is None and self.ledger.last_generated() is None),
        )

    def require_registry(self) -> Registry:
        registry = self.registry()
        if registry is None:
            raise NotConfigured("no registry is configured")
        return registry

    # -- editing (plan step 17) ----------------------------------------------------

    def editor(self) -> Editor:
        has_file = self.registry_path() is not None
        return Editor(self.catalog, self.ledger, self.settings.pull, has_file, self.machines)

    def machines(self) -> list[str]:
        """The machines with an agent of this MVD, which can measure a check."""
        return with_agent(self.core.identities.all())

    def pause(self, check_id: str, until: datetime | None) -> Check:
        return self.editor().pause(check_id, until, self.now())

    def try_check(self, check: Check) -> Observation:
        """Measure a check that is not stored; touches the network, stores nothing."""
        kind = self._pull()[check.type]
        default = next((f.default for f in kind.fields if f.name == "timeout_seconds"), None)
        if default is not None:
            wanted = float(check.settings.get("timeout_seconds", default))
            short = {**check.settings, "timeout_seconds": min(wanted, TRY_SECONDS)}
            check = replace(check, settings=short)
        # A silent address holds a worker until the timeout: never let tries take them all.
        if not _TRIES.acquire(blocking=False):
            raise TooManyTries("other checks are being tried, wait a moment", 5)
        try:
            return kind.run(check, self.now())
        except Exception as exc:  # noqa: BLE001 - as in a round: the fault is the result
            log.warning("a tried check failed to run: %s", type(exc).__name__)
            raise EditError("invalid", "the check could not run") from None
        finally:
            _TRIES.release()

    def merge_file(self, path: Path, by: str, *, apply: bool) -> Merge:
        """Add or replace the systems and checks of a file (``mvd monitoring merge``)."""
        return self.editor().merge(read_file(path), by=by, at=self.now(), apply=apply)

    def check_json(self, check: Check, *, whole: bool) -> dict[str, Any]:
        """A check with its settings; without ``whole`` no sign-in or key in an address."""
        settings = {
            name: value if whole or name not in ADDRESSES else without_keys(value)
            for name, value in check.settings.items()
        }
        paused = check.paused_until if check.paused(self.now()) else None
        return {
            "id": check.id,
            "system": check.system,
            "type": check.type,
            "via": check.via,
            "interval_seconds": check.interval_seconds,
            "severity": check.severity,
            "settings": settings,
            "paused_until": None if paused is None else _iso(paused),
        }

    def listing(self, *, whole: bool) -> dict[str, Any]:
        """Everything the Checks tab needs: systems, checks, and per type its fields."""
        registry = self.registry() or Registry({}, {})
        types = [
            {"type": name, "fields": [f.to_json() for f in kind.fields]}
            for name, kind in self.settings.pull.items()
            if kind.fields and not any(f.required and f.server_only for f in kind.fields)
        ]
        pushed = [
            {"type": name, "fields": [f.to_json() for f in kind.fields]}
            for name, kind in PUSH.items()
        ]
        # What an agent measures can only be added when there is one.
        machines = self.machines() if whole else []
        measured = [
            {"type": name, "fields": [f.to_json() for f in kind.fields], "agent": True}
            for name, kind in AGENT_EDITABLE.items()
            if machines or any(c.type == name for c in registry.checks.values())
        ]
        return {
            **self.registry_state(),
            "can_manage": whole,
            "systems": [system_json(s) for s in registry.systems.values()],
            "checks": [self.check_json(c, whole=whole) for c in registry.checks.values()],
            "types": [*types, *pushed, *measured],
            "machines": machines,
        }

    def policy(self) -> Policy:
        """The notice policy: the server time zone and quiet hours of Settings > General
        (ADR 0011); ``MVD_MONITORING_TIMEZONE`` in this service's environment still wins."""
        found = policy_from(self.environ)
        settings = self.core.settings
        try:
            start = day_time.fromisoformat(settings.text(QUIET_START) or "23:00")
            end = day_time.fromisoformat(settings.text(QUIET_END) or "08:00")
        except ValueError:
            start, end = found.quiet_start, found.quiet_end
        zone = found.timezone if self.environ.get(ENV_TIMEZONE) else None
        try:
            return replace(
                found,
                quiet_start=start,
                quiet_end=end,
                timezone=zone or settings.text(TIMEZONE) or found.timezone,
            )
        except (KeyError, ValueError, OSError):
            raise BadTimezone("the server time zone is not a known time zone") from None

    def devices(self) -> Devices:
        return Devices(self.core.store, self.now, self.editor)

    def visits(self) -> SiteVisits:
        return SiteVisits(self.core.store, self.now, lambda: self.policy().timezone)

    def setup(self) -> list[TopicStatus]:
        """The Settings status line of monitoring's notices. Never an address, a path or a
        secret. Its scheduled run is a background job (:data:`mvd.monitoring.JOBS`)."""
        state = self.mail_state()
        if state == "configured" and self.legacy_mail():
            notices = TopicStatus("notices", "works", "settings.status.notices.legacy")
        elif state == "configured" and self.picked_unreachable():
            # The notices still go out (to the maintainer), but not to whom was picked.
            notices = TopicStatus("notices", "problem", "settings.status.notices.fallback")
        elif state == "configured":
            count = str(len(self.recipients()))
            notices = TopicStatus(
                "notices", "works", "settings.status.notices.works", values={"count": count}
            )
        elif state == "broken" and not self.legacy_mail():
            notices = TopicStatus("notices", "problem", "settings.status.notices.nobody")
        elif state == "broken":
            notices = TopicStatus("notices", "problem", "settings.status.notices.broken")
        else:
            notices = TopicStatus("notices", "not_set_up", "settings.status.notices.none")
        held = sum(self.core.settings.resolved(key).present for key in USAGE_KEYS.values())
        if held:
            services = TopicStatus(
                "ai", "works", "settings.status.ai.keys", values={"count": str(held)}
            )
        else:
            services = TopicStatus("ai", "not_used", "settings.status.ai.none")
        return [notices, services]

    # -- notices: who and how --------------------------------------------------------

    def legacy_mail(self) -> bool:
        """Whether monitoring's own older mail settings are set (they win, unchanged)."""
        env = self.environ
        return bool(env.get(notify.PREFIX + "SMTP_HOST") or env.get(notify.PREFIX + "MAIL_FILE"))

    def recipients(self) -> list[str]:
        """The addresses the notices go to: the older address set on the server, else the
        confirmed addresses of the people on Settings > Notices, else the maintainer's. When
        none of the people picked can be reached, the maintainer gets them (and the card
        says so: :meth:`picked_unreachable`)."""
        legacy = self.environ.get(ENV_RECIPIENT, "").strip()
        found = self.core.settings.resolved(RECIPIENTS)
        if not legacy and found.source is Source.ENVIRONMENT:
            legacy = str(found.value or "")
        if legacy:
            return [a.strip() for a in legacy.split(",") if a.strip()]
        addresses = self._addresses(self._picked())
        if not addresses:
            maintainer = self.core.permissions.first_administrator()
            addresses = self._addresses([maintainer] if maintainer else [])
        return addresses

    def _picked(self) -> list[str]:
        """The people picked on Settings > Notices (none when set on the server)."""
        found = self.core.settings.resolved(RECIPIENTS)
        if found.source is Source.ENVIRONMENT or not isinstance(found.value, list):
            return []
        return [i for i in found.value if isinstance(i, str)]

    def _addresses(self, ids: list[str]) -> list[str]:
        addresses: list[str] = []
        for principal_id in ids:
            who = self.core.identities.get(principal_id)
            if who is None or not who.active or who.kind is not PrincipalKind.PERSON:
                continue
            address = self.core.credentials.confirmed_address(principal_id)
            if address and address not in addresses:
                addresses.append(address)
        return addresses

    def picked_unreachable(self) -> bool:
        """People were picked on Settings > Notices, but none of them can be reached (left,
        or no confirmed mail address any more): the notices go to the maintainer instead."""
        if self.environ.get(ENV_RECIPIENT, "").strip():
            return False
        picked = self._picked()
        return bool(picked) and not self._addresses(picked)

    def status_link(self) -> str | None:
        """The link in a notice: the Monitoring page at the address of this MVD (Settings >
        General). The older ``MVD_MONITORING_STATUS_URL`` goes with monitoring's own older
        mail settings (:func:`notify.config_from_environment`)."""
        address = self.core.settings.text(ADDRESS)
        if not address:
            return None
        return address.rstrip("/") + "/" + notify.PAGE

    def mail_configs(self) -> list[notify.MailConfig] | None:
        """One mail setting per recipient, or None when no mail is set up. Raises
        :class:`notify.NotifyError` for settings that are set but cannot work."""
        if self.legacy_mail():
            config = notify.config_from_environment(self.environ)
            return None if config is None else [config]
        found = core_mail.MailSettings.from_settings(self.core.settings)
        if found is None:
            return None
        addresses = self.recipients()
        if not addresses:
            raise notify.NotifyError("nobody to send notices to")
        language = self.core.settings.text(LANGUAGE) or notify.DEFAULT_LANGUAGE
        link = self.status_link()
        return [
            notify.MailConfig(
                host=found.host,
                port=found.port,
                user=found.user,
                sender=found.sender,
                recipient=address,
                password_file=found.password_file,
                status_page=link,
                language=language,
                security=found.security,
                password_reader=found.password_reader,
            )
            for address in addresses
        ]

    def check_environment(self) -> None:
        """Refuse a broken setting at start, with a plain error; raises :class:`BadTimezone`."""
        self.policy()

    @contextmanager
    def run_lock(self, wait: float = 0.0) -> Iterator[None]:
        """Hold the machine-wide lock for one pass; :class:`Busy` when it stays taken
        for ``wait`` seconds (0: do not wait)."""
        path = ensure_private_file(self.core.store.path.parent / LOCK_FILE)
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | os.O_CLOEXEC)
        try:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Busy("a run is already going") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def now(self) -> datetime:
        return self.settings.clock()

    # -- reading ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """The tree with the current state per node, and the open incidents."""
        registry = self.registry()
        now = self.now()
        if registry is None:
            return {
                "configured": False,
                "generated_at": _iso(now),
                "last_run_at": None,
                "last_checked_at": None,
                "runner_stopped": False,
                "mail": self.mail_state(),
                "status": Status.UNKNOWN.value,
                "counts": {s.value: 0 for s in Status},
                "incidents": [],
                "timeline": [],
                "tree": [],
            }
        open_incidents = self.ledger.open_incidents()
        by_check = {i.check_id: i.id for i in open_incidents}
        checks: dict[str, list[dict[str, Any]]] = {sid: [] for sid in registry.systems}
        for check in registry.checks.values():
            obs = self.ledger.latest(check.id, now)
            # What a machine that may be away said last still counts, with its own time.
            away = obs is not None and now - obs.observed_at <= check.away
            stale = obs is not None and not away and obs.is_stale(now)
            status = Status.UNKNOWN if obs is None or stale else obs.status
            entry: dict[str, Any] = {
                "id": check.id,
                "type": check.type,
                "via": check.via,
                "target": target_of(check),
                "link": repository.link(check),
                "interval_seconds": check.interval_seconds,
                "severity": check.severity,
                "status": status.value,
                "summary": {"en": "", "nl": ""},
                "observed_at": None,
                "stale": stale,
                "measured": obs is not None,
                "metrics": {},
                "facts": {},
                "incident": by_check.get(check.id),
                "paused_until": _iso(check.paused_until)
                if check.paused_until is not None and check.paused(now)
                else None,
            }
            if obs is not None:
                entry["summary"] = {"en": obs.summary_en, "nl": obs.summary_nl}
                entry["observed_at"] = _iso(obs.observed_at)
                entry["metrics"] = dict(obs.metrics)
                entry["facts"] = dict(obs.facts)
            checks[check.system].append(entry)

        children: dict[str | None, list[str]] = {}
        for sid, system in registry.systems.items():
            children.setdefault(system.parent, []).append(sid)

        def node(sid: str) -> dict[str, Any]:
            system = registry.systems[sid]
            kids = [node(k) for k in sorted(children.get(sid, []))]
            own = sorted(checks[sid], key=lambda c: (ORDER.index(Status(c["status"])), c["id"]))
            counts = {s.value: 0 for s in Status}
            for c in own:
                if c["paused_until"] is None:
                    counts[c["status"]] += 1
            for k in kids:
                for s, n in k["counts"].items():
                    counts[s] += n
            statuses = [Status(s) for s, n in counts.items() for _ in range(n)]
            return {
                "id": sid,
                "kind": system.kind,
                "name": system.name,
                "status": worst(statuses).value,
                "counts": counts,
                "checks": own,
                "children": kids,
            }

        tree = [node(sid) for sid in sorted(children.get(None, []))]
        total = {s.value: 0 for s in Status}
        for top in tree:
            for s, n in top["counts"].items():
                total[s] += n
        beat = self.ledger.last_beat()
        checked = self.ledger.last_generated()
        return {
            "configured": True,
            "generated_at": _iso(now),
            "last_run_at": _iso(beat) if beat else None,
            "last_checked_at": _iso(checked) if checked else None,
            # No heartbeat at all, or an old one, while there is something to measure.
            "runner_stopped": bool(registry.checks)
            and (beat is None or now - beat > RUNNER_STOPPED),
            "mail": self.mail_state(),
            "status": worst([Status(s) for s, n in total.items() for _ in range(n)]).value,
            "counts": total,
            "incidents": self._incident_rows(open_incidents, registry, now),
            "timeline": self.timeline(registry, now),
            "tree": tree,
        }

    def timeline(self, registry: Registry, now: datetime) -> list[dict[str, Any]]:
        """Incidents opened, recovered or closed by hand in the last week, newest first.

        An event outside the week is left out, also when the other end of its incident falls
        inside it. A closing by hand is not a recovery: it carries no status.
        """
        cutoff = now - timedelta(days=TIMELINE_DAYS)
        events: list[dict[str, Any]] = []
        for incident in self.ledger.incidents_since(cutoff):
            system = registry.systems.get(incident.system_id)
            base = {
                "incident": incident.id,
                "check": incident.check_id,
                "system": incident.system_id,
                "system_name": system.name if system else None,
            }
            if _after(incident.opened_at, cutoff):
                events.append(
                    {
                        **base,
                        "at": incident.opened_at,
                        "event": "opened",
                        "status": incident.opened_status.value,
                    }
                )
            if incident.closed_at is not None and _after(incident.closed_at, cutoff):
                recovered = incident.closed_by == RECOVERY_ACTOR
                events.append(
                    {
                        **base,
                        "at": incident.closed_at,
                        "event": "recovered" if recovered else "closed",
                        "status": "healthy" if recovered else None,
                    }
                )
        events.sort(key=lambda e: _moment(e["at"]), reverse=True)
        return events[:TIMELINE_MAX]

    def history(self, system_id: str) -> dict[str, Any]:
        """One system and everything under it: uptime per day, a day of response times of
        its most important http check, and the latest measurements."""
        registry = self.require_registry()
        if system_id not in registry.systems:
            raise UnknownSystem(system_id)
        now = self.now()
        below = {system_id} | {
            sid for sid in registry.systems if system_id in registry.ancestors(sid)
        }
        checks = sorted(
            (c for c in registry.checks.values() if c.system in below), key=lambda c: c.id
        )
        ids = [c.id for c in checks]
        first = (now - timedelta(days=UPTIME_DAYS - 1)).astimezone(UTC)
        counts = self.ledger.daily(ids, first)
        days: list[dict[str, Any]] = []
        up = total = 0
        for i in range(UPTIME_DAYS):
            day = (first + timedelta(days=i)).strftime("%Y-%m-%d")
            c = counts.get(day, {})
            n = sum(c.values())
            # Unknown is no answer either way: left out of the uptime, shown as degraded.
            total += n - c.get(Status.UNKNOWN.value, 0)
            up += c.get(Status.HEALTHY.value, 0) + c.get(Status.DEGRADED.value, 0)
            if n == 0:
                state = "none"
            elif c.get(Status.FAILED.value):
                state = Status.FAILED.value
            elif c.get(Status.DEGRADED.value) or c.get(Status.UNKNOWN.value):
                state = Status.DEGRADED.value
            else:
                state = Status.HEALTHY.value
            days.append(
                {
                    "day": day,
                    "status": state,
                    "measured": n,
                    "failed": c.get(Status.FAILED.value, 0),
                }
            )
        day_ago = now - timedelta(days=1)
        http = sorted((c for c in checks if c.type == "http"), key=lambda c: (c.severity, c.id))
        main = http[0] if http else None
        response = []
        if main is not None:
            for _, obs in reversed(self.ledger.since([main.id], day_ago, RESPONSE_MAX)):
                ms = obs.metrics.get("response_ms")
                if isinstance(ms, int | float) and not isinstance(ms, bool):
                    response.append({"at": _iso(obs.observed_at), "ms": float(ms)})
        latest = [
            {
                "at": _iso(obs.observed_at),
                "check": cid,
                "status": obs.status.value,
                "summary": {"en": obs.summary_en, "nl": obs.summary_nl},
            }
            for cid, obs in self.ledger.since(ids, day_ago, LATEST_MAX)
        ]
        system = registry.systems[system_id]
        return {
            "id": system_id,
            "name": system.name,
            "kind": system.kind,
            "parent": system.parent,
            "checks": ids,
            "first_measured_at": self.ledger.first_day(ids),
            "days": days,
            "uptime": None if total == 0 else round(100 * up / total, 2),
            "slow_ms": setting_int(main, "slow_ms", 3000) if main else None,
            "response_check": main.id if main else None,
            "response": response,
            "latest": latest,
        }

    def incidents(self, which: str = "open", limit: int = 50) -> list[dict[str, Any]]:
        try:
            registry = self.registry()
        except RegistryError:
            registry = None
        return self._incident_rows(self.ledger.incidents(which, limit), registry, self.now())

    def incident(self, incident_id: int) -> dict[str, Any]:
        """One incident, open or closed, with its course: the first bad measurement, the
        opening, each notice and the end."""
        found = self.ledger.incident(incident_id)
        if found is None:
            raise UnknownIncident(incident_id)
        try:
            registry = self.registry()
        except RegistryError:
            registry = None
        row = self._incident_rows([found], registry, self.now())[0]
        course: list[dict[str, Any]] = []
        first_bad = self.ledger.first_bad_before(found.check_id, found.opened_at)
        if first_bad is not None and first_bad != found.opened_at:
            course.append({"at": first_bad, "event": "first_bad"})
        course.append({"at": found.opened_at, "event": "opened"})
        for kind, created, sent, dropped in self.ledger.notices_of(found.id):
            if sent is None:
                course.append({"at": created, "event": "mail_waiting", "kind": kind})
            else:
                course.append(
                    {"at": sent, "event": "not_mailed" if dropped else "mailed", "kind": kind}
                )
        if found.closed_at is not None:
            course.append(
                {
                    "at": found.closed_at,
                    "event": "recovered" if found.closed_by == RECOVERY_ACTOR else "closed",
                }
            )
        course.sort(key=lambda e: _moment(e["at"]))
        row["course"] = course
        return row

    def watched_repository(self, incident_id: int) -> Check:
        """The check behind an incident of a repository. Raises :class:`UnknownIncident` when
        there is no such incident, or it is about something else or no longer watched."""
        found = self.ledger.incident(incident_id)
        registry = self.registry() if found else None
        check = registry.checks.get(found.check_id) if found and registry else None
        if check is None or repository.link(check) is None:
            raise UnknownIncident(incident_id)
        return check

    def alerts(self, check: Check) -> dict[str, Any]:
        """Which alerts GitHub has open for it now. Outside any transaction: it waits for the
        network."""
        return repository.open_alerts(self._github(), check)

    def mail_state(self) -> str:
        """``configured``, ``missing`` (no mail is set up) or ``broken`` (set up, unreadable)."""
        try:
            configs = self.mail_configs()
        except Exception:  # noqa: BLE001 - any fault in the settings means mail will not go
            return "broken"
        return "missing" if configs is None else "configured"

    def _incident_rows(
        self, incidents: list[Incident], registry: Registry | None, now: datetime
    ) -> list[dict[str, Any]]:
        rows = []
        mail = self.mail_state()
        try:
            policy: Policy | None = self.policy()
        except BadTimezone:
            policy = None
        first_agents = self.agents_first()
        for incident in incidents:
            row = incident.to_json()
            system = registry.systems.get(incident.system_id) if registry else None
            check = registry.checks.get(incident.check_id) if registry else None
            row["system_name"] = system.name if system else None
            row["type"] = check.type if check else None
            row["target"] = target_of(check) if check else None
            row["link"] = repository.link(check) if check else None
            # What was wrong: for an ended incident the last bad reading, not today's.
            # What went wrong, kept on the incident: a first good reading while the incident
            # is still open (or pruning after it ended) never replaces it.
            kept = self.ledger.bad_text(incident.id)
            latest = (
                None
                if kept
                else self.ledger.latest(incident.check_id, self.now())
                if incident.closed_at is None
                else self.ledger.last_bad_until(incident.check_id, incident.closed_at)
            )
            if kept is not None:
                row["summary"] = {"en": kept[0], "nl": kept[1]}
            else:
                row["summary"] = (
                    {"en": latest.summary_en, "nl": latest.summary_nl}
                    if latest is not None
                    else {"en": "", "nl": ""}
                )
            row["first_bad_at"] = (
                self.ledger.first_bad_before(incident.check_id, incident.opened_at)
                or incident.opened_at
            )
            notices = self.ledger.notices_of(incident.id)
            sent = [s for _, _, s, dropped in notices if s is not None and not dropped]
            waiting = any(s is None for _, _, s, _ in notices)
            row["mail"] = mail
            row["notified_at"] = sent[-1] if sent else None
            # Mail works, but everyone who gets notices chose to get none.
            row["unwanted"] = (
                mail == "configured"
                and bool(notices)
                and all(s is not None and dropped for _, _, s, dropped in notices)
            )
            # Not told yet, because the agents look first.
            of_device = check is not None and check.type == DEVICE
            row["agents_first"] = first_agents and not sent and not of_device
            row["held_until"] = None
            if (
                waiting
                and policy is not None
                and incident.severity != 1
                and in_quiet_hours(now, policy)
            ):
                row["held_until"] = _iso(quiet_end_after(now, policy))
            rows.append(row)
        return rows

    def health(self) -> Health:
        try:
            registry = self.registry()
        except RegistryError:
            return Health(Health_.WARNING, "registry invalid")
        if registry is None:
            return Health(Health_.OK, "no registry")
        status, reasons = Health_.OK, []
        open_incidents = self.ledger.open_incidents()
        urgent = sum(1 for i in open_incidents if i.severity == 1)
        if urgent:
            status = Health_.DOWN
            reasons.append(f"{urgent} incident(s) of severity 1 open")
        elif open_incidents:
            status = Health_.WARNING
            reasons.append(f"{len(open_incidents)} incident(s) open")
        if registry.checks:
            beat = self.ledger.last_beat()
            if beat is None:
                # The timer was never started: not set up yet, as Settings > Background work
                # says it, so an outside check on ``/health`` stays quiet.
                reasons.append("the scheduled run never ran")
            elif self.now() - beat > RUNNER_STOPPED:
                status = Health_.DOWN if status is Health_.DOWN else Health_.WARNING
                reasons.append("the scheduled run stopped")
        return Health(status, "; ".join(reasons))

    # -- running checks -----------------------------------------------------------

    def measure(self, only: str | None = None) -> Batch:
        """Run the pull checks that are due (or one check now). Touches the network, so
        call it outside a transaction."""
        registry = self.require_registry()
        if only is not None and only not in registry.checks:
            raise UnknownCheck(only)
        now = self.now()
        measured = runner.measure(
            registry,
            self.ledger,
            now,
            self._pull(),
            only,
            self.policy().timezone,
            budget=self.settings.batch_seconds,
        )
        return Batch(registry, now, measured)

    def _pull(self) -> Mapping[str, PullType]:
        """The pull types, with what only this installation has: the GitHub App and the keys."""
        pull = dict(self.settings.pull)
        connect = self._github()
        if connect is not None:
            run = repository.monitor(connect)
            pull[repository.TYPE] = replace(PULL[repository.TYPE], run=run)
        if pull.get(usage.TYPE) is PULL[usage.TYPE]:
            pull[usage.TYPE] = replace(PULL[usage.TYPE], run=usage.monitor(self._usage_key))
        return pull

    def _github(self) -> repository.Connect | None:
        github = self.settings.github
        if github is None:
            return None
        return lambda name, seconds: github(self.core, name, seconds)

    def _usage_key(self, provider: str) -> str | None:
        return self.core.settings.secret(USAGE_KEYS[provider])

    def apply(self, batch: Batch) -> list[Outcome]:
        """Store the measurements and update incidents. Run inside one transaction. A
        check that was changed, paused or removed while it was measured is left out."""
        current = self.catalog.read()
        measured = [
            m
            for m in batch.measured
            if current is None or current.checks.get(m.check.id) == m.check
        ]
        return runner.apply_all(self.ledger, measured, batch.now, self.policy())

    def record(self, check_id: str, body: dict[str, Any]) -> tuple[Registry, Outcome]:
        """Take one pushed observation for a push check. Run inside one transaction."""
        registry = self.require_registry()
        check = registry.checks.get(check_id)
        if check is None:
            raise UnknownCheck(check_id)
        if check.type not in PUSH:
            raise NotPushCheck(f"check {check_id} is measured by the domain itself")
        obs = Observation.from_dict(body)
        if obs.source in SILENCE_SOURCES or obs.source == CHANGED:
            raise ObservationError(f"the source {obs.source!r} is reserved for the domain itself")
        if obs.resource_id != check.system:
            raise ObservationError(f"resource_id must be {check.system!r} for check {check_id}")
        obs = PUSH[check.type].receive(check, obs)
        self.space(check)
        applied = engine.apply(self.ledger, check, obs, self.now(), self.policy())
        return registry, Outcome(check, obs, applied.events, applied.notify, applied.incident)

    def space(self, check: Check) -> None:
        """Pushed observations of one check keep a minimum distance between the moments the
        domain received them, so a source cannot flood the store or speed up the incident
        rules by choosing its own dates."""
        spacing = max(MIN_PUSH_SPACING, check.interval_seconds // 10)
        now = self.now()
        last = self.ledger.last_received(check.id, now - timedelta(seconds=spacing), now)
        if last is None:
            return
        due = last + timedelta(seconds=spacing)
        if now < due:
            wait = max(1, math.ceil((due - now).total_seconds()))
            raise TooSoon(
                f"check {check.id} takes an observation every {spacing} seconds at most;"
                f" try again in {wait} seconds",
                wait,
            )

    def close_incident(self, incident_id: int, reason: str, actor: str) -> Incident:
        """Close an open incident by hand. Run inside one transaction."""
        reason = reason.strip()
        if not reason or len(reason) > MAX_REASON:
            raise ValueError(f"a reason of 1 to {MAX_REASON} characters is required")
        incident = self.ledger.incident(incident_id)
        if incident is None:
            raise UnknownIncident(str(incident_id))
        if incident.closed_at is not None:
            raise AlreadyClosed(str(incident_id))
        now = self.now()
        closed = self.ledger.close_incident(incident.check_id, now, by=actor, reason=reason)
        if closed is None:  # pragma: no cover - the row was open a moment ago
            raise AlreadyClosed(str(incident_id))
        # The check starts afresh: it takes two bad runs again to open a new incident.
        state = self.ledger.state(incident.check_id)
        self.ledger.save_state(
            incident.check_id,
            replace(
                state,
                bad_streak=0,
                good_streak=0,
                incident_open=False,
                incident_status=Status.HEALTHY,
            ),
        )
        last = self.ledger.latest(incident.check_id, self.now())
        if self.agents_first() and last is not None:
            # An agent that closes it by hand solved it: people hear how.
            self.ledger.add_notice(
                incident.check_id, incident.id, "recovered", incident.severity, last, now
            )
        return closed

    # -- after the commit ---------------------------------------------------------

    def deliver(self, registry: Registry, outcomes: list[Outcome], actor: str) -> Delivery:
        """Publish the incident events and send the mail. Never raises for a mail problem."""
        self.publish(outcomes, actor)
        return self._mail(registry)

    def publish(self, outcomes: list[Outcome], actor: str) -> None:
        """Publish the incident events; the mail waits in the outbox for the next run. Not of a
        device at home: a case could not be erased when the device turns out to be personal."""
        for outcome in outcomes:
            if outcome.check.type == DEVICE:
                continue
            for event in outcome.events:
                if event is Event.OPENED and outcome.incident is not None:
                    self.core.events.publish(
                        "monitoring.incident.opened",
                        actor,
                        {
                            **_event_data(outcome.incident),
                            "summary": {
                                "en": outcome.observation.summary_en,
                                "nl": outcome.observation.summary_nl,
                            },
                        },
                    )
                elif event is Event.RECOVERED and outcome.incident is not None:
                    self.incident_closed(outcome.incident, actor, "recovered")

    def tell_open(self, actor: str) -> None:
        """Every problem that is open now, for whoever missed that one began or ended. Not of a
        device at home, as in :meth:`publish`, nor of a check that is not known (any more)."""
        try:
            registry = self.registry()  # first: a check that is new after this is not known
        except RegistryError:
            return
        incidents = self.ledger.open_incidents()
        if len(incidents) >= MOST_OPEN:
            return  # not the whole list, so it says nothing about what is gone
        known = registry.checks if registry else {}
        told = []
        for incident in incidents:
            check = known.get(incident.check_id)
            if check is None or check.type == DEVICE:
                continue
            text = self.ledger.bad_text(incident.id)
            summary = {"summary": {"en": text[0], "nl": text[1]}} if text else {}
            told.append({**_event_data(incident), **summary})
        self.core.events.publish(
            "monitoring.incidents.checked",
            actor,
            {"open": told, "checks": [i.check_id for i in incidents]},
        )

    def incident_closed(self, incident: Incident, actor: str, how: str) -> None:
        try:
            registry = self.registry()
        except RegistryError:
            registry = None  # the incident is closed already, so this has to be told
        check = registry.checks.get(incident.check_id) if registry else None
        if check is not None and check.type == DEVICE:
            return
        self.core.events.publish(
            "monitoring.incident.closed", actor, {**_event_data(incident), "how": how}
        )

    def _outcome(self, registry: Registry, notice: Notice) -> Outcome | None:
        """A queued notice as the mail builder takes it; a check that was removed
        since still has its incident, so its notice goes out."""
        check = registry.checks.get(notice.check_id)
        incident = self.ledger.incident(notice.incident_id) if notice.incident_id else None
        if check is None:
            if incident is None:
                return None
            check = Check(notice.check_id, incident.system_id, "removed", 1, notice.severity, {})
        obs = Observation(
            resource_id=check.system,
            source="monitoring.notice",
            observed_at=notice.created_at,
            fresh_for_seconds=1,
            status=notice.status,
            summary_en=notice.summary_en,
            summary_nl=notice.summary_nl,
            generated=True,
        )
        events = [] if notice.kind == "reminder" else [Event(notice.kind)]
        return Outcome(check, obs, events, True, incident)

    def _mail(self, registry: Registry) -> Delivery:
        """Send the queued notices that may go out now, in one mail. Notices wait in the
        outbox through quiet hours and mail failures; only their own rows change here, never
        the state of a check or an incident."""
        now = self.now()
        stories: dict[int, first.Story] = {}
        try:
            policy = self.policy()
            quiet = in_quiet_hours(now, policy)
            if self.agents_first():
                due, stories = self._agents_first(registry, now, quiet)
            else:
                due = [n for n in self.ledger.pending_notices() if n.severity == 1 or not quiet]
            if not due:
                return Delivery()
            configs = self.mail_configs()
            # How it was solved is a story, so it goes by mail and not by push as well.
            solved = {n.id for n in due if configs and n.id in stories and n.kind == "recovered"}
            pushed, no_mail = self._push(registry, [n for n in due if n.id not in solved], stories)
            if solved:
                no_mail = set()
            if configs is not None and not self._address_on_server():
                configs = [c for c in configs if c.recipient not in no_mail]
        except Exception as exc:  # noqa: BLE001 - the notices stay queued
            log.warning("monitoring mail not prepared: %s", exc)
            reason = str(exc) if isinstance(exc, notify.NotifyError) else type(exc).__name__
            return Delivery("failed", reason)
        claimed_ids = self.ledger.claim_notices([n.id for n in due], now, CLAIM_STALE)
        claimed = [n for n in due if n.id in claimed_ids]
        if not claimed:
            return Delivery()
        sent = False
        try:
            if not configs:  # no mail is set up or wanted: nothing to send, nothing to keep
                self.ledger.finish_notices(claimed_ids, now, sent=True, dropped=not pushed)
                return Delivery()
            # The list of now, not of when the run began: a check may be new or gone since.
            registry = self.registry() or registry
            outcomes = [o for n in claimed if (o := self._outcome(registry, n)) is not None]
            about = {n.incident_id: stories[n.id] for n in claimed if n.id in stories}
            to = configs[0]
            mail = notify.build(
                outcomes, registry, now, policy, to.status_page, to.language, stories=about
            )
            if mail is not None:
                # One mail per person, so nobody sees another's address. The notices count
                # as sent when it reached anyone; only when every send failed do they wait.
                failure: Exception | None = None
                for config in configs:
                    try:
                        self.settings.send(mail, config)
                        sent = True
                    except Exception as exc:  # noqa: BLE001 - try the others first
                        failure = exc
                        log.warning("monitoring mail not sent to one recipient: %s", exc)
                if not sent and failure is not None:
                    raise failure
            sent = True
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the notice must not be lost
            log.warning("monitoring mail not sent: %s", exc)
            reason = str(exc) if isinstance(exc, notify.NotifyError) else type(exc).__name__
            return Delivery("failed", reason)
        finally:
            if configs:
                self.ledger.finish_notices(claimed_ids, now, sent=sent)
        return Delivery("sent" if mail is not None else "none")

    def agents_first(self) -> bool:
        return agents_first(self.core.settings)

    def _on_it(self, incident: Incident) -> Care:
        """Who is on an incident. When that cannot be found out nobody is, so people hear of it."""
        look = self.settings.on_it
        if look is None:
            return Care()
        try:
            opened = datetime.fromisoformat(incident.opened_at)
            return since(look(self.core, incident.id, self._people()), opened)
        except Exception as exc:  # noqa: BLE001 - the net must not depend on it
            log.warning("who is on incident %s is not known: %s", incident.id, type(exc).__name__)
            return Care()

    def _agents_first(
        self, registry: Registry, now: datetime, quiet: bool
    ) -> tuple[list[Notice], dict[int, first.Story]]:
        """The notices that go to people now, with their stories (:mod:`mvd.monitoring.first`).
        Those that are not needed any more are finished here."""
        waiting: dict[int | None, list[Notice]] = {}
        for notice in self.ledger.pending_notices():
            waiting.setdefault(notice.incident_id, []).append(notice)
        due = [n for n in waiting.pop(None, []) if n.severity == 1 or not quiet]
        cares: dict[int, Care] = {}
        for incident in self.ledger.open_incidents():
            care = cares[incident.id] = self._on_it(incident)
            told_at = self.ledger.told_at(incident.id)
            if care.needs and incident.id not in waiting and told_at and told_at < care.needs.at:
                waiting[incident.id] = self._ask(incident, now)
        stories: dict[int, first.Story] = {}
        dropped: list[Notice] = []
        for number, notices in waiting.items():
            found = None if number is None else self.ledger.incident(number)
            if found is None:
                due += notices
                continue
            check = registry.checks.get(found.check_id)
            if found.closed_at is None and check is not None and check.paused(now):
                continue
            if check is not None and check.type == DEVICE:
                # No agent hears of it (:meth:`publish`), so people do at once.
                due += [n for n in notices if n.severity == 1 or not quiet]
                continue
            told_at = self.ledger.told_at(found.id)
            care = cares.get(found.id) or self._on_it(found)
            if not self._read_why():
                found = replace(found, close_reason=None)
            decision = first.decide(found, notices, care, told_at, now)
            dropped += decision.drop
            if decision.send is None or decision.story is None:
                continue
            # At night only what is urgent: not that a problem nobody heard of is over.
            urgent = found.severity == 1 and (found.closed_at is None or told_at is not None)
            if quiet and not urgent:
                dropped = [n for n in dropped if n not in decision.drop]
                continue
            due.append(decision.send)
            stories[decision.send.id] = replace(decision.story, bad=self.ledger.bad_text(found.id))
        if dropped:
            ids = self.ledger.claim_notices([n.id for n in dropped], now, CLAIM_STALE)
            self.ledger.finish_notices(ids, now, sent=True, dropped=True)
        return due, stories

    def _read_why(self) -> bool:
        """Whether everyone the notices are for may read what somebody closed a problem with."""
        allowed = self.core.permissions.allowed
        return all(allowed(p, INCIDENT_READ) for p in self._people())

    def _ask(self, incident: Incident, now: datetime) -> list[Notice]:
        """A notice for an incident that people heard of before and that now waits for them."""
        last = self.ledger.latest(incident.check_id, self.now())
        if last is None:
            return []
        self.ledger.add_notice(
            incident.check_id, incident.id, "reminder", incident.severity, last, now
        )
        return [n for n in self.ledger.pending_notices() if n.incident_id == incident.id]

    def rescue(self) -> Delivery:
        """The net when the scheduled run stands still: the server sends what is due. Only with
        agents first, and only with mail set up here, or the notices would count as done."""
        if not self.agents_first():
            return Delivery()
        beat = self.ledger.last_beat()
        if beat is None or self.now() - beat <= RUNNER_STOPPED:
            return Delivery()
        registry = self.registry()
        if registry is None or self.mail_state() != "configured":
            return Delivery()
        return self._mail(registry)

    def _people(self) -> list[Principal]:
        """The active people the notices are for: those picked, and the maintainer when none
        of those has a mail address (the same fallback as :meth:`recipients`)."""
        picked = self._picked()
        ids = list(picked)
        maintainer = self.core.permissions.first_administrator()
        if maintainer and maintainer not in ids and not self._addresses(picked):
            ids.append(maintainer)
        found = (self.core.identities.get(i) for i in ids)
        return [p for p in found if p and p.active and p.kind is PrincipalKind.PERSON]

    def _push(
        self, registry: Registry, due: list[Notice], stories: Mapping[int, first.Story]
    ) -> tuple[bool, set[str]]:
        """Push the notices to the people who chose that (ADR 0014): what is wrong with which
        system, once per notice also when the mail is tried again. Severity 1 goes at once, to
        everyone and by mail as well: a push waits for the server, a mail does not. Returns
        whether anyone was told, and the addresses that need no mail: of people who chose no
        mail and were told of every notice (or chose none). Never raises: whoever could not
        be told keeps the mail."""
        told = False
        wants: dict[str, bool] = {}
        urgent = any(n.severity == 1 for n in due)
        try:
            for person in self._people():
                complete = True

                def unpushed(notice: Notice, who: str = person.id) -> bool:
                    """Whether a notice that cannot be pushed is one this person wants."""
                    always = notice.severity == 1
                    return any(self.core.push.ways(who, "monitoring", always=always))

                for notice in due:
                    check = registry.checks.get(notice.check_id)
                    if check is None:
                        # Removed since; the mail still names the problem.
                        complete = complete and not unpushed(notice)
                        continue
                    if check.type == DEVICE:
                        # By mail only: MVD keeps every push message, and could not erase it.
                        complete = complete and not unpushed(notice)
                        continue
                    name = registry.systems[check.system].name
                    asks = notice.id in stories and stories[notice.id].needs is not None
                    outcome = self._push_one(person, notice, name, asks=asks)
                    told = told or outcome in ("queued", "told")
                    complete = complete and outcome != "failed"
                mail = self.core.push.ways(person.id, "monitoring", always=urgent)[1]
                for address in self._addresses([person.id]):
                    wants[address] = wants.get(address, False) or mail or not complete
        except Exception as exc:  # noqa: BLE001 - the mail still goes
            log.warning("monitoring notices not pushed: %s", type(exc).__name__)
            return told, set()
        return told, {address for address, wanted in wants.items() if not wanted}

    def _push_one(self, person: Principal, notice: Notice, system: str, *, asks: bool) -> str:
        try:
            return self.core.push.event(
                person,
                "monitoring",
                "push.event.needs_you"
                if asks
                else PUSH_TITLES.get(notice.kind, "push.event.problem"),
                notify.problem_page(notice.incident_id),
                system,
                # The number alone could come back after old notices are cleaned up.
                ref=f"monitoring:{notice.id}:{notice.created_at.isoformat()}",
                urgent=notice.severity == 1,
                always=notice.severity == 1,
                mailed=True,
            )
        except Exception as exc:  # noqa: BLE001 - the mail goes instead
            log.warning("monitoring notice not pushed: %s", type(exc).__name__)
            return "failed"

    def _address_on_server(self) -> bool:
        """The notices go to an address set on the server, not to people with a choice."""
        return (
            self.legacy_mail()
            or bool(self.environ.get(ENV_RECIPIENT, "").strip())
            or self.core.settings.resolved(RECIPIENTS).source is Source.ENVIRONMENT
        )

    # -- for the command line -----------------------------------------------------

    def run(self, only: str | None = None) -> tuple[list[Outcome], Delivery]:
        """Measure, apply and deliver in one go, as the operator on the machine.

        A pass that wrote observations (or failed) is audited with its outcome; a pass in
        which nothing was due writes nothing and is not audited (it runs every minute)."""
        self.check_environment()
        target = f"monitoring check:{only}" if only else "monitoring"
        try:
            with self.run_lock(self.settings.lock_wait):
                batch = self.measure(only)
                with self.core.store.atomic():
                    outcomes = self.apply(batch)
                    if only is None:
                        # The scheduled pass went through, whether or not a check was due.
                        self.ledger.beat(self.now(), digest(batch.registry))
                    if outcomes:
                        events = ",".join(e.value for o in outcomes for e in o.events)
                        self.core.audit.append(
                            "operator:cli",
                            "monitoring.check.run",
                            f"{target} checks={len(outcomes)} events={events}".rstrip(),
                            "ok",
                        )
        except Exception:
            self.core.audit.append("operator:cli", "monitoring.check.run", target, "failed")
            raise
        return outcomes, self.deliver(batch.registry, outcomes, "operator:cli")


def system_json(system: System) -> dict[str, Any]:
    return {"id": system.id, "kind": system.kind, "name": system.name, "parent": system.parent}


def target_of(check: Check) -> str | None:
    """What a check looks at, as a person names it: the host of a web address, a host or a
    domain name. Never the whole address (it may carry a path or a key)."""
    if check.via is not None and check.type != "snmp":  # that one looks at another device
        path = check.settings.get("path", "/") if check.type == "disk" else None
        return f"{check.via} {path}" if path else check.via
    url = check.settings.get("url")
    if isinstance(url, str) and url:
        try:
            return urlsplit(url).hostname
        except ValueError:
            return None
    provider = check.settings.get("provider")
    if isinstance(provider, str) and provider in usage.PROVIDERS:
        return usage.PROVIDERS[provider].name
    for key in ("host", "name", "domain", "repository"):
        value = check.settings.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def quiet_end_after(now: datetime, policy: Policy) -> datetime:
    """The next end of the quiet hours after ``now``, when held notices go out."""
    zone = ZoneInfo(policy.timezone)
    local = now.astimezone(zone)
    end = datetime.combine(local.date(), policy.quiet_end, tzinfo=zone)
    if end <= local:
        end = datetime.combine(local.date() + timedelta(days=1), policy.quiet_end, tzinfo=zone)
    return end


def _event_data(incident: Incident) -> dict[str, Any]:
    return {
        "incident": incident.id,
        "check": incident.check_id,
        "system": incident.system_id,
        "severity": incident.severity,
        "status": incident.status.value,
        "opened_at": incident.opened_at,
    }
