"""Read-only discovery of the ports that listen on this machine.

It only reads what ``ss`` reports. It never connects to a port it finds, never scans a
network and never keeps a process id or command line; it shows the process name only.
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import subprocess
from typing import Any

SYSTEM_PATH = "/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin"
MAX_OUTPUT = 2_000_000
TIMEOUT = 2.5
MAX_LINES = 4096
# A service bound to one of these accepts connections on 127.0.0.1.
LOOPBACK_REACHABLE = ("127.0.0.1", "0.0.0.0", "*")  # noqa: S104 - names, nothing is bound


def _port(raw: str) -> int | None:
    if not re.fullmatch(r"[0-9]{1,5}", raw):
        return None
    number = int(raw)
    return number if 1 <= number <= 65535 else None


def _address(raw: str) -> str | None:
    if not raw or len(raw) > 90:
        return None
    ip, sep, zone = raw.partition("%")  # some versions print %interface
    if sep and not re.fullmatch(r"[A-Za-z0-9_.-]{1,20}", zone):
        return None
    if ip == "*" and not sep:
        return "*"
    try:
        return str(ipaddress.ip_address(ip)) + (sep + zone if sep else "")
    except ValueError:
        return None


def _endpoint(raw: str) -> tuple[str, int] | None:
    if len(raw) > 280 or ":" not in raw:
        return None
    if raw.startswith("["):
        match = re.fullmatch(r"\[([^]]+)\]:(\d{1,5})", raw)
        if not match:
            return None
        host, number = match.groups()
    else:
        host, number = raw.rsplit(":", 1)
    address, port = _address(host), _port(number)
    return (address, port) if address and port else None


def parse_listeners(output: str) -> list[dict[str, Any]]:
    """The TCP listeners of ``ss -H -ltnp`` output, without process ids or arguments."""
    rows: dict[tuple[str, int], dict[str, Any]] = {}
    for line in output.splitlines()[:MAX_LINES]:
        fields = line.split()
        if fields and fields[0] == "tcp":  # the Netid column appears with several protocols
            fields = fields[1:]
        if len(fields) < 4 or fields[0] != "LISTEN":
            continue
        endpoint = _endpoint(fields[3])
        if not endpoint:
            continue
        address, port = endpoint
        owners = re.findall(r'\("([A-Za-z0-9_.-]{1,32})",pid=', " ".join(fields[5:]))
        rows[(address, port)] = {
            "bind": address,
            "port": port,
            "process": ", ".join(sorted(set(owners))) or None,
            "loopback": address in LOOPBACK_REACHABLE,
        }
    return sorted(rows.values(), key=lambda r: (r["port"], r["bind"]))


def listeners() -> tuple[str, list[dict[str, Any]]]:
    """``(state, rows)``: state is ``available``, ``unavailable`` or ``inaccessible``."""
    binary = shutil.which("ss", path=SYSTEM_PATH)
    if not binary:
        return "unavailable", []
    try:
        out = subprocess.run(  # noqa: S603 - fixed arguments, absolute binary
            [binary, "-H", "-ltnp"],
            capture_output=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "inaccessible", []
    if out.returncode or len(out.stdout) > MAX_OUTPUT:
        return "inaccessible", []
    return "available", parse_listeners(out.stdout.decode("utf-8", "replace"))
