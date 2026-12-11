"""Small helpers shared by the pull monitor types."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from mvd.monitoring.model import MAX_TEXT, Observation, Status, clean
from mvd.monitoring.registry import Check

MAX_TIMEOUT = 60.0


def fresh_for(check: Check) -> int:
    """A pull result stays fresh for two intervals plus a minute of slack."""
    return min(2 * check.interval_seconds + 60, 2 * 24 * 3600)


def timeout(check: Check, default: float = 10.0) -> float:
    value = check.settings.get("timeout_seconds", default)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"check {check.id}: timeout_seconds must be a positive number")
    return min(float(value), MAX_TIMEOUT)


def setting_int(check: Check, name: str, default: int) -> int:
    value: Any = check.settings.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"check {check.id}: {name} must be an integer")
    return value


def result(
    check: Check,
    now: datetime,
    status: Status,
    en: str,
    nl: str,
    metrics: dict[str, float] | None = None,
    facts: dict[str, str | int | float | bool] | None = None,
) -> Observation:
    return Observation(
        resource_id=check.system,
        source=f"monitoring.{check.type}",
        observed_at=now,
        fresh_for_seconds=fresh_for(check),
        status=status,
        summary_en=clean(en)[:MAX_TEXT],
        summary_nl=clean(nl)[:MAX_TEXT],
        metrics=metrics or {},
        facts={
            k: clean(v)[:MAX_TEXT] if isinstance(v, str) else v for k, v in (facts or {}).items()
        },
        generated=True,
    )
