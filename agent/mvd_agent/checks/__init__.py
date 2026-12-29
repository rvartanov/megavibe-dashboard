"""The checks MVD asks this machine to measure (issue #54).

MVD's monitoring registry names a check, its type and its settings; this package measures it
with the type of that name and MVD judges the result over time (incidents, notices). A type is
a function in :data:`TYPES`: ``measure(settings, now, previous)`` gives a :class:`Result`.
``previous`` is the last measurement of the same check in this process, or None, for types
that compare two readings. There are no free-form commands: an unknown type is reported as
``unknown``.

One check never holds up the agent: each is measured in a thread of its own with a time limit
(a dead network mount can block for ever), and a check whose last measurement still hangs is
not started again.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd_agent import macos
from mvd_agent.checks import host, mac
from mvd_agent.checks.backup import BackupCheck
from mvd_agent.checks.disk_health import DiskHealthCheck
from mvd_agent.checks.load import LoadCheck
from mvd_agent.checks.mirror import MirrorCheck
from mvd_agent.checks.result import Previous, Result
from mvd_agent.checks.security import JUDGES, SecurityCheck
from mvd_agent.checks.services import ContainersCheck, PortsCheck
from mvd_agent.checks.temperature import TemperatureCheck
from mvd_agent.checks.timers import TimersCheck
from mvd_agent.facts import DEFAULT_OUT

TIME_LIMIT = 20.0
MAX_CHECKS = 100
MAX_TEXT = 500
MAX_ENTRIES = 50  # metrics, and facts, of one result
MAX_NAME = 128
# Kept while MVD cannot be reached: a week, like the oldest MVD takes.
MAX_LATE = 5000
MAX_LATE_SECONDS = 7 * 86400 - 3600
LATE_AT_ONCE = 50
BOOTTIME = hasattr(time, "CLOCK_BOOTTIME")

Measure = Callable[[Mapping[str, Any], datetime, Previous | None], Result]


def types(
    facts: Path = DEFAULT_OUT, markers: Mapping[str, Path] | None = None
) -> dict[str, Measure]:
    """The types, for the file of ``mvd-agent-facts`` and the backup markers of this machine.
    A Mac has its own, and not those of systemd, the kernel or the facts file."""
    if macos.ACTIVE:
        own = mac.Checks()
        return {
            "disk": own.disk,
            "memory": own.memory,
            "reboot": own.reboot,
            "mac_security": own.security,
            "time_machine": own.time_machine,
            "load": LoadCheck().measure,
            "ports": PortsCheck().measure,
        }
    return {
        "disk": host.disk,
        "memory": host.memory,
        "units": host.units,
        "reboot": host.reboot,
        "timers": TimersCheck().measure,
        "load": LoadCheck().measure,
        "temperature": TemperatureCheck().measure,
        "backup": BackupCheck(markers or {}, facts).measure,
        "disk_health": DiskHealthCheck(facts).measure,
        "mirror": MirrorCheck(facts).measure,
        "containers": ContainersCheck(facts).measure,
        "ports": PortsCheck().measure,
        **{kind: SecurityCheck(kind, facts).measure for kind in JUDGES},
    }


TYPES = types()


def _seconds() -> float:
    """A clock that only goes forward, also while the machine sleeps."""
    if macos.ACTIVE:  # there the usual clock stops, and this one goes on
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.clock_gettime(time.CLOCK_BOOTTIME) if BOOTTIME else time.monotonic()


def _now() -> datetime:
    return datetime.now(UTC)


def _clean(text: str) -> str:
    """A summary without control characters, at most :data:`MAX_TEXT` long."""
    return "".join(c if c.isprintable() else " " for c in text)[:MAX_TEXT]


class Rounds:
    """Which checks are due, and their last results, for as long as the agent runs."""

    def __init__(
        self,
        types: Mapping[str, Measure] | None = None,
        clock: Callable[[], float] = _seconds,
        limit: float = TIME_LIMIT,
        now: Callable[[], datetime] = _now,
    ) -> None:
        self._types = TYPES if types is None else types
        self._clock = clock
        self._limit = limit
        self._now = now
        self._done: dict[str, float] = {}
        self._last: dict[str, tuple[str, Previous]] = {}
        self._hanging: dict[str, threading.Thread] = {}
        self._started: dict[str, float] = {}
        self._wanted: list[dict[str, Any]] = []
        self._results: list[dict[str, Any]] = []
        self._late: deque[tuple[float, dict[str, Any], dict[str, Any]]] = deque(maxlen=MAX_LATE)
        self._kept_at: dict[str, float] = {}
        self._settings: dict[str, Any] = {}

    def run(self, wanted: object) -> list[dict[str, Any]]:
        """Measure the checks that are due; the results in the shape MVD takes. A check stays
        due until :meth:`delivered` says MVD has the result."""
        checks = [c for c in wanted if _usable(c)] if isinstance(wanted, list) else []
        self._wanted = checks[:MAX_CHECKS]
        # Other settings: the last result is not about this check any more, so measure again.
        settings = {c["id"]: c.get("settings") for c in self._wanted}
        for cid, now in settings.items():
            if self._settings.get(cid, now) != now:
                self._done.pop(cid, None)
        self._settings = settings
        return self._round(self._done.get)

    def again(self) -> list[dict[str, Any]]:
        """The same as :meth:`run` with the checks MVD asked for last, while it is away. What
        was kept a moment ago is not measured again."""
        return self._round(self._latest)

    def _latest(self, cid: str) -> float | None:
        times = [kept[cid] for kept in (self._done, self._kept_at) if cid in kept]
        return max(times, default=None)

    def _round(self, latest: Callable[[str], float | None]) -> list[dict[str, Any]]:
        checks = self._wanted
        ids = {c["id"] for c in checks}
        for kept in (self._done, self._last, self._kept_at):
            for gone in set(kept) - ids:
                del kept[gone]
        self._started = {}
        results = []
        for check in checks:
            now = self._clock()
            last = latest(check["id"])
            if last is not None and now - last < check["interval_seconds"]:
                continue
            self._started[check["id"]] = now
            found = self._measure(check)
            results.append(
                {
                    "check": check["id"],
                    "status": found.status,
                    "summary_en": _clean(found.summary_en),
                    "summary_nl": _clean(found.summary_nl),
                    "metrics": _entries(found.metrics),
                    "facts": _entries(found.facts),
                }
            )
        self._results = results
        return results

    def delivered(self, answers: object = None) -> None:
        """MVD answered, with a code per check. One it called ``too_soon`` stays due."""
        codes = answers if isinstance(answers, dict) else {}
        for cid, at in self._started.items():
            if codes.get(cid) != "too_soon":
                self._done[cid] = at
        self._started, self._results = {}, []

    def undelivered(self) -> None:
        """MVD could not be reached: keep the results of this round for later, one per interval.
        The checks stay due, so MVD first gets a new result when it is back."""
        checks = {c["id"]: c for c in self._wanted}
        for result in self._results:
            cid = result["check"]
            at = self._started[cid]
            last = self._latest(cid)
            if last is None or at - last >= checks[cid]["interval_seconds"]:
                self._late.append((at, checks[cid], result))
                self._kept_at[cid] = at
        self._started, self._results = {}, []

    def late(self) -> list[dict[str, Any]]:
        """The oldest results that MVD missed, each with its age, for :meth:`late_delivered`.
        An age and no time, so a wrong clock on this machine does not matter."""
        now = self._clock()
        checks = {c["id"]: c for c in self._wanted}
        while self._late and now - self._late[0][0] > MAX_LATE_SECONDS:
            self._late.popleft()
        if not checks:  # more likely a fault at MVD than its wish; keep them for later
            return []
        # Without a check that is gone, or measures something else now.
        same = [k for k in self._late if _same(k[1], checks.get(k[1]["id"]))]
        self._late = deque(same, maxlen=MAX_LATE)
        first = list(self._late)[:LATE_AT_ONCE]
        return [{**result, "age_seconds": int(now - at)} for at, _, result in first]

    def late_delivered(self, number: int) -> None:
        for _ in range(min(number, len(self._late))):
            self._late.popleft()

    def _measure(self, check: dict[str, Any]) -> Result:
        cid, kind = check["id"], check["type"]
        measure = self._types.get(kind)
        if measure is None:
            return Result(
                "unknown",
                f"This agent does not know checks of type {kind}; update it",
                f"Deze agent kent geen controles van het type {kind}; werk hem bij",
            )
        busy = self._hanging.get(cid)
        if busy is not None and busy.is_alive():
            return _timed_out()
        self._hanging.pop(cid, None)
        kept = self._last.get(cid)
        previous = kept[1] if kept is not None and kept[0] == kind else None
        now = self._now()
        box: list[Result] = []

        def work() -> None:
            try:
                box.append(measure(check["settings"], now, previous))
            except Exception as exc:  # noqa: BLE001 - one check never stops the agent
                name = type(exc).__name__
                box.append(
                    Result(
                        "unknown",
                        f"The check could not run ({name})",
                        f"De controle kon niet draaien ({name})",
                    )
                )

        thread = threading.Thread(target=work, name=f"check {cid}", daemon=True)
        thread.start()
        thread.join(self._limit)
        if not box:
            self._hanging[cid] = thread
            return _timed_out()
        self._last[cid] = (kind, Previous(now, box[0].metrics))
        return box[0]


def _same(old: Mapping[str, Any], new: Mapping[str, Any] | None) -> bool:
    return new is not None and all(old[key] == new[key] for key in ("type", "settings"))


def _entries(found: Mapping[str, Any]) -> dict[str, Any]:
    """Only what MVD takes; one entry too many or too long and it refuses the whole report."""

    def fits(name: str, value: object) -> bool:
        if isinstance(value, float) and not math.isfinite(value):
            return False
        return len(name) <= MAX_NAME and not (isinstance(value, str) and len(value) > MAX_TEXT)

    return dict([(k, v) for k, v in found.items() if fits(k, v)][:MAX_ENTRIES])


def _timed_out() -> Result:
    return Result("unknown", "No answer in time", "Geen antwoord op tijd")


def _usable(check: object) -> bool:
    return (
        isinstance(check, dict)
        and isinstance(check.get("id"), str)
        and isinstance(check.get("type"), str)
        and isinstance(check.get("interval_seconds"), int)
        and isinstance(check.get("settings"), dict)
    )
