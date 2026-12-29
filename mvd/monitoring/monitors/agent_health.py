"""The settings of the health and security checks an agent measures (issues #159 and #160).

The agent has the same rules and measures (``agent/mvd_agent/checks/``); here a wrong setting is
refused when the registry loads, instead of showing up later as ``unknown``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection
from typing import Any

from mvd.monitoring.registry import Check

TIMER = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,110}\.timer")
SENSOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
MARKER = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
DISK = re.compile(r"[a-z][a-z0-9]{1,31}")
INTERFACE = re.compile(r"[A-Za-z0-9_.*@-]{1,16}")
JAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
MAX_TIMERS = 20
MAX_SENSORS = 10
MAX_DISKS = 16
MAX_INTERFACES = 20
MAX_JAILS = 20
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
PORT = re.compile(r"(?:tcp|https?):([1-9][0-9]{0,4})|https?:([1-9][0-9]{0,4}):([1-5][0-9]{2})")
MAX_CONTAINERS = 30
MAX_PORTS = 20
MAX_MIRROR_DISKS = 16
MAC_PARTS = ("FileVault", "Firewall", "Gatekeeper", "SIP")


def _known(check: Check, names: Collection[str]) -> None:
    unknown = sorted(set(check.settings) - set(names))
    if unknown:
        raise ValueError(f"check {check.id}: unknown setting {unknown[0]!r}")


def _positive(check: Check, value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"check {check.id}: {name} must be a number above 0")
    return float(value)


def _above_zero(check: Check, *names: str) -> None:
    for name in names:
        if name in check.settings:
            _positive(check, check.settings[name], name)


def _rising(check: Check, low: tuple[str, float], high: tuple[str, float]) -> None:
    first, second = (_positive(check, check.settings.get(n, d), n) for n, d in (low, high))
    if first >= second:
        raise ValueError(f"check {check.id}: {low[0]} must be below {high[0]}")


def _flags(check: Check, *names: str) -> None:
    for name in names:
        if not isinstance(check.settings.get(name, False), bool):
            raise ValueError(f"check {check.id}: {name} must be true or false")


def _names(check: Check, name: str, pattern: re.Pattern[str], most: int, least: int = 0) -> None:
    value = check.settings.get(name, [])
    if name not in check.settings and not least:
        return
    if (
        not isinstance(value, list)
        or not least <= len(value) <= most
        or not all(isinstance(n, str) and pattern.fullmatch(n) for n in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError(f"check {check.id}: {name} must be a list of {least} to {most} names")


def timers(check: Check) -> None:
    """``timers``: per systemd timer the most hours between two runs."""
    _known(check, {"timers"})
    found = check.settings.get("timers")
    if (
        not isinstance(found, dict)
        or not 1 <= len(found) <= MAX_TIMERS
        or not all(isinstance(n, str) and TIMER.fullmatch(n) for n in found)
    ):
        raise ValueError(
            f"check {check.id}: timers must name 1 to {MAX_TIMERS} units that end in .timer"
        )
    for name, hours in found.items():
        _positive(check, hours, name)


def mac_security(check: Check) -> None:
    """``accept_off`` (none): the parts of macOS' protection that may be off."""
    _known(check, {"accept_off"})
    off = check.settings.get("accept_off", [])
    if not isinstance(off, list) or not all(o in MAC_PARTS for o in off):
        raise ValueError(f"check {check.id}: accept_off must be a list of {', '.join(MAC_PARTS)}")


def time_machine(check: Check) -> None:
    """``warn_hours`` (48), ``fail_hours`` (168)."""
    _known(check, {"warn_hours", "fail_hours"})
    _rising(check, ("warn_hours", 48), ("fail_hours", 168))


def load(check: Check) -> None:
    """``warn_per_cpu`` (1.5), ``fail_per_cpu`` (4)."""
    _known(check, {"warn_per_cpu", "fail_per_cpu"})
    _rising(check, ("warn_per_cpu", 1.5), ("fail_per_cpu", 4))


def temperature(check: Check) -> None:
    """``sensors`` (the processor), ``warn_celsius`` (80), ``fail_celsius`` (95)."""
    _known(check, {"sensors", "warn_celsius", "fail_celsius"})
    _rising(check, ("warn_celsius", 80), ("fail_celsius", 95))
    if "sensors" in check.settings:
        _names(check, "sensors", SENSOR, MAX_SENSORS, least=1)


def backup(check: Check) -> None:
    """``marker``, ``max_age_hours`` (26), ``restore_marker``, ``restore_max_age_days`` (35)."""
    _known(check, {"marker", "max_age_hours", "restore_marker", "restore_max_age_days"})
    for name in ("marker", "restore_marker"):
        value = check.settings.get(name)
        if name == "restore_marker" and name not in check.settings:
            continue
        if not isinstance(value, str) or not MARKER.fullmatch(value):
            raise ValueError(
                f"check {check.id}: {name} must be the name of a marker in the agent's"
                " configuration"
            )
    if "restore_max_age_days" in check.settings and "restore_marker" not in check.settings:
        raise ValueError(f"check {check.id}: restore_max_age_days needs restore_marker")
    _above_zero(check, "max_age_hours", "restore_max_age_days")


def disk_health(check: Check) -> None:
    """``disks`` (none), ``max_bad_sectors`` (0), ``warn_wear_percent`` (90)."""
    _known(check, {"disks", "max_bad_sectors", "warn_wear_percent"})
    _names(check, "disks", DISK, MAX_DISKS)
    bad = check.settings.get("max_bad_sectors", 0)
    if isinstance(bad, bool) or not isinstance(bad, int) or bad < 0:
        raise ValueError(f"check {check.id}: max_bad_sectors must be a whole number, 0 or more")
    _above_zero(check, "warn_wear_percent")


def mirror(check: Check) -> None:
    """``mirror_disks`` (2), ``max_scrub_age_days`` (40)."""
    _known(check, {"mirror_disks", "max_scrub_age_days"})
    disks = check.settings.get("mirror_disks", 2)
    if isinstance(disks, bool) or not isinstance(disks, int) or not 2 <= disks <= MAX_MIRROR_DISKS:
        raise ValueError(
            f"check {check.id}: mirror_disks must be a whole number from 2 to {MAX_MIRROR_DISKS}"
        )
    _above_zero(check, "max_scrub_age_days")


def containers(check: Check) -> None:
    """``containers`` (required): the names that must run."""
    _known(check, {"containers"})
    _names(check, "containers", CONTAINER, MAX_CONTAINERS, least=1)


def ports(check: Check) -> None:
    """``ports`` (required): ``tcp:445``, ``http:8080`` or ``https:9090:401``."""
    _known(check, {"ports"})
    _names(check, "ports", PORT, MAX_PORTS, least=1)
    if any(int(port.split(":")[1]) > 65535 for port in check.settings["ports"]):
        raise ValueError(f"check {check.id}: a port is a number from 1 to 65535")


def security_updates(check: Check) -> None:
    """``warn_days`` (2), ``fail_days`` (7), ``max_list_age_days`` (3)."""
    _known(check, {"warn_days", "fail_days", "max_list_age_days"})
    _rising(check, ("warn_days", 2), ("fail_days", 7))
    _above_zero(check, "max_list_age_days")


def firewall(check: Check) -> None:
    """``trusted_interfaces`` (none)."""
    _known(check, {"trusted_interfaces"})
    _names(check, "trusted_interfaces", INTERFACE, MAX_INTERFACES)


def ssh(check: Check) -> None:
    """``allow_password_for_some`` (false), ``allow_root_key`` (false)."""
    _known(check, {"allow_password_for_some", "allow_root_key"})
    _flags(check, "allow_password_for_some", "allow_root_key")


def fail2ban(check: Check) -> None:
    """``jails`` (required), ``jump_least`` (20), ``jump_factor`` (3), ``max_log_quiet_hours``
    (48)."""
    _known(check, {"jails", "jump_least", "jump_factor", "max_log_quiet_hours"})
    _names(check, "jails", JAIL, MAX_JAILS, least=1)
    _above_zero(check, "jump_least", "jump_factor", "max_log_quiet_hours")


HEALTH: dict[str, Callable[[Check], None]] = {
    "timers": timers,
    "load": load,
    "mac_security": mac_security,
    "time_machine": time_machine,
    "temperature": temperature,
    "backup": backup,
    "disk_health": disk_health,
    "mirror": mirror,
    "containers": containers,
    "ports": ports,
    "security_updates": security_updates,
    "firewall": firewall,
    "ssh": ssh,
    "fail2ban": fail2ban,
}
