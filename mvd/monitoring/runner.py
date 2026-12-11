"""One pass over the registry: measure the checks that are due, then apply the results.

Measuring (network) and applying (database) are separate steps, so a check never holds
the database while it waits for a slow answer. A check is due when its last observation is
at least one interval old. A push check that has gone stale gets an ``unknown``
observation, so a source that stops reporting opens an incident like any failure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from mvd.monitoring import engine
from mvd.monitoring.model import Observation, Status, local_text
from mvd.monitoring.monitors import PULL, PullType
from mvd.monitoring.monitors.common import fresh_for
from mvd.monitoring.registry import Check, Registry
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.store import Incident, Ledger

SILENCE = "monitoring.silence"
# Argos named its silence observations this way; imported rows keep working.
SILENCE_SOURCES = frozenset({SILENCE, "argos.silence"})
KEEP_DAYS = 30


@dataclass(frozen=True)
class Measured:
    check: Check
    observation: Observation
    # The newest stored observation of the check when this was measured (None: none yet).
    # If another run stored a newer one in the meantime, this measurement is dropped.
    seen: datetime | None = None


@dataclass(frozen=True)
class Outcome:
    check: Check
    observation: Observation
    events: list[Event]
    notify: bool
    incident: Incident | None = None


def is_due(last: Observation | None, check: Check, now: datetime) -> bool:
    if last is None:
        return True
    return now - last.observed_at >= timedelta(seconds=check.interval_seconds)


def _silence(check: Check, last: Observation | None, now: datetime, timezone: str) -> Observation:
    since = "never" if last is None else local_text(last.observed_at, timezone)
    since_nl = "nooit" if last is None else since
    return Observation(
        resource_id=check.system,
        source=SILENCE,
        observed_at=now,
        fresh_for_seconds=fresh_for(check),
        status=Status.UNKNOWN,
        summary_en=f"No report received (last: {since})",
        summary_nl=f"Geen melding ontvangen (laatste: {since_nl})",
    )


def measure(
    registry: Registry,
    ledger: Ledger,
    now: datetime,
    pull: Mapping[str, PullType] = PULL,
    only: str | None = None,
    timezone: str = "Europe/Amsterdam",
) -> list[Measured]:
    """Run the pull checks that are due and note the silent push checks."""
    measured: list[Measured] = []
    for check in registry.checks.values():
        if only is not None and check.id != only:
            continue
        last = ledger.latest(check.id)
        if only is None and not is_due(last, check, now):
            continue
        monitor = pull.get(check.type)
        if monitor is not None:
            obs = monitor.run(check, now)
        elif last is None or last.source in SILENCE_SOURCES or last.is_stale(now):
            obs = _silence(check, last, now, timezone)
        else:
            continue
        measured.append(Measured(check, obs, None if last is None else last.observed_at))
    return measured


def apply_all(
    ledger: Ledger, measured: list[Measured], now: datetime, policy: Policy
) -> list[Outcome]:
    """Apply the measurements (inside one transaction) and drop old observations."""
    outcomes = []
    for item in measured:
        newest = ledger.latest(item.check.id)
        if newest is not None and (item.seen is None or newest.observed_at > item.seen):
            continue  # another run (or a report) got there first; this result is out of date
        applied = engine.apply(ledger, item.check, item.observation, now, policy)
        outcomes.append(
            Outcome(item.check, item.observation, applied.events, applied.notify, applied.incident)
        )
    ledger.prune(now - timedelta(days=KEEP_DAYS))
    return outcomes
