"""Monitor type `dns`: does a name resolve, and to the expected addresses.

Settings: host (required), expect (list of addresses; if given, the answer must be
exactly this set). Uses the system resolver, so it sees what the machine sees.
The expected addresses belong in the private register, not in Git.
"""

from __future__ import annotations

import ipaddress
import socket
from datetime import datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors.common import result
from mvd.monitoring.registry import Check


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


def resolve(host: str) -> set[str]:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return {str(ipaddress.ip_address(info[4][0])) for info in infos}


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    host = str(check.settings["host"])
    try:
        found = resolve(host)
    except OSError as exc:
        return result(
            check, now, Status.FAILED, f"Does not resolve: {exc}", f"Naam lost niet op: {exc}"
        )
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
