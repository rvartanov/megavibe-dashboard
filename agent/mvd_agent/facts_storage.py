"""What ``mvd-agent-facts`` says about mirrored disks and about files of a backup.

The mirrors are read from what the kernel (``/sys/fs/btrfs``) and the last check of all data
(``/var/lib/btrfs``) left behind, without starting a program. Of a backup file only the time
is kept: never a name, a size or what is in it. Which files that are is said on the command
line of ``mvd-agent-facts``, so by root on the machine; neither the agent nor MVD can choose.
"""

from __future__ import annotations

import glob
import re
import stat
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
FILESYSTEM = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MAX_MIRRORS = 8
MAX_READ = 64 * 1024
TIMEOUT = 10  # a network folder that is gone can block for ever
# What the check of all data counts as wrong. ``corrected_errors`` are in these already.
SCRUB_ERRORS = ("read_errors", "super_errors", "verify_errors", "csum_errors")


def _read(path: Path) -> str | None:
    try:
        with path.open(encoding="ascii", errors="replace") as fh:
            return fh.read(MAX_READ)
    except OSError:
        return None


def _errors(text: str | None) -> int | None:
    """The sum of the counters of one disk (``write_errs 0`` and so on); None when unknown."""
    rows = [line.split() for line in (text or "").splitlines()]
    if not rows or not all(len(row) == 2 and row[1].isdecimal() for row in rows):
        return None
    return sum(int(row[1]) for row in rows)


def _scrub(text: str | None, uuid: str, disks: set[str]) -> dict[str, Any] | None:
    """The last check of all data; None when not every disk had one."""
    found: dict[str, dict[str, int]] = {}
    for line in (text or "").splitlines():
        head, _, rest = line.partition("|")
        filesystem, _, disk = head.partition(":")
        if filesystem == uuid and disk in disks:
            pairs = (part.partition(":") for part in rest.split("|"))
            found[disk] = {key: int(value) for key, _, value in pairs if value.isdecimal()}
    if not disks or set(found) != disks or not all("t_start" in row for row in found.values()):
        return None
    # Right after the start the program writes a zero for a few seconds.
    fresh = any(row["t_start"] == 0 for row in found.values())
    return {
        "started": min(row["t_start"] for row in found.values()),
        "resumed": 0 if fresh else max(row.get("t_resumed", 0) for row in found.values()),
        "finished": all(row.get("finished") == 1 for row in found.values()),
        "canceled": any(row.get("canceled") == 1 for row in found.values()),
        "errors": sum(row.get(key, 0) for row in found.values() for key in SCRUB_ERRORS),
    }


def _single(allocation: Path) -> bool | None:
    """Whether a part of the data has no second copy; None when that cannot be read."""
    for kind in ("data", "metadata", "system", "mixed"):
        for profile in ("single", "raid0", "dup"):
            used = _read(allocation / kind / profile / "used_bytes")
            if used is not None and used.strip().isdecimal() and int(used) > 0:
                return True
    # Small file systems keep data and metadata together, as ``mixed``.
    return False if any((allocation / k).is_dir() for k in ("data", "mixed")) else None


def mirrors(root: Path = Path("/")) -> list[dict[str, Any]]:
    """Every btrfs that is mounted, one or more disks."""
    found = []
    for entry in sorted((root / "sys/fs/btrfs").glob("*")):
        if not FILESYSTEM.fullmatch(entry.name):
            continue
        # Number 0 is the new disk while an old one is being replaced; it does not count yet.
        numbers = (d for d in entry.glob("devinfo/*") if d.name.isdecimal() and d.name != "0")
        disks = {d.name: d for d in numbers}
        gone = {name: _read(d / "missing") for name, d in disks.items()}
        present = {name for name, value in gone.items() if (value or "").strip() == "0"}
        counts = [_errors(_read(disks[name] / "error_stats")) for name in sorted(present)]
        label = (_read(entry / "label") or "").strip()
        found.append(
            {
                "name": label if LABEL.fullmatch(label) else "btrfs",
                "disks": len(present),
                "missing": sum((v or "").strip() == "1" for v in gone.values()),
                "errors": None if None in counts else sum(c for c in counts if c is not None),
                "single": _single(entry / "allocation"),
                "scrub": _scrub(
                    _read(root / "var/lib/btrfs" / f"scrub.status.{entry.name}"),
                    entry.name,
                    present,
                ),
            }
        )
    return found[:MAX_MIRRORS]


def patterns(pairs: list[str]) -> dict[str, str]:
    """The ``NAME=PATTERN`` pairs of the command line, checked."""
    found: dict[str, str] = {}
    for pair in pairs:
        name, _, pattern = pair.partition("=")
        if not NAME.fullmatch(name) or not pattern.startswith("/") or name in found:
            raise ValueError("a backup file is NAME=/absolute/pattern, each name once")
        found[name] = pattern
    return found


def _newest(pattern: str) -> int | None:
    times = []
    for path in glob.iglob(pattern):
        try:
            info = Path(path).stat()
        except OSError:
            continue
        # An empty file is what a failed copy leaves behind.
        if stat.S_ISREG(info.st_mode) and info.st_size:
            times.append(int(info.st_mtime))
    return max(times, default=None)


def newest(wanted: Mapping[str, str], limit: float = TIMEOUT) -> dict[str, int | bool | None]:
    """When the newest file of each pattern was changed; None when there is no such file, false
    when the folder gave no answer. Each in a thread, so one dead folder holds up nothing."""
    found: dict[str, int | bool | None] = {}
    for name, pattern in wanted.items():
        box: list[int | None] = []
        thread = threading.Thread(target=lambda p=pattern, b=box: b.append(_newest(p)), daemon=True)
        thread.start()
        thread.join(limit)
        found[name] = box[0] if box else False
    return found
