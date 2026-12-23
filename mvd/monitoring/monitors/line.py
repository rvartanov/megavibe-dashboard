"""Monitor type `line`: does MVD's own internet line work.

For an MVD that stands at home or in an office. When the line drops, everything on the other
side of it seems broken at once. With one check of this type the runner notes the line as the
problem and leaves the rest out until it is back (:mod:`mvd.monitoring.runner`).

Settings: addresses (at least two public IP addresses of different services, with or without
a port; 443 without one), timeout_seconds (5, for each address). The line works when one of
them accepts a connection; nothing is sent. No names: looking one up needs the line itself.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from datetime import datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import net
from mvd.monitoring.monitors.common import Field, result, timeout, timeout_field
from mvd.monitoring.registry import Check

TYPE = "line"
DEFAULT_PORT = 443
SECONDS = 5.0
MOST = 5

FIELDS = (Field("addresses", "list", required=True), timeout_field(SECONDS))


def _addresses(check: Check) -> list[tuple[str, int]]:
    value = check.settings.get("addresses")
    found: dict[str, int] = {}
    for text in value if isinstance(value, list) else ():
        try:
            host, port = _address(str(text))
        except ValueError:
            raise ValueError(
                f"check {check.id}: addresses must be public IP addresses, with or without a port"
            ) from None
        found.setdefault(host, port)
    if not 2 <= len(found) <= MOST:
        raise ValueError(f"check {check.id}: addresses must be 2 to {MOST} different ones")
    return list(found.items())


def _address(text: str) -> tuple[str, int]:
    try:
        host, port = str(ipaddress.ip_address(text)), DEFAULT_PORT
    except ValueError:
        parts = urllib.parse.urlsplit(f"//{text}")
        if parts.netloc != text or parts.username is not None or not parts.port:
            raise ValueError(text) from None
        host, port = str(ipaddress.ip_address(parts.hostname or "")), parts.port
    if not net.is_public(host):
        raise ValueError(text)
    return host, port


def validate(check: Check) -> None:
    _addresses(check)
    timeout(check, SECONDS)


def run(check: Check, now: datetime) -> Observation:
    seconds = timeout(check, SECONDS)
    for host, port in _addresses(check):
        try:
            net.connect(host, port, net.Deadline(seconds)).close()
        except OSError:  # includes timeouts and the deadline
            continue
        return result(check, now, Status.HEALTHY, "The line works", "De lijn werkt")
    return result(
        check,
        now,
        Status.FAILED,
        "No internet here. What lies outside is not checked until the line is back.",
        "Geen internet hier. Wat buiten ligt, wordt pas weer nagekeken als de lijn terug is.",
    )


def needs_line(check: Check) -> bool:
    """Whether a bad result of this check can come from the line. Only a check that names an
    address on the own network surely does not use it. A report that stays away may come
    from anywhere, so it counts as one from outside."""
    if check.type == TYPE:
        return False
    host = check.settings.get("host")
    if check.type == "http":
        try:
            host = urllib.parse.urlsplit(str(check.settings.get("url"))).hostname
        except ValueError:
            return True
    if check.type not in ("http", "tls", "tcp") or not isinstance(host, str):
        return True
    if host == "localhost" or host.endswith(".local"):
        return False
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return True  # a name has to be looked up
    return not (address.is_private or address.is_loopback or address.is_link_local)
