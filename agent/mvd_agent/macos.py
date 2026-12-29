"""What the agent reads on a Mac, read only, without root and with fixed commands.

On a Mac there is no ``/proc``, systemd or ``ss``; this module gives the same answers from what
macOS has. What a Mac does not have (systemd units, containers, the journal) is left out, and
what cannot be read is ``unknown``, never "fine". Parsing is split from running a program, for
the tests. The checks of a Mac are in :mod:`mvd_agent.checks.mac`; nothing of the checks is
imported here, because they import this.
"""

from __future__ import annotations

import plistlib
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mvd_agent.collect import MAX_ITEMS, _run

ACTIVE = sys.platform == "darwin"
TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
MAX_PLIST = 1024 * 1024
MAX_DAEMONS = 50  # each one is a program to run
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@-]{0,120}")

Runner = Callable[[list[str]], "str | None"]


def tailscale(given: str | None) -> str | None:
    """The command of the Tailscale app, which is not on the path."""
    return given or (TAILSCALE if ACTIVE and Path(TAILSCALE).exists() else None)


def read_plist(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            found = plistlib.loads(fh.read(MAX_PLIST))
    except (OSError, ValueError, plistlib.InvalidFileException, OverflowError):
        return None
    except Exception:  # noqa: BLE001 - expat has errors of its own for a broken file
        return None
    return found if isinstance(found, dict) else None


# -- what runs --------------------------------------------------------------------------


def parse_netstat(text: str) -> set[tuple[str, int]]:
    """The listening addresses of ``netstat -an -p tcp``: ``tcp4 0 0 127.0.0.1.80 *.* LISTEN``."""
    found = set()
    for line in text.splitlines():
        words = line.split()
        if len(words) < 6 or not words[0].startswith("tcp") or words[5] != "LISTEN":
            continue
        bind, _, port = words[3].rpartition(".")
        if port.isdigit() and 1 <= int(port) <= 65535:
            found.add((bind.split("%", 1)[0][:64] or "*", int(port)))
    return found


def parse_lsof(text: str) -> dict[tuple[str, int], str]:
    """The program per address from ``lsof -F cn``: ``c`` starts a program, ``n`` is an address."""
    found: dict[tuple[str, int], str] = {}
    program = ""
    for line in text.splitlines():
        if line.startswith("c"):
            program = line[1:65]
        elif line.startswith("n") and program:
            bind, _, port = line[1:].rpartition(":")
            if port.isdigit():
                found.setdefault((bind.strip("[]").split("%", 1)[0][:64], int(port)), program)
    return found


def listeners(runner: Runner = _run) -> tuple[list[dict[str, Any]] | None, bool]:
    """Every listening port, and whether the list is whole. Without root only the programs of the
    agent's own user are named, each by its own address: the same port on another address may be
    of somebody else.

    On macOS 27 ``netstat`` gave the agent nothing, without an error, while a shell got it all.
    Then only the ports of the agent's own user are known, from ``lsof``. None when both say
    nothing: a Mac without a single open port is one that could not be read."""
    ports = parse_netstat(runner(["/usr/sbin/netstat", "-anl", "-p", "tcp"]) or "")
    names = parse_lsof(runner(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "cn"]) or "")
    found = [
        {"bind": bind, "port": port, "process": names.get((bind, port))}
        for bind, port in sorted(ports or names, key=lambda p: (p[1], p[0]))
    ][:MAX_ITEMS]
    return found or None, bool(ports)


def labels(folder: Path) -> list[str]:
    """The launchd programs that a folder defines, without those of macOS."""
    found = set()
    try:
        files = sorted(folder.glob("*.plist"))[:MAX_ITEMS]
    except OSError:
        return []
    for path in files:
        label = (read_plist(path) or {}).get("Label", path.stem)
        if isinstance(label, str) and LABEL.fullmatch(label) and not label.startswith("com.apple."):
            found.add(label)
    return sorted(found)


def parse_launchctl(text: str) -> dict[str, str]:
    """``launchctl list``: the process, the last exit code and the label. A program that is not
    running is only wrong when it ended with an error."""
    found = {}
    fine = ("0", "-", "-15")  # -15: it was asked to stop
    for line in text.splitlines():
        words = line.split("\t")
        if len(words) == 3 and words[2] != "Label":
            pid, code, label = words
            found[label] = "active" if pid.isdigit() else "inactive" if code in fine else "failed"
    return found


def services(
    root: Path = Path("/"), home: Path | None = None, runner: Runner = _run
) -> list[dict[str, str]] | None:
    """The launchd agents and daemons that somebody installed, with their state."""
    listed = runner(["/bin/launchctl", "list"])
    if listed is None:
        return None
    mine = parse_launchctl(listed)
    library = root / "Library"
    found = {
        label: mine.get(label, "inactive")
        for folder in (library / "LaunchAgents", (home or Path.home()) / "Library/LaunchAgents")
        for label in labels(folder)
    }
    for label in labels(library / "LaunchDaemons")[:MAX_DAEMONS]:
        shown = runner(["/bin/launchctl", "print", f"system/{label}"])
        running = re.search(r"^\s*state = running$", shown or "", re.MULTILINE)
        found[label] = "unknown" if shown is None else "active" if running else "inactive"
    return [{"name": name, "state": found[name]} for name in sorted(found)][:MAX_ITEMS]
