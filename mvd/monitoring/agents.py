"""Monitoring's side of the checks that machine agents measure (issue #54): the port
:class:`mvd.core.machine_checks.MachineChecks`.

The machine decides what it measured; everything else is decided here. The check, the system,
the source, the time and how long a result stays fresh come from the registry and MVD's clock,
so an agent can only speak about the checks the registry gives its own machine.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from mvd.core.machine_checks import Recorded
from mvd.monitoring import engine
from mvd.monitoring.devices import TYPE
from mvd.monitoring.model import Observation, ObservationError, Status
from mvd.monitoring.monitors.common import fresh_for
from mvd.monitoring.registry import AWAY, Check, Registry, RegistryError
from mvd.monitoring.runner import Outcome
from mvd.monitoring.service import Service, TooSoon

log = logging.getLogger(__name__)


class AgentChecks:
    def __init__(self, service: Service) -> None:
        self._service = service

    def _registry(self) -> Registry | None:
        try:
            return self._service.registry()
        except RegistryError as exc:
            log.warning("the monitoring registry is not valid: %s", exc)
            return None

    def _of(self, registry: Registry | None, machine: str) -> dict[str, Check]:
        checks = registry.checks.values() if registry else ()
        return {c.id: c for c in checks if c.via == machine}

    def wanted(self, machine: str) -> list[dict[str, Any]]:
        return [
            {
                "id": c.id,
                "type": c.type,
                "interval_seconds": c.interval_seconds,
                "settings": self._settings(c),
            }
            for c in self._of(self._registry(), machine).values()
        ]

    def _settings(self, check: Check) -> dict[str, Any]:
        if check.type == TYPE:
            return self._service.devices().target(str(check.settings.get(TYPE)))
        # How long it may be silent is for MVD; an agent refuses a setting it does not know.
        return {k: v for k, v in check.settings.items() if k != AWAY}

    def news(self, machine: str, results: Sequence[Mapping[str, Any]]) -> bool:
        checks = self._of(self._registry(), machine)
        ledger = self._service.ledger
        now = self._service.now()
        for result in results:
            check = checks.get(str(result.get("check")))
            if check is None:
                return True  # refused; worth a line
            last = ledger.latest(check.id, now)
            if last is None or last.effective_status(now).value != result.get("status"):
                return True
            if check.paused(now):
                continue  # no incident opens or closes now
            healthy = result.get("status") == Status.HEALTHY.value
            if healthy is ledger.state(check.id).incident_open:
                return True  # an incident may close (healthy) or open (not healthy) now
        return False

    def record(self, machine: str, results: Sequence[Mapping[str, Any]]) -> Recorded:
        checks = self._of(self._registry(), machine)
        service = self._service
        answers: dict[str, str] = {}
        outcomes: list[Outcome] = []
        for result in results:
            cid = str(result.get("check"))
            check = checks.get(cid)
            if check is None:
                answers[cid] = "unknown_check"
                continue
            try:
                service.space(check)
                obs = _observation(check, result, service.now())
                applied = engine.apply(service.ledger, check, obs, service.now(), service.policy())
            except TooSoon:
                answers[cid] = "too_soon"
                continue
            except ObservationError:
                answers[cid] = "invalid"
                continue
            answers[cid] = "ok"
            outcomes.append(Outcome(check, obs, applied.events, applied.notify, applied.incident))

        def after(actor: str) -> None:
            # Events only. The scheduled run mails within a minute: a mail server that does not
            # answer must not hold up the agent, which would then send everything again.
            service.publish(outcomes, actor)

        events = tuple(e.value for o in outcomes for e in o.events)
        return Recorded(answers, events, after)

    def record_late(self, machine: str, results: Sequence[Mapping[str, Any]]) -> int:
        """History only: no incident opens or closes afterwards, and the state of now stays.

        So a result only fits in a silence: between two results that MVD received longer apart
        than one stays fresh, and about one interval from everything else. A report whose
        answer got lost comes twice, and an agent cannot fill up the history of a time when it
        did report, or of before its first result."""
        checks = self._of(self._registry(), machine)
        ledger = self._service.ledger
        stored = 0
        for result in results:
            check = checks.get(str(result.get("check")))
            if check is None:
                continue
            now = self._service.now()
            at = now - timedelta(seconds=int(result["age_seconds"]))
            distance = timedelta(seconds=0.9 * check.interval_seconds)
            silence = timedelta(seconds=fresh_for(check))
            if not ledger.silent_at(check.id, at, silence, distance):
                continue
            try:
                obs = _observation(check, result, at)
            except ObservationError:
                continue
            # Without a time of receipt, so it never counts as the last one received.
            ledger.add_observation(check.id, obs)
            stored += 1
        return stored


def _observation(check: Check, result: Mapping[str, Any], at: datetime) -> Observation:
    return Observation(
        resource_id=check.system,
        source=f"agent.{check.type}",
        observed_at=at,
        fresh_for_seconds=fresh_for(check),
        status=Status(result["status"]),
        summary_en=str(result["summary_en"]),
        summary_nl=str(result["summary_nl"]),
        metrics=dict(result.get("metrics") or {}),
        facts=dict(result.get("facts") or {}),
    )
