"""Monitor type `dns`: does a name resolve, and to the expected addresses.

Settings: host (required), timeout_seconds (10, the limit for resolving), expect (list of
addresses; if given, the answer must be exactly this set). Uses the system resolver, so it
sees what the machine sees.
The expected addresses belong in the private register, not in Git.
"""

from __future__ import annotations

import ipaddress
from datetime import datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import net
from mvd.monitoring.monitors.common import (
    Field,
    plain_error,
    result,
    timeout,
    timeout_field,
)
from mvd.monitoring.registry import Check

FIELDS = (
    Field("host", "text", required=True),
    Field("expect", "list"),
    timeout_field(),
)


def validate(check: Check) -> None:
    host = check.settings.get("host")
    if not isinstance(host, str) or not host or "/" in host:
        raise ValueError(f"check {check.id}: host must be a plain host name")
    expect = check.settings.get("expect")
    if expect is not None:
        if not isinstance(expect, list) or not expect:
            raise ValueError(f"check {check.id}: expect must be a list of addresses")
        for value in expect:
            try:
                ipaddress.ip_address(str(value))
            except ValueError as exc:
                raise ValueError(f"check {check.id}: {value!r} is not an address") from exc


def resolve(host: str, seconds: float = 10.0) -> set[str]:
    """The addresses of a name; the system resolver runs in a worker with a time limit."""
    return set(net.resolve(host, 0, net.Deadline(seconds)))


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    host = str(check.settings["host"])
    try:
        found = resolve(host, timeout(check))
    except OSError as exc:
        en, nl = plain_error(exc)
        return result(check, now, Status.FAILED, en, nl, facts={"error": type(exc).__name__})
    facts: dict[str, str | int | float | bool] = {"addresses": len(found)}
    expect = check.settings.get("expect")
    if expect is not None:
        wanted = {str(ipaddress.ip_address(str(v))) for v in expect}
        if found != wanted:
            return result(
                check,
                now,
                Status.FAILED,
                "Resolves to other addresses than expected",
                "Wijst naar andere adressen dan verwacht",
                facts=facts,
            )
    return result(
        check, now, Status.HEALTHY, "Resolves as expected", "Lost op zoals verwacht", facts=facts
    )
