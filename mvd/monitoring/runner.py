"""One pass over the registry: measure the checks that are due, then apply the results.

Measuring (network) and applying (database) are separate steps, so a check never holds
the database while it waits for a slow answer. A check is due when its last observation is
at least one interval old. A push check that has gone stale gets an ``unknown``
observation, so a source that stops reporting opens an incident like any failure.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mvd.monitoring import engine
from mvd.monitoring.model import Observation, Status, local_text
from mvd.monitoring.monitors import PULL, PUSH, PullType
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.common import fresh_for
from mvd.monitoring.registry import Check, Registry
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.store import CHANGED, Incident, Ledger

log = logging.getLogger(__name__)

SILENCE = "monitoring.silence"
# Argos named its silence observations this way; imported rows keep working.
SILENCE_SOURCES = frozenset({SILENCE, "argos.silence"})
KEEP_DAYS = 30
# Day counts feed the uptime history, so they stay well over a year.
KEEP_DAILY_DAYS = 400
# One pass measures for at most this long; checks it does not reach are noted as unknown.
BATCH_SECONDS = 120.0
# After this many seconds of slow checks no further one starts in the same pass. The rest stay
# due, so they spread out over the next passes and the quick checks soon get their turn again.
SLOW_SECONDS = 30.0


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


def is_silence(obs: Observation) -> bool:
    """A note of silence made by the domain (or an imported Argos row of that kind)."""
    return obs.source in SILENCE_SOURCES


def _unknown(check: Check, now: datetime, en: str, nl: str) -> Observation:
    return Observation(
        resource_id=check.system,
        source=f"monitoring.{check.type}",
        observed_at=now,
        fresh_for_seconds=fresh_for(check),
        status=Status.UNKNOWN,
        summary_en=en,
        summary_nl=nl,
        generated=True,
    )


def changed_note(check: Check, now: datetime) -> Observation:
    """Stands in for the last reading after a change of settings, until the next pass."""
    note = _unknown(check, now, "Changed, not measured since", "Gewijzigd, daarna nog niet gemeten")
    return replace(note, source=CHANGED, generated=False)


def is_due(last: Observation | None, check: Check, now: datetime) -> bool:
    if last is None or (last.source == CHANGED and check.type not in PUSH):
        return True
    return now - last.observed_at >= timedelta(seconds=check.interval_seconds)


def _in_order(
    due: list[tuple[Check, Observation | None]], pull: Mapping[str, PullType]
) -> list[tuple[Check, Observation | None]]:
    """The quick checks as they stand in the registry, then the slow ones: first those never
    measured, then the one that waits longest, so none is passed over again and again."""

    def is_slow(check: Check) -> bool:
        return check.type in pull and pull[check.type].slow

    def waiting_since(item: tuple[Check, Observation | None]) -> float:
        last = item[1]
        return 0.0 if last is None or last.source == CHANGED else last.observed_at.timestamp()

    quick = [item for item in due if not is_slow(item[0])]
    return quick + sorted((item for item in due if is_slow(item[0])), key=waiting_since)


def _silence(check: Check, last: Observation | None, now: datetime, timezone: str) -> Observation:
    since = "never" if last is None else local_text(last.observed_at, timezone)
    since_nl = "nooit" if last is None else since
    return Observation(
        resource_id=check.system,
        source=SILENCE,
        generated=True,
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
    budget: float = BATCH_SECONDS,
    slow_budget: float = SLOW_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> list[Measured]:
    """Run the pull checks that are due and note the silent push checks.

    A check that raises becomes an ``unknown`` observation and the pass goes on. After
    ``budget`` seconds the checks not yet reached are recorded as ``unknown`` with a reason,
    never dropped. Slow checks come last and get ``slow_budget`` seconds of it; one that is not
    reached stays due for the next pass, and is only noted once its last result is stale."""
    measured: list[Measured] = []
    end = clock() + budget
    slow_end: float | None = None
    due: list[tuple[Check, Observation | None]] = []
    for check in registry.checks.values():
        if only is not None and check.id != only:
            continue
        if check.paused(now):
            continue
        last = ledger.latest(check.id)
        if only is None and not is_due(last, check, now):
            continue
        due.append((check, last))
    for check, last in _in_order(due, pull):
        monitor = pull.get(check.type)
        if monitor is not None:
            moment = clock()
            if monitor.slow and slow_end is None:
                slow_end = min(end, moment + slow_budget)
            if moment >= (slow_end if monitor.slow and slow_end is not None else end):
                if last is not None and last.source == CHANGED:
                    continue  # still due at the next pass
                if monitor.slow and (last is None or not last.is_stale(now)):
                    continue  # the same; until then its last result stands
                obs = _unknown(
                    check,
                    now,
                    "Not measured: the run ran out of time",
                    "Niet gemeten: de ronde had geen tijd meer",
                )
            else:
                try:
                    obs = replace(monitor.run(check, now), generated=True)
                except Exception as exc:  # noqa: BLE001 - one check never stops the pass
                    log.warning("check %s failed to run: %s", check.id, type(exc).__name__)
                    obs = _unknown(
                        check,
                        now,
                        f"The check could not run ({type(exc).__name__})",
                        f"De controle kon niet draaien ({type(exc).__name__})",
                    )
        elif check.type not in PUSH and check.type not in AGENT:
            # The database may hold a type of another version; the other checks go on.
            obs = _unknown(
                check,
                now,
                "This version of MVD does not know this kind of check",
                "Deze versie van MVD kent dit soort controle niet",
            )
        elif last is None or is_silence(last) or last.is_stale(now):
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
    ledger.prune_daily(now - timedelta(days=KEEP_DAILY_DAYS))
    return outcomes
