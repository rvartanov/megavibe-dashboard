"""Checks that a machine's agent measures (issue #54): ``disk``, ``memory``, ``units`` and
``reboot`` of the machine itself, and ``snmp``, a network device near it (issue #19);
plus those of :mod:`mvd.monitoring.monitors.agent_health`.

MVD cannot see these from outside, so the registry names the machine with ``via`` and
``mvd-agent`` there measures them (``mvd_agent.checks``, the same type names). Here only their
settings are checked, when the registry loads. The agent gets a type and settings, never a
command. When its results stop coming, the check turns ``unknown`` like a silent push check.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from mvd.monitoring.model import has_control
from mvd.monitoring.monitors.agent_health import HEALTH
from mvd.monitoring.registry import Check

UNIT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9:_.@\\-]{0,200}\.(service|timer|mount|socket|path)")
MAX_UNITS = 50
# Of the snmp type; the agent (`mvd_agent.checks.snmp`) checks the same again.
SNMP_KEYS = {
    "host",
    "port",
    "interfaces",
    "credential",
    "auth_protocol",
    "max_errors_per_minute",
    "timeout_seconds",
}
SNMP_AUTH = ("sha", "sha256", "sha512")
SNMP_MAX_PORTS = 6
SNMP_MAX_TIMEOUT = 15  # the agent gives one check 20 seconds in all
PORT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@-]{0,63}")
MAX_REFERENCE_PART = 128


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


def device(check: Check) -> None:
    """``device``: the id of a device at home. MVD tells the agent its addresses."""
    _known(check, {"device"})
    if not re.fullmatch(r"hd_[0-9a-f]{12}", str(check.settings.get("device"))):
        raise ValueError(f"check {check.id}: device must be a device of the list")


def snmp(check: Check) -> None:
    """``host``, ``port`` (161), ``interfaces``, ``credential`` (a vault item, never the secret),
    ``auth_protocol`` (``sha``), ``max_errors_per_minute`` (10), ``timeout_seconds`` (10).

    SNMPv3 with sign-in and encryption is all there is: a version or a community is an unknown
    setting."""
    _known(check, SNMP_KEYS)
    host = check.settings.get("host")
    if (
        not isinstance(host, str)
        or not 0 < len(host) <= 253
        or not host.isprintable()
        or any(c in host for c in "/ @[]")
    ):
        raise ValueError(f"check {check.id}: host must be a plain host name or address")
    port = check.settings.get("port", 161)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"check {check.id}: port must be a whole number from 1 to 65535")
    names = check.settings.get("interfaces")
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= SNMP_MAX_PORTS
        or not all(isinstance(n, str) and PORT_NAME.fullmatch(n) for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError(
            f"check {check.id}: interfaces must be a list of 1 to {SNMP_MAX_PORTS} port names,"
            " each once"
        )
    if not _is_reference(check.settings.get("credential")):
        # Without the value: someone may have put the secret itself there.
        raise ValueError(f"check {check.id}: credential must be a vault item, folder/name")
    if check.settings.get("auth_protocol", "sha") not in SNMP_AUTH:
        raise ValueError(f"check {check.id}: auth_protocol must be one of {', '.join(SNMP_AUTH)}")
    _above_zero(check, "max_errors_per_minute", 10)
    if _above_zero(check, "timeout_seconds", 10) > SNMP_MAX_TIMEOUT:
        raise ValueError(f"check {check.id}: timeout_seconds must be at most {SNMP_MAX_TIMEOUT}")


def _is_reference(value: Any) -> bool:
    if not isinstance(value, str) or not value.isprintable():
        return False
    folder, _, name = value.rpartition("/")
    return all(folder.split("/")) and all(
        0 < len(part) <= MAX_REFERENCE_PART for part in (folder, name)
    )


def _above_zero(check: Check, name: str, default: float) -> float:
    value: Any = check.settings.get(name, default)
    try:
        number = 0.0 if isinstance(value, bool | str) else float(value)
    except (OverflowError, TypeError, ValueError):  # a whole number can be too large
        number = 0.0
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"check {check.id}: {name} must be a number above 0")
    return number


AGENT: dict[str, Callable[[Check], None]] = {
    "disk": disk,
    "memory": memory,
    "units": units,
    "reboot": reboot,
    "snmp": snmp,
    "device": device,
    **HEALTH,
}
