"""Check types ``containers`` and ``ports``: does what should run here answer.

``containers`` reads the file of ``mvd-agent-facts``, which asks Docker and Podman every hour.
``ports`` connects to the machine's own address on its network, for a service that cannot be
seen from outside. The address is never a setting, so MVD cannot point the agent at another
machine; of an answer only the status code is looked at.
"""

from __future__ import annotations

import http.client
import re
import socket
import ssl
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks import facts_file
from mvd_agent.checks.result import Previous, Result, only
from mvd_agent.facts import DEFAULT_OUT

CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
# ``tcp:445``, ``http:8080`` or ``https:9090:401``: the last is the only status that is right.
PORT = re.compile(r"(?:tcp|https?):([1-9][0-9]{0,4})|https?:([1-9][0-9]{0,4}):([1-5][0-9]{2})")
MAX_CONTAINERS = 30
MAX_PORTS = 20
NAMES_SHOWN = 3
TIMEOUT = 5  # one check has 20 seconds in all, and the ports are tried side by side


def _names(raw: Mapping[str, Any], key: str, pattern: re.Pattern[str], most: int) -> list[str]:
    value = raw.get(key)
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= most
        or not all(isinstance(n, str) and pattern.fullmatch(n) for n in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError(f"{key} must be a list of 1 to {most} different names")
    return value


def _some(names: list[str]) -> str:
    more = len(names) - NAMES_SHOWN
    return ", ".join(names[:NAMES_SHOWN]) + (f" (+{more})" if more > 0 else "")


@dataclass(frozen=True)
class ContainersCheck:
    facts: Path = DEFAULT_OUT

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {"containers"})
        wanted = _names(raw, "containers", CONTAINER, MAX_CONTAINERS)
        try:
            found = facts_file.read(self.facts, now).get("containers")
        except facts_file.FactsError as exc:
            return exc.result()
        if not isinstance(found, list):
            return Result(
                "unknown",
                "Not measured: Docker or Podman gives no answer",
                "Niet gemeten: Docker of Podman geeft geen antwoord",
                facts={"error": "no_containers"},
            )
        known = {c.get("own", c.get("name")): c for c in found if isinstance(c, dict)}
        down = [n for n in wanted if known.get(n, {}).get("state") != "running"]
        sick = [n for n in wanted if n not in down and known[n].get("unhealthy") is True]
        metrics = {"down": float(len(down)), "unhealthy": float(len(sick))}
        if down:
            return Result(
                "failed", f"Not running: {_some(down)}", f"Draait niet: {_some(down)}", metrics
            )
        if sick:
            return Result(
                "failed",
                f"Runs, but says it does not work: {_some(sick)}",
                f"Draait, maar zegt zelf dat het niet werkt: {_some(sick)}",
                metrics,
            )
        return Result("healthy", "All containers run", "Alle containers draaien", metrics)


def own_address() -> str | None:
    """The address of this machine on its own network. Nothing is sent for this: a UDP socket
    that is connected only asks the kernel which address it would use (192.0.2.1 is nobody's)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            address = str(sock.getsockname()[0])
    except OSError:
        return None
    return None if address == "0.0.0.0" else address  # noqa: S104 - compared, not bound


def answers(address: str, wanted: str) -> bool:
    """Whether one port accepts a connection, or its page gives the right status."""
    kind, port, *status = wanted.split(":")
    if kind == "tcp":
        try:
            with socket.create_connection((address, int(port)), timeout=TIMEOUT):
                return True
        except OSError:
            return False
    page: http.client.HTTPConnection
    if kind == "https":
        # The machine asks itself by address, so no certificate can fit.
        context = ssl._create_unverified_context()  # noqa: S323
        page = http.client.HTTPSConnection(address, int(port), timeout=TIMEOUT, context=context)
    else:
        page = http.client.HTTPConnection(address, int(port), timeout=TIMEOUT)
    try:
        page.request("GET", "/", headers={"User-Agent": "mvd-agent"})
        code = page.getresponse().status
    except (OSError, http.client.HTTPException):
        return False
    finally:
        page.close()
    return code == int(status[0]) if status else code < 500


@dataclass(frozen=True)
class PortsCheck:
    address: Callable[[], str | None] = own_address

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {"ports"})
        wanted = _names(raw, "ports", PORT, MAX_PORTS)
        if any(int(w.split(":")[1]) > 65535 for w in wanted):
            raise ValueError("a port is a number from 1 to 65535")
        address = self.address()
        if address is None:
            return Result(
                "unknown",
                "Not measured: this machine has no address on a network",
                "Niet gemeten: deze machine heeft geen adres op een netwerk",
                facts={"error": "no_address"},
            )
        with ThreadPoolExecutor(len(wanted)) as pool:
            good = list(pool.map(lambda w: answers(address, w), wanted))
        down = [w for w, fine in zip(wanted, good, strict=True) if not fine]
        metrics = {"down": float(len(down))}
        if down:
            return Result(
                "failed",
                f"No right answer on this machine: {_some(down)}",
                f"Geen goed antwoord op deze machine: {_some(down)}",
                metrics,
            )
        return Result("healthy", "All ports answer", "Alle poorten geven antwoord", metrics)
