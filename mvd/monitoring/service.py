"""The monitoring service: what the actions, the API and the command line all call.

Nothing here checks permissions; callers do that, through ``Core.perform`` for the API and
as the operator on the machine for the command line. The methods that write
(:meth:`Service.apply`, :meth:`Service.record`, :meth:`Service.close_incident`) are meant to
run inside one transaction, so they commit together with their audit entry. Events and mail
go out afterwards, in :meth:`Service.deliver`, so nothing is announced that was rolled back.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd.core.context import Core
from mvd.core.domain import Health
from mvd.core.domain import Status as Health_
from mvd.monitoring import engine, notify, runner
from mvd.monitoring.model import Observation, ObservationError, Status, worst
from mvd.monitoring.monitors import PULL, PUSH, PullType, known_types, validate
from mvd.monitoring.registry import Registry, RegistryError, load
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.runner import Measured, Outcome
from mvd.monitoring.store import Incident, Ledger

log = logging.getLogger(__name__)

ENV_REGISTRY = "MVD_MONITORING_REGISTRY"
ENV_TIMEZONE = "MVD_MONITORING_TIMEZONE"
MAX_REASON = 500
ORDER = [Status.FAILED, Status.UNKNOWN, Status.DEGRADED, Status.HEALTHY]

# One pass of the checks at a time in this process.
RUN_LOCK = threading.Lock()


class NotConfigured(LookupError):
    """No registry is configured."""


class UnknownCheck(LookupError):
    """The registry has no check with this id."""


class UnknownIncident(LookupError):
    """There is no incident with this id."""


class NotPushCheck(ValueError):
    """Only a check of a push type takes observations from outside."""


class AlreadyClosed(ValueError):
    """The incident is closed already."""


class Busy(RuntimeError):
    """A pass of the checks is already running."""


@dataclass(frozen=True)
class Settings:
    """Where the registry is and how the outside world is reached. Tests replace the parts."""

    registry: Path | None = None
    pull: Mapping[str, PullType] = field(default_factory=lambda: PULL)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    environ: Mapping[str, str] | None = None
    send: Callable[[notify.Mail, notify.MailConfig], None] = notify.send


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


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class Service:
    def __init__(self, core: Core, settings: Settings | None = None) -> None:
        self.core = core
        self.settings = settings or Settings()
        self.ledger = Ledger(core.store)

    # -- configuration ------------------------------------------------------------

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self.settings.environ is None else self.settings.environ

    def registry_path(self) -> Path | None:
        if self.settings.registry is not None:
            return self.settings.registry
        value = self.environ.get(ENV_REGISTRY)
        return Path(value) if value else None

    def registry(self) -> Registry | None:
        """The registry, read afresh; None when none is configured."""
        path = self.registry_path()
        return None if path is None else load_registry(path)

    def require_registry(self) -> Registry:
        registry = self.registry()
        if registry is None:
            raise NotConfigured("no registry is configured")
        return registry

    def policy(self) -> Policy:
        zone = self.environ.get(ENV_TIMEZONE)
        return Policy(timezone=zone) if zone else Policy()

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
                "status": Status.UNKNOWN.value,
                "counts": {s.value: 0 for s in Status},
                "incidents": [],
                "tree": [],
            }
        open_incidents = self.ledger.open_incidents()
        by_check = {i.check_id: i.id for i in open_incidents}
        checks: dict[str, list[dict[str, Any]]] = {sid: [] for sid in registry.systems}
        for check in registry.checks.values():
            obs = self.ledger.latest(check.id)
            status = Status.UNKNOWN if obs is None else obs.effective_status(now)
            entry: dict[str, Any] = {
                "id": check.id,
                "type": check.type,
                "severity": check.severity,
                "status": status.value,
                "summary": {"en": "", "nl": ""},
                "observed_at": None,
                "stale": obs is not None and obs.is_stale(now),
                "measured": obs is not None,
                "metrics": {},
                "facts": {},
                "incident": by_check.get(check.id),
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
        return {
            "configured": True,
            "generated_at": _iso(now),
            "status": worst([Status(s) for s, n in total.items() for _ in range(n)]).value,
            "counts": total,
            "incidents": self._incident_rows(open_incidents, registry),
            "tree": tree,
        }

    def incidents(self, which: str = "open", limit: int = 50) -> list[dict[str, Any]]:
        try:
            registry = self.registry()
        except RegistryError:
            registry = None
        return self._incident_rows(self.ledger.incidents(which, limit), registry)

    @staticmethod
    def _incident_rows(
        incidents: list[Incident], registry: Registry | None
    ) -> list[dict[str, Any]]:
        rows = []
        for incident in incidents:
            row = incident.to_json()
            system = registry.systems.get(incident.system_id) if registry else None
            row["system_name"] = system.name if system else None
            rows.append(row)
        return rows

    def health(self) -> Health:
        try:
            registry = self.registry()
        except RegistryError:
            return Health(Health_.WARNING, "registry invalid")
        if registry is None:
            return Health(Health_.OK, "no registry")
        open_incidents = self.ledger.open_incidents()
        if not open_incidents:
            return Health(Health_.OK)
        urgent = sum(1 for i in open_incidents if i.severity == 1)
        if urgent:
            return Health(Health_.DOWN, f"{urgent} incident(s) of severity 1 open")
        return Health(Health_.WARNING, f"{len(open_incidents)} incident(s) open")

    # -- running checks -----------------------------------------------------------

    def measure(self, only: str | None = None) -> Batch:
        """Run the pull checks that are due (or one check now). Touches the network, so
        call it outside a transaction."""
        registry = self.require_registry()
        if only is not None and only not in registry.checks:
            raise UnknownCheck(only)
        now = self.now()
        measured = runner.measure(registry, self.ledger, now, self.settings.pull, only)
        return Batch(registry, now, measured)

    def apply(self, batch: Batch) -> list[Outcome]:
        """Store the measurements and update incidents. Run inside one transaction."""
        return runner.apply_all(self.ledger, batch.measured, batch.now, self.policy())

    def record(self, check_id: str, body: dict[str, Any]) -> tuple[Registry, Outcome]:
        """Take one pushed observation for a push check. Run inside one transaction."""
        registry = self.require_registry()
        check = registry.checks.get(check_id)
        if check is None:
            raise UnknownCheck(check_id)
        if check.type not in PUSH:
            raise NotPushCheck(f"check {check_id} is measured by the domain itself")
        obs = Observation.from_dict(body)
        if obs.resource_id != check.system:
            raise ObservationError(f"resource_id must be {check.system!r} for check {check_id}")
        applied = engine.apply(self.ledger, check, obs, self.now(), self.policy())
        return registry, Outcome(check, obs, applied.events, applied.notify, applied.incident)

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
        return closed

    # -- after the commit ---------------------------------------------------------

    def deliver(self, registry: Registry, outcomes: list[Outcome], actor: str) -> Delivery:
        """Publish the incident events and send the mail. Never raises for a mail problem."""
        for outcome in outcomes:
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
        return self._mail(registry, outcomes)

    def incident_closed(self, incident: Incident, actor: str, how: str) -> None:
        self.core.events.publish(
            "monitoring.incident.closed", actor, {**_event_data(incident), "how": how}
        )

    def _mail(self, registry: Registry, outcomes: list[Outcome]) -> Delivery:
        if not any(o.notify for o in outcomes):
            return Delivery()
        try:
            config = notify.config_from_environment(self.environ)
            if config is None:
                return Delivery()
            mail = notify.build(
                outcomes, registry, self.now(), self.policy(), config.status_page, config.language
            )
            if mail is None:
                return Delivery()
            self.settings.send(mail, config)
        except notify.NotifyError as exc:
            # Not sent: forget the notice time so the next run tries again.
            for outcome in outcomes:
                if outcome.notify:
                    self.ledger.reset_notice(outcome.check.id)
            log.warning("monitoring mail not sent: %s", exc)
            return Delivery("failed", str(exc))
        return Delivery("sent")

    # -- for the command line -----------------------------------------------------

    def run(self, only: str | None = None) -> tuple[list[Outcome], Delivery]:
        """Measure, apply and deliver in one go, as the operator on the machine."""
        if not RUN_LOCK.acquire(blocking=False):
            raise Busy("a pass of the checks is already running")
        try:
            batch = self.measure(only)
            with self.core.store.atomic():
                outcomes = self.apply(batch)
                events = [e.value for o in outcomes for e in o.events]
                if events:
                    # A quiet pass is not audited (it runs every minute); a change is.
                    self.core.audit.append(
                        "operator:cli",
                        "monitoring.check.run",
                        f"monitoring checks={len(outcomes)} events={','.join(events)}",
                        "ok",
                    )
            return outcomes, self.deliver(batch.registry, outcomes, "operator:cli")
        finally:
            RUN_LOCK.release()


def _event_data(incident: Incident) -> dict[str, Any]:
    return {
        "incident": incident.id,
        "check": incident.check_id,
        "system": incident.system_id,
        "severity": incident.severity,
        "status": incident.status.value,
        "opened_at": incident.opened_at,
    }
