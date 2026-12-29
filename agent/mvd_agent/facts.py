"""``mvd-agent-facts``: the few things only root can read, for an agent that is not root.

The agent runs as an unprivileged user and has no way to ask root for anything. Instead a
timer on the machine starts this program as root. It takes no input from the agent or from
MVD, uses no network, runs a fixed list of programs that only read, and writes one small file
that the agent may read. What goes in is picked field by field: no serial numbers, no models
and no raw output.

    {"version": 1, "taken_at": 1767268800, "disks": {"sda": {"state": "ok", ...}},
     "security": {"updates": {...}, "firewall": {...}, "ssh": {...}, "fail2ban": {...}}}

``disks`` is null when ``smartctl`` is not installed. ``mirrors`` and ``backups`` are of
:mod:`mvd_agent.facts_storage`.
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
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from mvd_agent import facts_security, facts_storage
from mvd_agent.facts_security import whole as _whole
from mvd_agent.messages import text

VERSION = 1
# Kept over a restart: since when an update waits and the bans of a week are in it too.
DEFAULT_OUT = Path("/var/lib/mvd-agent-facts/facts.json")
MAX_DISKS = 16
TIMEOUT = 30
# A disk that sleeps is left alone for at most this long; then it is asked anyway.
ASLEEP_MAX = 7 * 86400
# Fixed, so nothing in the environment chooses which program root starts.
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
DISK = re.compile(r"[a-z][a-z0-9]{1,31}")
# Bits of the exit code of smartctl.
NOT_ALL_READ, FAILING, BELOW_LIMIT = 4, 8, 16

FAILED = (255, "")

Run = Callable[[list[str]], "tuple[int, str] | None"]


def run(argv: list[str]) -> tuple[int, str] | None:
    """The exit code and output of one of the fixed programs, or None when it is not there."""
    program = shutil.which(argv[0], path=PATH)
    if program is None:
        return None
    try:
        child = subprocess.Popen(  # noqa: S603 - fixed argument lists, no shell
            [program, *argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            env={"PATH": PATH, "LC_ALL": "C"},
            cwd="/",
        )
    except OSError:
        return FAILED
    try:
        output, _ = child.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        # A dying disk can hold the program so that even kill waits: do not wait with it, the
        # other disks still have to be read.
        child.kill()
        return FAILED
    return child.returncode, output


# -- disks --------------------------------------------------------------------------------


def disk_names(sys_block: Path = Path("/sys/block")) -> list[str]:
    """The real, fixed disks: a loop, RAM or RAID device has no ``device`` in ``/sys``."""
    found = []
    for entry in sorted(sys_block.glob("*")):
        if not DISK.fullmatch(entry.name) or not (entry / "device").exists():
            continue
        # ``hidden``: a path to an NVMe disk without a device of its own.
        if not entry.name.startswith("sr") and not any(
            _flag(entry / name) for name in ("removable", "hidden")
        ):
            found.append(entry.name)
    return found[:MAX_DISKS]


def _flag(path: Path) -> bool:
    try:
        return path.read_text(encoding="ascii").strip() == "1"
    except (OSError, ValueError):
        return False


def _part(data: Any, *keys: str) -> Any:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _says(data: dict[str, Any], words: str) -> bool:
    messages = _part(data, "smartctl", "messages")
    return isinstance(messages, list) and any(
        words in str(_part(message, "string")) for message in messages
    )


def disk(code: int, output: str) -> dict[str, Any]:
    """What counts from ``smartctl --json`` and its exit code (a set of bits).

    ``asleep`` and ``unsupported`` only when smartctl says so; anything else without a verdict
    is ``error`` (or ``disabled``), so a disk nobody could judge never looks healthy.
    """
    try:
        data = json.loads(output)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"state": "error"}
    passed = _part(data, "smart_status", "passed")
    if not isinstance(passed, bool):
        if _says(data, "Device is in "):  # ``... STANDBY mode, exit(0)``
            return {"state": "asleep"}
        if _part(data, "smart_support", "available") is False or _says(
            data, "Unable to detect device type"
        ):
            return {"state": "unsupported"}
        disabled = _part(data, "smart_support", "enabled") is False
        return {"state": "disabled" if disabled else "error"}
    found: dict[str, Any] = {"state": "ok", "passed": passed}
    if code & (FAILING | BELOW_LIMIT):
        found["passed"] = False
    if code & NOT_ALL_READ:
        found["partial"] = True
    log = _part(data, "nvme_smart_health_information_log")
    for name, value in (
        ("bad_sectors", _bad_sectors(_part(data, "ata_smart_attributes", "table"))),
        ("critical_warning", _whole(_part(log, "critical_warning"))),
        ("wear_percent", _whole(_part(log, "percentage_used"))),
        ("bad_sectors", _whole(_part(log, "media_errors"))),
    ):
        if value is not None:
            found[name] = value
    return found


def _bad_sectors(table: Any) -> int | None:
    """Replaced sectors plus those waiting or unreadable.

    The same number means something else on some disks, so the name must fit too. Pending and
    uncorrectable are often the same sectors: the larger counts, not both.
    """
    replaced: list[int] = []
    unreadable: list[int] = []
    for row in table if isinstance(table, list) else ():
        value = _whole(_part(row, "raw", "value"))
        number, name = _part(row, "id"), str(_part(row, "name"))
        if value is None:
            continue
        if number == 5 and name.startswith("Realloc"):
            replaced.append(value & 0xFFFF)  # the higher bytes hold something else
        elif (number == 197 and "Pending" in name) or (number == 198 and "Uncorrect" in name):
            unreadable.append(value)
    if not replaced and not unreadable:
        return None
    return max(replaced, default=0) + max(unreadable, default=0)


def disks(
    names: Sequence[str], now: float, before: dict[str, Any], runner: Run = run
) -> dict[str, Any] | None:
    """Every disk with its last answer and when that was (``asked_at``)."""
    found: dict[str, Any] = {}
    for name in names:
        last = before.get(name)
        checked = _whole(_part(last, "asked_at"))
        may_sleep = checked is not None and 0 <= now - checked < ASLEEP_MAX
        argv = ["smartctl", "--json=c", "--info", "--health", "--attributes", f"/dev/{name}"]
        if may_sleep:
            argv.insert(2, "--nocheck=standby,0")  # do not wake a sleeping disk
        answer = runner(argv)
        if answer is None:
            return None
        facts = disk(*answer)
        if facts["state"] == "asleep" and isinstance(last, dict):
            facts = last
        else:
            facts["asked_at"] = int(now)
        found[name] = facts
    return found


# -- containers ---------------------------------------------------------------------------

# Name, image, state and whether it calls itself unhealthy; nothing about how it is set up.
CONTAINER = "{{.Names}}\t{{.Image}}\t{{.State}}\t{{.Status}}"
MAX_CONTAINERS = 300
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")
# Docker makes up a name (``quirky_tesla``) for a container that got none, always with one of
# these words first. A name like ``app_db`` is a real one.
MADE_UP_WORDS = """
admiring adoring affectionate agitated amazing angry awesome beautiful blissful bold boring
brave busy charming clever compassionate competent condescending confident cool cranky crazy
dazzling determined distracted dreamy eager ecstatic elastic elated elegant eloquent epic
exciting fervent festive flamboyant focused friendly frosty funny gallant gifted goofy
gracious great happy hardcore heuristic hopeful hungry infallible inspiring intelligent
interesting jolly jovial keen kind laughing loving lucid magical modest musing mystifying
naughty nervous nice nifty nostalgic objective optimistic peaceful pedantic pensive practical
priceless quirky quizzical recursing relaxed reverent romantic sad serene sharp silly sleepy
stoic strange stupefied suspicious sweet tender thirsty trusting unruffled upbeat vibrant
vigilant vigorous wizardly wonderful xenodochial youthful zealous zen
"""
MADE_UP = re.compile(rf"({'|'.join(MADE_UP_WORDS.split())})_[a-z]+\d?")


def containers(runner: Run = run) -> list[dict[str, Any]] | None:
    """The containers of Docker and Podman; None when neither gave an answer."""
    found: dict[str, dict[str, Any]] = {}
    answered = False
    for program in ("docker", "podman"):
        answer = runner([program, "ps", "--all", "--format", CONTAINER])
        if answer is None or answer[0] != 0:
            continue
        answered = True
        for line in answer[1].splitlines():
            parts = line.split("\t")
            if len(parts) != 4 or not all(WORD.fullmatch(p) for p in parts[:3]):
                continue
            name, image, state, status = parts  # ``Up 3 hours (unhealthy)``
            image = image.split("@", 1)[0]
            own = name
            if MADE_UP.fullmatch(name):
                # The next one gets another name, so the image counts, marked as nameless.
                name = re.sub(r":[^:/]*$", "", image) + " (no name)"
            found[name] = {"name": name, "image": image, "state": state.lower()}
            if own != name:  # it may be a real name after all, for the check that names it
                found[name]["own"] = own
            if "(unhealthy)" in status:
                found[name]["unhealthy"] = True
    return [found[name] for name in sorted(found)][:MAX_CONTAINERS] if answered else None


# -- the file -----------------------------------------------------------------------------


def _apart(read: Callable[[], Any]) -> Any:
    """One part, or None: a surprise in it never costs the other facts."""
    try:
        return read()
    except Exception:  # noqa: BLE001 - the checks that need it then say "not known"
        return None


def collect(
    now: float,
    before: dict[str, Any],
    names: Sequence[str] | None = None,
    runner: Run = run,
    root: Path = Path("/"),
    backups: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The facts now. ``before`` is the previous file, for the disks that sleep."""
    known = before.get("disks")
    return {
        "version": VERSION,
        "taken_at": int(now),
        "disks": disks(
            disk_names() if names is None else names,
            now,
            known if isinstance(known, dict) else {},
            runner,
        ),
        "containers": containers(runner),
        "mirrors": _apart(lambda: facts_storage.mirrors(root)),
        "backups": _apart(lambda: facts_storage.newest(backups or {})),
        "security": facts_security.collect(now, before.get("security"), runner, root),
    }


def earlier(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("version") == VERSION else {}


def untrusted(paths: Sequence[Path]) -> Path | None:
    """The first of these files, or folders above them, that someone other than root can
    change; None when there is none."""
    for start in paths:
        for path in (start.absolute(), start.resolve()):
            for part in (path, *path.parents):
                info = part.stat()
                if info.st_uid != 0 or info.st_mode & 0o022:
                    return part
    return None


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
    parser.add_argument(
        "--backup-file",
        action="append",
        default=[],
        metavar="NAME=PATTERN",
        help=text("facts.backup_file.help"),
    )
    args = parser.parse_args(argv)
    try:
        backups = facts_storage.patterns(args.backup_file)
    except ValueError:
        print(f"mvd-agent-facts: {text('error.backup_file')}", file=sys.stderr)
        return 1
    try:
        if os.geteuid() == 0:
            wrong = untrusted([Path(__file__), Path(sys.executable)])
            if wrong is not None:
                print(text("facts.untrusted", path=wrong), file=sys.stderr)
                return 1
        write(args.out, collect(time.time(), earlier(args.out), backups=backups))
    except OSError as exc:
        print(text("facts.error", path=args.out, kind=type(exc).__name__), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
