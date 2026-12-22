"""Checks that the machine's own agent measures (issue #54): ``disk``, ``memory``,
``units`` and ``reboot``, and those of :mod:`mvd.monitoring.monitors.agent_health`.

MVD cannot see these from outside, so the registry names the machine with ``via`` and
``mvd-agent`` there measures them (``mvd_agent.checks``, the same type names). Here only their
settings are checked, when the registry loads. The agent gets a type and settings, never a
command. When its results stop coming, the check turns ``unknown`` like a silent push check.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from mvd.monitoring.model import has_control
from mvd.monitoring.monitors.agent_health import HEALTH
from mvd.monitoring.registry import Check

UNIT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9:_.@\\-]{0,200}\.(service|timer|mount|socket|path)")
MAX_UNITS = 50


def _known(check: Check, names: set[str]) -> None:
    unknown = sorted(set(check.settings) - names)
    if unknown:
        raise ValueError(f"check {check.id}: unknown setting {unknown[0]!r}")


def _limits(check: Check, warn: int, fail: int) -> None:
    low = _percent(check, "warn_percent", warn)
    high = _percent(check, "fail_percent", fail)
    if low >= high:
        raise ValueError(f"check {check.id}: warn_percent must be below fail_percent")


def _percent(check: Check, name: str, default: int) -> int:
    value: Any = check.settings.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
        raise ValueError(f"check {check.id}: {name} must be a whole number from 1 to 100")
    return value


def disk(check: Check) -> None:
    """``path`` (``/``), ``warn_percent`` (80), ``fail_percent`` (90), ``mount`` (false)."""
    _known(check, {"path", "warn_percent", "fail_percent", "mount"})
    path = check.settings.get("path", "/")
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or len(path) > 200
        or has_control(path)
        or ".." in path.split("/")
    ):
        raise ValueError(f"check {check.id}: path must be an absolute path")
    if not isinstance(check.settings.get("mount", False), bool):
        raise ValueError(f"check {check.id}: mount must be true or false")
    _limits(check, 80, 90)


def memory(check: Check) -> None:
    """``warn_percent`` (90), ``fail_percent`` (97)."""
    _known(check, {"warn_percent", "fail_percent"})
    _limits(check, 90, 97)


def units(check: Check) -> None:
    """``require`` and ``ignore``: lists of systemd unit names."""
    _known(check, {"require", "ignore"})
    for name in ("require", "ignore"):
        value = check.settings.get(name, [])
        if (
            not isinstance(value, list)
            or len(value) > MAX_UNITS
            or not all(isinstance(u, str) and UNIT.fullmatch(u) for u in value)
            or len(set(value)) != len(value)
        ):
            raise ValueError(
                f"check {check.id}: {name} must be a list of at most {MAX_UNITS} unit names"
                " such as web-app.service, each once"
            )


def reboot(check: Check) -> None:
    """No settings."""
    _known(check, set())


AGENT: dict[str, Callable[[Check], None]] = {
    "disk": disk,
    "memory": memory,
    "units": units,
    "reboot": reboot,
    **HEALTH,
}
