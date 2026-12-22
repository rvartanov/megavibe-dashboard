"""Check type ``load``: is the machine busier than it can handle, for a while.

It looks at the 15-minute load average per processor, so a short peak does not count.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mvd_agent.checks.result import Previous, Result, only, rising

WARN = ("warn_per_cpu", 1.5)
FAIL = ("fail_per_cpu", 4.0)


@dataclass(frozen=True)
class LoadCheck:
    average: Callable[[], tuple[float, float, float]] = os.getloadavg
    cpus: Callable[[], int | None] = os.cpu_count

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {WARN[0], FAIL[0]})
        warn, fail = rising(raw, WARN, FAIL)
        try:
            one, five, fifteen = self.average()
        except OSError:
            return Result("unknown", "The load could not be read", "De belasting is niet te lezen")
        cpus = self.cpus() or 1
        per_cpu = fifteen / cpus
        metrics = {
            "load_1m": round(one, 2),
            "load_5m": round(five, 2),
            "load_15m": round(fifteen, 2),
            "load_per_cpu": round(per_cpu, 2),
            "cpus": float(cpus),
        }
        if per_cpu < warn:
            return Result("healthy", "Load is normal", "Belasting is normaal", metrics)
        return Result(
            "failed" if per_cpu >= fail else "degraded",
            f"Busy for a quarter of an hour (load {per_cpu:.1f} per processor)",
            f"Al een kwartier druk (belasting {per_cpu:.1f} per processor)",
            metrics,
        )
