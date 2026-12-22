"""What a check gives back, and reading the settings of a check.

A machine that has no such thing (no temperature sensor, no disk that reports its health) is
not a problem: the check is then ``healthy`` with the fact ``available`` set to false and says
so (:func:`not_available`). Something that is there but could not be read is ``unknown``.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

Fact = str | int | float | bool


@dataclass(frozen=True)
class Result:
    status: str  # healthy, degraded, failed or unknown
    summary_en: str
    summary_nl: str
    metrics: dict[str, float] = field(default_factory=dict)
    facts: dict[str, Fact] = field(default_factory=dict)


@dataclass(frozen=True)
class Previous:
    """The measurement before this one: when it was taken and its metrics."""

    at: datetime
    metrics: Mapping[str, float]


def not_available(en: str, nl: str) -> Result:
    """This machine does not have what the check looks at."""
    return Result("healthy", en, nl, facts={"available": False})


def only(raw: Mapping[str, Any], known: Collection[str]) -> None:
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise ValueError(f"unknown setting {unknown[0]!r}")


def positive(raw: Mapping[str, Any], name: str, default: float) -> float:
    value = raw.get(name, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a number above 0")
    return float(value)


def rising(
    raw: Mapping[str, Any], low: tuple[str, float], high: tuple[str, float]
) -> tuple[float, float]:
    """Two limits, of which the second (failed) is above the first (degraded)."""
    first, second = positive(raw, *low), positive(raw, *high)
    if first >= second:
        raise ValueError(f"{low[0]} must be below {high[0]}")
    return first, second
