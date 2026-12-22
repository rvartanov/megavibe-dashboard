"""Check type ``temperature``: the hottest sensor of a kind, from the kernel (``/sys``).

By default the processor. ``sensors`` names other kernel drivers, for example ``nvme`` or
``drivetemp`` for disks, with limits of their own. No program is started. A machine without
such a sensor (a virtual machine) gives "not available", never a problem.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Previous, Result, not_available, only, rising

WARN = ("warn_celsius", 80.0)
FAIL = ("fail_celsius", 95.0)
# The kernel's names for processor sensors: Intel, AMD, and the thermal zones of small boards.
PROCESSOR = (
    "coretemp",
    "k10temp",
    "zenpower",
    "cpu_thermal",
    "cpu-thermal",
    "soc_thermal",
    "x86_pkg_temp",
)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
# A sensor outside this range is broken or not connected.
PLAUSIBLE = (-40.0, 150.0)


def _sensors(raw: Mapping[str, Any]) -> tuple[str, ...]:
    names = raw.get("sensors", list(PROCESSOR))
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= 10
        or not all(isinstance(n, str) and NAME.fullmatch(n) for n in names)
    ):
        raise ValueError("sensors must be a list of 1 to 10 sensor names")
    return tuple(names)


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None


@dataclass(frozen=True)
class TemperatureCheck:
    root: Path = Path("/sys/class")

    def _inputs(self, wanted: tuple[str, ...]) -> Iterator[Path]:
        for chip in sorted(self.root.glob("hwmon/hwmon*")):
            if _text(chip / "name") in wanted:
                yield from sorted(chip.glob("temp*_input"))
        for zone in sorted(self.root.glob("thermal/thermal_zone*")):
            if _text(zone / "type") in wanted:
                yield zone / "temp"

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {WARN[0], FAIL[0], "sensors"})
        warn, fail = rising(raw, WARN, FAIL)
        inputs = list(self._inputs(_sensors(raw)))
        if not inputs:
            return not_available(
                "Not available: this machine has no such sensor",
                "Niet beschikbaar: deze machine heeft zo'n sensor niet",
            )
        found: list[float] = []
        for path in inputs:
            try:
                value = int(_text(path) or "") / 1000
            except ValueError:
                continue
            if PLAUSIBLE[0] <= value <= PLAUSIBLE[1]:
                found.append(value)
        if not found:
            return Result(
                "unknown",
                "The temperature sensor gives no value",
                "De temperatuursensor geeft geen waarde",
            )
        hottest = max(found)
        metrics = {"celsius": round(hottest, 1), "sensors": float(len(found))}
        if hottest < warn:
            return Result("healthy", "Temperature is normal", "Temperatuur is normaal", metrics)
        return Result(
            "failed" if hottest >= fail else "degraded",
            f"Too hot: {hottest:.0f} °C",
            f"Te warm: {hottest:.0f} °C",
            metrics,
        )
