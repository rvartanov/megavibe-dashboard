"""Monitor type `tcp`: does a device or service accept a connection on a port.

For devices and services that have no web page to look at: a NAS, a printer, a router, a
file share, an SSH server. Nothing is sent; the connection is opened and closed.

Settings: host (required), port (required, 1 to 65535), slow_ms (1000), timeout_seconds (10,
the total time).
"""

from __future__ import annotations

import time
from datetime import datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import net
from mvd.monitoring.monitors.common import (
    Field,
    plain_error,
    port_field,
    result,
    setting_int,
    slow_field,
    timeout,
    timeout_field,
)
from mvd.monitoring.registry import Check

FIELDS = (
    Field("host", "text", required=True),
    port_field(),
    slow_field(1000),
    timeout_field(),
)


def validate(check: Check) -> None:
    host = check.settings.get("host")
    if not isinstance(host, str) or not 0 < len(host) <= 253 or any(c in host for c in "/ @"):
        raise ValueError(f"check {check.id}: host must be a plain host name or address")
    port = check.settings.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"check {check.id}: port must be a whole number from 1 to 65535")


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    host = str(check.settings["host"]).strip("[]")
    port = int(check.settings["port"])
    slow_ms = setting_int(check, "slow_ms", 1000)
    started = time.monotonic()
    try:
        net.connect(host, port, net.Deadline(timeout(check))).close()
    except (OSError, ValueError) as exc:  # includes timeouts and the deadline
        en, nl = plain_error(exc)
        return result(check, now, Status.FAILED, en, nl, facts={"error": type(exc).__name__})
    ms = round((time.monotonic() - started) * 1000, 1)
    metrics = {"connect_ms": ms}
    if ms > slow_ms:
        return result(
            check,
            now,
            Status.DEGRADED,
            f"Answers slowly ({ms:.0f} ms)",
            f"Antwoordt traag ({ms:.0f} ms)",
            metrics=metrics,
        )
    return result(check, now, Status.HEALTHY, "Answers", "Antwoordt", metrics=metrics)
