"""The settings the editor offers for the checks a machine's agent measures (#214).

The functions in :mod:`mvd.monitoring.monitors.agent` and ``agent_health`` have the last word.
``snmp`` is not here on purpose: which device is asked and which sign-in from the vault it gets
stays a choice of who runs the server (issue #19). What is here only names things on the machine
that reports; the agent reads them with its own few rights and never gets a command.
"""

from __future__ import annotations

from collections.abc import Mapping

from mvd.monitoring.monitors.common import Field
from mvd.monitoring.registry import AWAY, MAX_AWAY_DAYS

_ABOVE_ZERO = 0.01
# Of every check a machine measures: empty for a machine that is always on.
AWAY_FIELD = Field(AWAY, "int", minimum=1, maximum=MAX_AWAY_DAYS)


def _percent(name: str, default: int) -> Field:
    return Field(name, "int", default=default, minimum=1, maximum=100)


def _number(name: str, default: float, maximum: float) -> Field:
    return Field(name, "number", default=default, minimum=_ABOVE_ZERO, maximum=maximum)


AGENT_FIELDS: Mapping[str, tuple[Field, ...]] = {
    "disk": (
        Field("path", "text", default="/"),
        _percent("warn_percent", 80),
        _percent("fail_percent", 90),
        Field("mount", "flag", default=False),
    ),
    "memory": (_percent("warn_percent", 90), _percent("fail_percent", 97)),
    "units": (Field("require", "list"), Field("ignore", "list")),
    "timers": (Field("timers", "hours", required=True),),
    "load": (_number("warn_per_cpu", 1.5, 1000), _number("fail_per_cpu", 4, 1000)),
    "temperature": (
        Field("sensors", "list"),
        _number("warn_celsius", 80, 150),
        _number("fail_celsius", 95, 150),
    ),
    "reboot": (),
    "mac_security": (Field("accept_off", "list"),),
    "time_machine": (_number("warn_hours", 48, 9000), _number("fail_hours", 168, 9000)),
    "backup": (
        Field("marker", "text", required=True),
        _number("max_age_hours", 26, 9000),
        Field("restore_marker", "text"),
        _number("restore_max_age_days", 35, 3660),
    ),
    "disk_health": (
        Field("disks", "list"),
        Field("max_bad_sectors", "int", default=0, minimum=0, maximum=100_000),
        _number("warn_wear_percent", 90, 100),
    ),
    "mirror": (
        Field("mirror_disks", "int", default=2, minimum=2, maximum=16),
        _number("max_scrub_age_days", 40, 3660),
    ),
    "containers": (Field("containers", "list", required=True),),
    "ports": (Field("ports", "list", required=True),),
    "security_updates": (
        _number("warn_days", 2, 365),
        _number("fail_days", 7, 365),
        _number("max_list_age_days", 3, 365),
    ),
    "firewall": (Field("trusted_interfaces", "list"),),
    "ssh": (
        Field("allow_password_for_some", "flag", default=False),
        Field("allow_root_key", "flag", default=False),
    ),
    "fail2ban": (
        Field("jails", "list", required=True),
        _number("jump_least", 20, 1_000_000),
        _number("jump_factor", 3, 1000),
        _number("max_log_quiet_hours", 48, 9000),
    ),
}
