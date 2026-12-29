"""The checks as a Mac measures them, read only, without root and with fixed commands.

What cannot be read is ``unknown``, never "fine".
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Fact, Previous, Result, only, rising
from mvd_agent.collect import said
from mvd_agent.macos import Runner, read_plist

DATA_VOLUME = "/System/Volumes/Data"
UPDATES = Path("/Library/Preferences/com.apple.SoftwareUpdate.plist")
LOOKED_WITHIN = timedelta(days=14)  # macOS looks for updates by itself every day or so
VM_LINE = re.compile(r"^(.+?):\s+(\d+)\.?$", re.MULTILINE)

# -- the machine ------------------------------------------------------------------------


def used_memory(vm_stat: str, total: int) -> float | None:
    """The share of memory that programs hold, as Activity Monitor counts it: of apps, wired
    and compressed. Files kept in memory give way at once and do not count."""
    size = re.search(r"page size of (\d+) bytes", vm_stat)
    pages = {m[1].strip('"'): int(m[2]) for m in VM_LINE.finditer(vm_stat)}
    try:
        held = (
            max(pages["Anonymous pages"] - pages["Pages purgeable"], 0)
            + pages["Pages wired down"]
            + pages["Pages occupied by compressor"]
        )
    except KeyError:
        return None
    if size is None or total <= 0:
        return None
    return min(round(100 * held * int(size[1]) / total, 1), 100.0)


def _judge(used: float, warn: float, fail: float) -> str:
    if used >= fail:
        return "failed"
    return "degraded" if used >= warn else "healthy"


def updates(found: Mapping[str, Any] | None, now: datetime) -> Result:
    """Whether macOS found updates that are not installed yet; most of them need a restart."""
    count = None if found is None else found.get("LastRecommendedUpdatesAvailable")
    if found is None or type(count) is not int:
        return Result(
            "unknown", "Waiting updates could not be read", "Wachtende updates zijn niet te lezen"
        )
    if count <= 0:
        looked = found.get("LastSuccessfulDate")
        # A plist holds its times in UTC, without saying so.
        if type(looked) is not datetime or now - looked.replace(tzinfo=UTC) > LOOKED_WITHIN:
            return Result(
                "unknown",
                "macOS has not looked for updates lately",
                "macOS heeft de laatste tijd niet naar updates gezocht",
            )
        return Result("healthy", "No update is waiting", "Er wacht geen update", {"waiting": 0.0})
    listed = found.get("RecommendedUpdates")
    names = [
        str(u.get("Display Name"))[:60]
        for u in (listed if isinstance(listed, list) else [])
        if isinstance(u, dict) and u.get("Display Name")
    ][:5]
    more = f": {', '.join(names)}" if names else ""
    return Result(
        "degraded",
        f"Updates waiting, a restart may be needed ({count}){more}",
        f"Er wachten updates, mogelijk met een herstart ({count}){more}",
        {"waiting": float(count)},
    )


# -- security ---------------------------------------------------------------------------

# Per part: the fixed command, and what its answer says when the part is on or off.
SECURITY: dict[str, tuple[list[str], str, str]] = {
    "FileVault": (["/usr/bin/fdesetup", "status"], r"FileVault is On", r"FileVault is Off"),
    "Firewall": (
        ["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"],
        r"State = [12]\b|Firewall is enabled",
        r"State = 0\b|Firewall is disabled",
    ),
    "Gatekeeper": (
        ["/usr/sbin/spctl", "--status"],
        r"assessments enabled",
        r"assessments disabled",
    ),
    "SIP": (
        ["/usr/bin/csrutil", "status"],
        # "enabled (Custom Configuration)" is partly off, so not this.
        r"status: enabled\.?\s*$",
        r"status: disabled\b",
    ),
}


def on_or_off(name: str, answer: str | None) -> bool | None:
    """None when the answer says neither, or both."""
    _, on, off = SECURITY[name]
    yes, no = (re.search(p, answer or "") is not None for p in (on, off))
    return None if yes == no else yes


# -- Time Machine -----------------------------------------------------------------------


def last_backup(answer: str | None) -> datetime | None:
    """The time in the name of the newest backup, which macOS writes in local time."""
    last = (answer or "").strip().splitlines()[-1:] or [""]
    found = re.search(r"(\d{4}-\d{2}-\d{2}-\d{6})(?:\.backup)?/?$", last[0])
    if found is None:
        return None
    try:
        return datetime.strptime(found[1], "%Y-%m-%d-%H%M%S").astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


# -- the checks -------------------------------------------------------------------------


@dataclass(frozen=True)
class Checks:
    runner: Runner = said
    updates_file: Path = UPDATES

    def disk(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        """How full the volume is. ``/`` is macOS itself, so then the data volume is read. All
        volumes share the space of one container: what is not free is in use."""
        path = str(raw.get("path", "/"))
        real = DATA_VOLUME if path == "/" and os.path.isdir(DATA_VOLUME) else path
        if raw.get("mount") and not os.path.ismount(real):
            return Result("failed", f"{path} is not mounted", f"{path} is niet aangekoppeld")
        try:
            found = os.statvfs(real)
        except FileNotFoundError:
            return Result("failed", f"{path} does not exist", f"{path} bestaat niet")
        if found.f_blocks <= 0:
            return Result("unknown", f"{path} could not be read", f"{path} is niet te lezen")
        used = round(100 * (found.f_blocks - found.f_bavail) / found.f_blocks, 1)
        free = round(found.f_bavail * found.f_frsize / 1e9, 1)
        return Result(
            _judge(used, float(raw.get("warn_percent", 80)), float(raw.get("fail_percent", 90))),
            f"{path} is {used:.0f}% full, {free:.0f} GB free",
            f"{path} is {used:.0f}% vol, {free:.0f} GB vrij",
            {"used_percent": used, "free_gb": free},
        )

    def memory(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        total = (self.runner(["/usr/sbin/sysctl", "-n", "hw.memsize"]) or "").strip()
        used = used_memory(
            self.runner(["/usr/bin/vm_stat"]) or "", int(total) if total.isdigit() else 0
        )
        if used is None:
            return Result(
                "unknown", "The memory could not be read", "Het geheugen is niet te lezen"
            )
        return Result(
            _judge(used, float(raw.get("warn_percent", 90)), float(raw.get("fail_percent", 97))),
            f"{used:.0f}% of the memory is in use",
            f"{used:.0f}% van het geheugen is in gebruik",
            {"used_percent": used},
        )

    def reboot(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        """Waiting updates, with the version and the time since the start as facts."""
        result = updates(read_plist(self.updates_file), now)
        version = (self.runner(["/usr/bin/sw_vers", "-productVersion"]) or "").strip()
        if re.fullmatch(r"[0-9.]{1,20}", version):
            result.facts["macos"] = version
        booted = re.search(
            r"sec = (\d+)", self.runner(["/usr/sbin/sysctl", "-n", "kern.boottime"]) or ""
        )
        if booted:
            days = max(now.timestamp() - int(booted[1]), 0) / 86400
            result.metrics["uptime_days"] = round(days, 2)
        return result

    def security(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        """FileVault, the firewall, Gatekeeper and SIP; ``accept_off`` names what may be off."""
        only(raw, {"accept_off"})
        accepted = raw.get("accept_off", [])
        if not isinstance(accepted, list) or not all(a in SECURITY for a in accepted):
            raise ValueError(f"accept_off must be a list of {', '.join(SECURITY)}")
        states = {
            name: on_or_off(name, self.runner(command))
            for name, (command, _, _) in SECURITY.items()
        }
        facts: dict[str, Fact] = {
            name.lower(): "unknown" if on is None else "on" if on else "off"
            for name, on in states.items()
        }
        off = [n for n, on in states.items() if on is False and n not in accepted]
        unread = [n for n, on in states.items() if on is None]
        if off:
            names = ", ".join(off)
            return Result("degraded", f"Switched off: {names}", f"Staat uit: {names}", facts=facts)
        if unread:
            names = ", ".join(unread)
            return Result(
                "unknown", f"Could not be read: {names}", f"Niet te lezen: {names}", facts=facts
            )
        return Result(
            "healthy",
            "What should be on, is on",
            "Wat aan moet staan, staat aan",
            facts=facts,
        )

    def time_machine(
        self, raw: Mapping[str, Any], now: datetime, previous: Previous | None
    ) -> Result:
        """The age of the newest backup: ``warn_hours`` (48), ``fail_hours`` (168). macOS only
        tells it to a program with Full Disk Access; without it this is ``unknown``."""
        only(raw, {"warn_hours", "fail_hours"})
        warn, fail = rising(raw, ("warn_hours", 48.0), ("fail_hours", 168.0))
        at = last_backup(self.runner(["/usr/bin/tmutil", "latestbackup"]))
        if at is None or (at - now).total_seconds() > 3600:
            return Result(
                "unknown",
                "macOS does not say when the last backup was made",
                "macOS zegt niet wanneer de laatste back-up is gemaakt",
            )
        hours = round(max((now - at).total_seconds(), 0) / 3600, 1)
        return Result(
            _judge(hours, warn, fail),
            f"The last backup is {hours:.0f} hours old",
            f"De laatste back-up is {hours:.0f} uur oud",
            {"age_hours": hours},
        )
