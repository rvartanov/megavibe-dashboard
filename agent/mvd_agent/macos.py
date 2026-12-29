"""What the agent reads on a Mac, read only, without root and with fixed commands.

On a Mac there is no ``/proc``, systemd or ``ss``; this module gives the same answers from what
macOS has. What a Mac does not have (systemd units, containers, the journal) is left out, and
what cannot be read is ``unknown``, never "fine". Parsing is split from running a program, for
the tests.
"""

from __future__ import annotations

import os
import plistlib
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Fact, Previous, Result, only, rising
from mvd_agent.collect import MAX_ITEMS, _run

ACTIVE = sys.platform == "darwin"
DATA_VOLUME = "/System/Volumes/Data"
UPDATES = Path("/Library/Preferences/com.apple.SoftwareUpdate.plist")
TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
MAX_PLIST = 1024 * 1024
MAX_DAEMONS = 50  # each one is a program to run
VM_LINE = re.compile(r"^(.+?):\s+(\d+)\.?$", re.MULTILINE)
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@-]{0,120}")

Runner = Callable[[list[str]], "str | None"]


def tailscale(given: str | None) -> str | None:
    """The command of the Tailscale app, which is not on the path."""
    return given or (TAILSCALE if ACTIVE and Path(TAILSCALE).exists() else None)


def _plist(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            found = plistlib.loads(fh.read(MAX_PLIST))
    except (OSError, ValueError, plistlib.InvalidFileException, OverflowError):
        return None
    except Exception:  # noqa: BLE001 - expat has errors of its own for a broken file
        return None
    return found if isinstance(found, dict) else None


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


def updates(found: Mapping[str, Any] | None) -> Result:
    """Whether macOS found updates that are not installed yet; most of them need a restart."""
    count = None if found is None else found.get("LastRecommendedUpdatesAvailable")
    if found is None or type(count) is not int:
        return Result(
            "unknown", "Waiting updates could not be read", "Wachtende updates zijn niet te lezen"
        )
    if count <= 0:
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
        r"status: enabled\b",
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
    runner: Runner = _run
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
        result = updates(_plist(self.updates_file))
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
            "The protection of macOS is on",
            "De beveiliging van macOS staat aan",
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


def parse_lsof(text: str) -> dict[int, str]:
    """The program per port from ``lsof -F cn``: ``c`` starts a program, ``n`` is an address."""
    found: dict[int, str] = {}
    program = ""
    for line in text.splitlines():
        if line.startswith("c"):
            program = line[1:65]
        elif line.startswith("n") and program:
            port = line.rpartition(":")[2]
            if port.isdigit():
                found.setdefault(int(port), program)
    return found


def listeners(runner: Runner = _run) -> list[dict[str, Any]]:
    """Every listening port. Without root only the programs of the agent's own user are named."""
    ports = parse_netstat(runner(["/usr/sbin/netstat", "-an", "-p", "tcp"]) or "")
    names = parse_lsof(runner(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "cn"]) or "")
    return [
        {"bind": bind, "port": port, "process": names.get(port)}
        for bind, port in sorted(ports, key=lambda p: (p[1], p[0]))
    ][:MAX_ITEMS]


def labels(folder: Path) -> list[str]:
    """The launchd programs that a folder defines, without those of macOS."""
    found = set()
    try:
        files = sorted(folder.glob("*.plist"))[:MAX_ITEMS]
    except OSError:
        return []
    for path in files:
        label = (_plist(path) or {}).get("Label", path.stem)
        if isinstance(label, str) and LABEL.fullmatch(label) and not label.startswith("com.apple."):
            found.add(label)
    return sorted(found)


def parse_launchctl(text: str) -> dict[str, str]:
    """``launchctl list``: the process, the last exit code and the label. A program that is not
    running is only wrong when it ended with an error."""
    found = {}
    for line in text.splitlines():
        words = line.split("\t")
        if len(words) == 3 and words[2] != "Label":
            pid, code, label = words
            found[label] = (
                "active" if pid.isdigit() else "inactive" if code in ("0", "-") else "failed"
            )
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
        shown = runner(["/bin/launchctl", "print", f"system/{label}"]) or ""
        running = re.search(r"^\s*state = running$", shown, re.MULTILINE)
        found[label] = "active" if running else "inactive"
    return [{"name": name, "state": found[name]} for name in sorted(found)][:MAX_ITEMS]
