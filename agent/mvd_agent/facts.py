"""``mvd-agent-facts``: the few things only root can read, for an agent that is not root.

The agent runs as an unprivileged user and has no way to ask root for anything. Instead a
timer on the machine starts this program as root. It takes no input from the agent or from
MVD, uses no network, runs a fixed list of programs that only read, and writes one small file
that the agent may read. What goes in is picked field by field: no serial numbers, no models
and no raw output.

    {"version": 1, "taken_at": 1767268800, "disks": {"sda": {"state": "ok", ...}}}

``disks`` is null when ``smartctl`` is not installed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mvd_agent.messages import text

VERSION = 1
DEFAULT_OUT = Path("/run/mvd-agent-facts/facts.json")
MAX_DISKS = 16
TIMEOUT = 20
# Fixed, so nothing in the environment chooses which program root starts.
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
DISK = re.compile(r"[a-z][a-z0-9]{1,31}")
# Reallocated, pending and uncorrectable sectors.
BAD_SECTORS = (5, 197, 198)

Run = Callable[[list[str]], "tuple[int, str] | None"]


def run(argv: list[str]) -> tuple[int, str] | None:
    """The exit code and output of one of the fixed programs, or None when it is not there."""
    program = shutil.which(argv[0], path=PATH)
    if program is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument lists, no shell
            [program, *argv[1:]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT,
            check=False,
            env={"PATH": PATH, "LC_ALL": "C"},
            cwd="/",
        )
    except (OSError, subprocess.TimeoutExpired):
        return 255, ""
    return done.returncode, done.stdout


# -- disks --------------------------------------------------------------------------------


def disk_names(sys_block: Path = Path("/sys/block")) -> list[str]:
    """The real, fixed disks: a loop, RAM or RAID device has no ``device`` in ``/sys``."""
    found = []
    for entry in sorted(sys_block.glob("*")):
        if not DISK.fullmatch(entry.name) or not (entry / "device").exists():
            continue
        try:
            removable = (entry / "removable").read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            removable = "0"
        if removable == "0" and not entry.name.startswith("sr"):
            found.append(entry.name)
    return found[:MAX_DISKS]


def _whole(value: Any) -> int | None:
    good = isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63
    return value if good else None


def _part(data: Any, *keys: str) -> Any:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def disk(code: int, output: str) -> dict[str, Any]:
    """What counts from ``smartctl --json``. The exit code is a set of bits; bit 0 says that
    smartctl does not know this kind of device."""
    try:
        data = json.loads(output)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"state": "error"}
    passed = _part(data, "smart_status", "passed")
    if not isinstance(passed, bool):
        if code & 1 or _part(data, "smart_support", "available") is False:
            return {"state": "unsupported"}
        # ``--nocheck=standby,0`` ends with 0 and without a verdict for a disk that sleeps.
        return {"state": "asleep" if code == 0 else "error"}
    found: dict[str, Any] = {"state": "ok", "passed": passed}
    table = _part(data, "ata_smart_attributes", "table")
    if isinstance(table, list):
        raw = [
            _whole(_part(row, "raw", "value")) for row in table if _part(row, "id") in BAD_SECTORS
        ]
        known = [value for value in raw if value is not None]
        if known:
            found["bad_sectors"] = sum(known)
    log = _part(data, "nvme_smart_health_information_log")
    for name, value in (
        ("critical_warning", _whole(_part(log, "critical_warning"))),
        ("wear_percent", _whole(_part(log, "percentage_used"))),
        ("bad_sectors", _whole(_part(log, "media_errors"))),
    ):
        if value is not None:
            found[name] = value
    return found


def disks(names: Sequence[str], runner: Run = run) -> dict[str, Any] | None:
    found = {}
    for name in names:
        answer = runner(
            [
                "smartctl",
                "--json=c",
                "--nocheck=standby,0",  # never wake a sleeping disk
                "--info",
                "--health",
                "--attributes",
                f"/dev/{name}",
            ]
        )
        if answer is None:
            return None
        found[name] = disk(*answer)
    return found


# -- the file -----------------------------------------------------------------------------


def collect(now: float, names: Sequence[str] | None = None, runner: Run = run) -> dict[str, Any]:
    return {
        "version": VERSION,
        "taken_at": int(now),
        "disks": disks(disk_names() if names is None else names, runner),
    }


def write(path: Path, facts: dict[str, Any]) -> None:
    """Replace the file in one step; its group (the agent's) may read it, others may not."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            os.fchmod(fh.fileno(), 0o640)
            json.dump(facts, fh)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent-facts", description=text("facts.help"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=text("facts.out.help"))
    args = parser.parse_args(argv)
    try:
        write(args.out, collect(time.time()))
    except OSError as exc:
        print(text("facts.error", path=args.out, kind=type(exc).__name__), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
