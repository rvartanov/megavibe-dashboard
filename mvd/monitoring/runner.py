"""One pass over the registry: measure the checks that are due, then apply the results.

Measuring (network) and applying (database) are separate steps, so a check never holds
the database while it waits for a slow answer. A check is due when its last observation is
at least one interval old. A push check that has gone stale gets an ``unknown``
observation, so a source that stops reporting opens an incident like any failure.

With a ``line`` check in the registry, an internet line that is down is one problem: what
fails on the other side of it is not noted until the line is back.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mvd.monitoring import engine
from mvd.monitoring.model import Observation, Status, local_text
from mvd.monitoring.monitors import PULL, PUSH, PullType, line
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.common import fresh_for
from mvd.monitoring.registry import Check, Registry
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.store import CHANGED, Incident, Ledger, ts

log = logging.getLogger(__name__)

SILENCE = "monitoring.silence"
# Argos named its silence observations this way; imported rows keep working.
SILENCE_SOURCES = frozenset({SILENCE, "argos.silence"})
KEEP_DAYS = 30
# Day counts feed the uptime history, so they stay well over a year.
KEEP_DAILY_DAYS = 400
# One pass measures for at most this long; checks it does not reach are noted as unknown.
BATCH_SECONDS = 120.0
# A report that stayed away while the line was down gets one interval, at most this long, to
# come in again after it is back.
LINE_GRACE_SECONDS = 3600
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
    """The line first, for what it says about the others. Then the quick checks as they stand
    in the registry, then the slow ones: first those never
    measured, then the one that waits longest, so none is passed over again and again."""

    def is_slow(check: Check) -> bool:
        return check.type in pull and pull[check.type].slow

    def waiting_since(item: tuple[Check, Observation | None]) -> float:
        last = item[1]
        return 0.0 if last is None or last.source == CHANGED else last.observed_at.timestamp()

    quick = [item for item in due if not is_slow(item[0])]
    quick.sort(key=lambda item: item[0].type != line.TYPE)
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


def _look(monitor: PullType, check: Check, now: datetime) -> Observation:
    try:
        return replace(monitor.run(check, now), generated=True)
    except Exception as exc:  # noqa: BLE001 - one check never stops the pass
        log.warning("check %s failed to run: %s", check.id, type(exc).__name__)
        return _unknown(
            check,
            now,
            f"The check could not run ({type(exc).__name__})",
            f"De controle kon niet draaien ({type(exc).__name__})",
        )


NOTHING = Registry({}, {})


class _Line:
    """What the ``line`` check (the first one that is not paused) says in this pass. It is
    looked at when its turn comes, or as soon as something on the other side of it fails."""

    def __init__(
        self, registry: Registry, ledger: Ledger, now: datetime, look: Callable[[Check], Measured]
    ) -> None:
        self._ledger, self._now, self._look = ledger, now, look
        self.check = next(
            (c for c in registry.checks.values() if c.type == line.TYPE and not c.paused(now)),
            None,
        )
        self.seen: Measured | None = None

    def known_down(self) -> bool:
        return self.seen is not None and self.seen.observation.status is Status.FAILED

    def down(self) -> bool:
        if self.check is not None and self.seen is None:
            self.seen = self._look(self.check)
        return self.known_down()

    def excuses_silence(self, check: Check) -> bool:
        """Whether a report may have stayed away because of the line: it is down, or it was
        until less than one interval ago."""
        if self.check is None:
            return False
        if self.down():
            return True
        bad = self._ledger.last_bad_until(self.check.id, ts(self._now))
        grace = timedelta(seconds=min(check.interval_seconds, LINE_GRACE_SECONDS))
        return (
            bad is not None and bad.status is Status.FAILED and self._now - bad.observed_at < grace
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
    reached is not noted, also not when its last result is stale (after a standstill all are):
    a note would put it off for an interval, now it is among the first of the next pass.

    While the line is down (:class:`_Line`), what needs it is not tried, and what failed is
    not noted: it stays due, an open problem stays open, and nothing new opens. One check that
    was asked for (``only``) always shows what it saw."""
    measured: list[Measured] = []
    end = clock() + budget
    slow_end: float | None = None
    due: list[tuple[Check, Observation | None]] = []
    for check in registry.checks.values():
        if only is not None and check.id != only:
            continue
        if check.paused(now):
            continue
        last = ledger.latest(check.id, now)
        if only is None and not is_due(last, check, now):
            continue
        due.append((check, last))

    def look(check: Check) -> Measured:
        last = ledger.latest(check.id, now)
        obs = _look(pull[check.type], check, now)
        return Measured(check, obs, None if last is None else last.observed_at)

    own_line = _Line(registry if only is None and line.TYPE in pull else NOTHING, ledger, now, look)
    for check, last in _in_order(due, pull):
        if own_line.check is check:
            own_line.down()
            continue  # added at the end, also when it was not its turn
        if own_line.known_down() and line.needs_line(check):
            continue
        monitor = pull.get(check.type)
        if monitor is not None:
            moment = clock()
            if monitor.slow and slow_end is None:
                slow_end = min(end, moment + slow_budget)
            if moment >= (slow_end if monitor.slow and slow_end is not None else end):
                if monitor.slow or (last is not None and last.source == CHANGED):
                    continue  # still due at the next pass
                obs = _unknown(
                    check,
                    now,
                    "Not measured: the run ran out of time",
                    "Niet gemeten: de ronde had geen tijd meer",
                )
            else:
                obs = _look(monitor, check, now)
                bad = obs.status is not Status.HEALTHY
                if bad and line.needs_line(check) and own_line.down():
                    continue
        elif check.type not in PUSH and check.type not in AGENT:
            # The database may hold a type of another version; the other checks go on.
            obs = _unknown(
                check,
                now,
                "This version of MVD does not know this kind of check",
                "Deze versie van MVD kent dit soort controle niet",
            )
        elif last is None or is_silence(last) or last.is_stale(now):
            if own_line.excuses_silence(check):
                continue
            if last is not None and not is_silence(last) and now - last.observed_at <= check.away:
                # Its machine may be away; the page shows when it was last heard. Once the
                # silence is noted it goes on as for any other check, or the alarm would wait
                # for as many days again.
                continue
            obs = _silence(check, last, now, timezone)
        else:
            continue
        measured.append(Measured(check, obs, None if last is None else last.observed_at))
    if own_line.seen is not None:
        measured.append(own_line.seen)
    return measured


def apply_all(
    ledger: Ledger, measured: list[Measured], now: datetime, policy: Policy
) -> list[Outcome]:
    """Apply the measurements (inside one transaction) and drop old observations."""
    outcomes = []
    for item in measured:
        newest = ledger.latest(item.check.id, now)
        if newest is not None and (item.seen is None or newest.observed_at > item.seen):
            continue  # another run (or a report) got there first; this result is out of date
        applied = engine.apply(ledger, item.check, item.observation, now, policy)
        outcomes.append(
            Outcome(item.check, item.observation, applied.events, applied.notify, applied.incident)
        )
    ledger.prune(now - timedelta(days=KEEP_DAYS))
    ledger.prune_daily(now - timedelta(days=KEEP_DAILY_DAYS))
    return outcomes
