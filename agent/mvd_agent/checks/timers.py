"""Check type ``timers``: did the named systemd timers run on time.

The registry gives each timer the most hours there may be between two runs, for example
``timers = { "nightly.timer" = 26 }``. A timer that ran longer ago, is not active or does not
exist is ``failed``. After a restart systemd may no longer know the last run of a timer (only
one with ``Persistent=true`` remembers it); such a timer gets its full time from the start of
the machine. Whether the work itself went well is for the check on failed services.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Previous, Result, only, positive
from mvd_agent.collect import _run

MAX_TIMERS = 20
TIMER = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,120}\.timer")
PROPERTIES = "Id,LoadState,ActiveState,LastTriggerUSec"
CLOCK_SLACK = 300


def _uptime() -> float | None:
    try:
        return float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def show(names: list[str]) -> str | None:
    """The state of the timers; the names are checked and stand after ``--``."""
    return _run(["systemctl", "show", "--timestamp=unix", f"--property={PROPERTIES}", "--", *names])


def parse(text: str) -> list[dict[str, str]]:
    """The blocks of ``systemctl show``, one per unit in the order asked for."""
    return [
        dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        for block in text.strip().split("\n\n")
        if block.strip()
    ]


def _limits(raw: Mapping[str, Any]) -> dict[str, float]:
    timers = raw.get("timers")
    if (
        not isinstance(timers, Mapping)
        or not 1 <= len(timers) <= MAX_TIMERS
        or not all(isinstance(n, str) and TIMER.fullmatch(n) for n in timers)
    ):
        raise ValueError(f"timers must name 1 to {MAX_TIMERS} units that end in .timer")
    return {name: positive(timers, name, 0) for name in timers}


@dataclass(frozen=True)
class TimersCheck:
    show: Callable[[list[str]], str | None] = show
    uptime: Callable[[], float | None] = _uptime

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {"timers"})
        limits = _limits(raw)
        names = list(limits)
        text = self.show(names)
        blocks = parse(text) if text else []
        if len(blocks) != len(names):
            return Result("unknown", "The timers could not be read", "De timers zijn niet te lezen")
        metrics: dict[str, float] = {}
        facts: dict[str, str | int | float | bool] = {}
        late: list[str] = []
        unclear: list[str] = []
        for name, block in zip(names, blocks, strict=True):
            state, age = self._state(block, limits[name] * 3600, now)
            if age is not None:
                metrics[f"{name}.hours_ago"] = round(age / 3600, 1)
            facts[f"{name}.state"] = state
            if state == "unknown":
                unclear.append(name)
            elif state not in ("on_time", "waiting"):
                late.append(name)
        if late:
            listed = _listed(late)
            return Result(
                "failed",
                f"Timer did not run on time: {listed}",
                f"Timer liep niet op tijd: {listed}",
                metrics,
                facts,
            )
        if unclear:
            listed = _listed(unclear)
            return Result(
                "unknown",
                f"Last run not known: {listed}",
                f"Laatste keer niet bekend: {listed}",
                metrics,
                facts,
            )
        return Result("healthy", "Timers ran on time", "Timers liepen op tijd", metrics, facts)

    def _state(
        self, block: Mapping[str, str], limit: float, now: datetime
    ) -> tuple[str, float | None]:
        if block.get("LoadState") != "loaded":
            return "missing", None
        if block.get("ActiveState") != "active":
            return "inactive", None
        last = block.get("LastTriggerUSec", "")
        if re.fullmatch(r"@[1-9]\d{0,11}", last):
            age = now.timestamp() - int(last[1:])
            if age < -CLOCK_SLACK:
                return "unknown", None  # a run in the future: the clock was changed
            return ("on_time" if age <= limit else "late"), max(age, 0.0)
        if last not in ("", "n/a", "@0"):
            return "unknown", None
        up = self.uptime()
        if up is None:
            return "unknown", None
        return ("waiting" if up <= limit else "never_ran"), None


def _listed(names: list[str]) -> str:
    """The first names; a summary has a maximum length."""
    shown = ", ".join(names[:3])
    return f"{shown} (+{len(names) - 3})" if len(names) > 3 else shown
