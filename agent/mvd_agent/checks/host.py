"""Checks of the machine itself: disk, memory, systemd units and a pending restart.

They only read, as the agent's own user. The settings come from MVD, which has checked them;
the only programs that run are fixed ``systemctl`` queries.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Previous, Result

HEALTHY, DEGRADED, FAILED, UNKNOWN = "healthy", "degraded", "failed", "unknown"
MEMINFO = Path("/proc/meminfo")
MOUNTINFO = Path("/proc/self/mountinfo")
OCTAL = re.compile(r"\\([0-7]{3})")  # how the kernel writes a space in a path
REBOOT_REQUIRED = Path("/run/reboot-required")
SYSTEMCTL_TIMEOUT = 10
# The state between two tries of a service that systemd starts again by itself.
RESTARTING = ("auto-restart", "auto-restart-queued")
NAMES_SHOWN = 5


def _judge(used: float, warn: float, fail: float) -> str:
    if used >= fail:
        return FAILED
    return DEGRADED if used >= warn else HEALTHY


def disk(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
    """How full the file system of ``path`` is, in space and in inodes (as ``df`` counts:
    space only root may use counts as used). With ``mount`` the path itself must be a mount."""
    path = str(settings.get("path", "/"))
    if settings.get("mount") and not _mounted(path):
        return Result(FAILED, f"{path} is not mounted", f"{path} is niet aangekoppeld")
    try:
        found = os.statvfs(path)
    except FileNotFoundError:
        return Result(FAILED, f"{path} does not exist", f"{path} bestaat niet")
    taken = found.f_blocks - found.f_bfree
    space = _share(taken, taken + found.f_bavail)
    inodes = _share(found.f_files - found.f_ffree, found.f_files)  # 0 where not counted (btrfs)
    free_gb = round(found.f_bavail * found.f_frsize / 1e9, 1)
    status = _judge(
        max(space, inodes),
        float(settings.get("warn_percent", 80)),
        float(settings.get("fail_percent", 90)),
    )
    metrics = {"used_percent": space, "free_gb": free_gb, "inodes_percent": inodes}
    if inodes > space:
        en = f"{path}: {inodes:.0f}% of the files it can hold are in use"
        nl = f"{path}: {inodes:.0f}% van het aantal mogelijke bestanden is in gebruik"
    else:
        en = f"{path} is {space:.0f}% full, {free_gb:.0f} GB free"
        nl = f"{path} is {space:.0f}% vol, {free_gb:.0f} GB vrij"
    return Result(status, en, nl, metrics)


def _mounted(path: str) -> bool:
    """Whether something is mounted on ``path``, bind mounts included (``os.path.ismount``
    misses a bind mount within one file system)."""
    wanted = os.path.normpath(path)
    for line in MOUNTINFO.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(" ")
        if len(fields) > 4 and OCTAL.sub(lambda m: chr(int(m[1], 8)), fields[4]) == wanted:
            return True
    return False


def _share(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole > 0 else 0.0


def memory(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
    """Memory that programs cannot get any more (what the kernel calls available is free)."""
    sizes: dict[str, int] = {}
    for line in MEMINFO.read_text(encoding="ascii").splitlines():
        name, _, rest = line.partition(":")
        value = rest.split()
        if value and value[0].isdigit():
            sizes[name] = int(value[0])
    total = sizes["MemTotal"]
    used = _share(total - sizes["MemAvailable"], total)
    status = _judge(
        used, float(settings.get("warn_percent", 90)), float(settings.get("fail_percent", 97))
    )
    return Result(
        status,
        f"{used:.0f}% of the memory is in use",
        f"{used:.0f}% van het geheugen is in gebruik",
        {"used_percent": used},
    )


def _systemctl(*args: str) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603 - a fixed query, no shell
            ["systemctl", *args],  # noqa: S607 - found on the path of the agent's unit
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SYSTEMCTL_TIMEOUT,
            check=False,
            env={**os.environ, "LC_ALL": "C", "SYSTEMD_COLORS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def units(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
    """Failed when a unit of ``require`` is not active; degraded when another unit failed or
    waits to be started again after it stopped by itself, except those in ``ignore``.

    A service that goes wrong again and again is never ``failed`` for systemd when it waits long
    enough between two tries. One restart is no problem: MVD wants two bad runs in a row."""
    required = [str(u) for u in settings.get("require") or []]
    ignored = {str(u) for u in settings.get("ignore") or []}
    states = ",".join(("failed", *RESTARTING))
    listed = _systemctl("list-units", f"--state={states}", "--plain", "--no-legend", "--no-pager")
    if listed is None:
        return Result(UNKNOWN, "systemd gives no answer", "systemd geeft geen antwoord")
    # UNIT LOAD ACTIVE SUB DESCRIPTION
    found = [line.split(maxsplit=4) for line in listed.splitlines() if line.split()]
    again = [words[0] for words in found if words[3:4] and words[3] in RESTARTING]
    failed = [words[0] for words in found if words[0] not in again]
    down: list[str] = []
    if required:
        shown = _systemctl("show", "--property=ActiveState", "--value", "--", *required)
        active = [s for s in (shown or "").splitlines() if s.strip()]
        if len(active) != len(required):
            return Result(UNKNOWN, "systemd gives no answer", "systemd geeft geen antwoord")
        down = [
            u for u, s in zip(required, active, strict=True) if s not in ("active", "reloading")
        ]
    other = [u for u in failed if u not in ignored and u not in down]
    looping = [u for u in again if u not in ignored and u not in down]
    metrics = {
        "down": float(len(down)),
        "failed": float(len(other)),
        "restarting": float(len(looping)),
    }
    if down:
        return Result(FAILED, f"Not running: {_some(down)}", f"Draait niet: {_some(down)}", metrics)
    en, nl = [], []
    if other:
        en.append(f"failed: {_some(other)}")
        nl.append(f"mislukt: {_some(other)}")
    if looping:
        en.append(f"keeps restarting: {_some(looping)}")
        nl.append(f"start steeds opnieuw: {_some(looping)}")
    if en:
        return Result(DEGRADED, _sentence(en), _sentence(nl), metrics)
    return Result(HEALTHY, "All services run", "Alle diensten draaien", metrics)


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return text[0].upper() + text[1:]


def _some(names: list[str]) -> str:
    shown = ", ".join(n[:60] for n in names[:NAMES_SHOWN])
    more = len(names) - NAMES_SHOWN
    return f"{shown} (+{more})" if more > 0 else shown


def reboot(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
    """Whether an update asked for a restart. Debian and Ubuntu write the marker only with
    ``unattended-upgrades`` or ``update-notifier-common`` installed."""
    try:
        since = REBOOT_REQUIRED.stat().st_mtime
    except FileNotFoundError:
        since = None
    if since is not None:
        # A later update touches the marker again; the age seen before then still counts.
        days = max(now.timestamp() - since, 0) / 86400
        if previous is not None and "waiting_days" in previous.metrics:
            passed = max((now - previous.at).total_seconds(), 0) / 86400
            days = max(days, previous.metrics["waiting_days"] + passed)
        whole = int(days)
        return Result(
            DEGRADED,
            "A restart is needed to finish updates" + (f" ({whole} days)" if whole > 1 else ""),
            "Een herstart is nodig om updates af te ronden"
            + (f" (al {whole} dagen)" if whole > 1 else ""),
            {"waiting_days": round(days, 3)},
        )
    return Result(HEALTHY, "No restart needed", "Geen herstart nodig")
