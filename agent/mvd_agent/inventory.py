"""What runs on the machine: services, timers, containers and versions of the estate's own apps.

Read only, and names, states and versions only: never a command line, an environment or another
value of a configuration. Services and timers come from systemd as the agent's own user.
Containers come from the file of ``mvd-agent-facts``, because only root may ask Docker. A
version is the first line of a file named in the agent's configuration.

A part that could not be read is None, which is not the same as "nothing runs".
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent import macos
from mvd_agent.checks import facts_file
from mvd_agent.collect import _run

MAX_ITEMS = 300
UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,120}\.(service|timer)")
# What ``systemd-run`` calls a unit that got no name, in old and new versions of systemd.
ONE_OFF = re.compile(r"run-(?:r[0-9a-f]+|u\d+|p\d+-i\d+)\.(?:service|timer)")
APP = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+:~/-]{0,63}")

Runner = Callable[[list[str]], "str | None"]


def unit_name(unit: str) -> str | None:
    """The name to report; None for a unit that systemd made up for one moment.

    ``name@1000.service`` becomes ``name@.service``: the part after the @ is often a number
    that differs every time.
    """
    if not UNIT.fullmatch(unit) or ONE_OFF.fullmatch(unit):
        return None
    return re.sub(r"@[^.@]*\d[^@]*(\.[a-z]+)$", r"@\1", unit)


def units(kind: str, runner: Runner = _run) -> list[dict[str, str]] | None:
    """The units of a kind that start by themselves or are active now, with their state.

    A unit that is only there to be called by another one (``static``) is left out, or every
    machine would list a hundred parts of the operating system.
    """
    options = [f"--type={kind}", "--plain", "--no-legend", "--no-pager"]
    files = runner(["systemctl", "list-unit-files", *options])
    active = runner(["systemctl", "list-units", "--all", *options])
    if files is None or active is None:
        return None
    installed: dict[str, str] = {}
    for line in files.splitlines():
        words = line.split()
        if len(words) >= 2:
            installed[words[0]] = words[1]
    found: dict[str, str] = {}
    for line in active.splitlines():
        words = line.split()
        if len(words) < 4:
            continue
        unit, load, state = words[0], words[1], words[2]
        name = unit_name(unit)
        template = re.sub(r"@[^@]*(\.[a-z]+)$", r"@\1", unit)
        how = installed.get(unit) or installed.get(template) or ""
        if name is None or load != "loaded":
            continue
        if how.startswith("enabled") or (state in ("active", "failed") and how != "static"):
            found[name] = _worst(found.get(name), state)
    for unit, how in installed.items():
        name = unit_name(unit)
        if name is not None and how.startswith("enabled") and "@." not in unit:
            found.setdefault(name, "inactive")
    return [{"name": name, "state": found[name]} for name in sorted(found)][:MAX_ITEMS]


def _worst(one: str | None, two: str) -> str:
    return "failed" if "failed" in (one, two) else (two if one is None else one)


def containers(facts: Path, now: datetime) -> list[dict[str, str]] | None:
    try:
        found = facts_file.read(facts, now).get("containers")
    except facts_file.FactsError:
        return None
    if not isinstance(found, list):
        return None
    keys = ("name", "image", "state")
    # Two without a name of their own can share the name they are shown with.
    shown = {str(c.get("name", "")): c for c in found if isinstance(c, dict)}
    return [{key: str(c.get(key, "")) for key in keys} for c in shown.values()][:MAX_ITEMS]


def version_files(pairs: list[str]) -> dict[str, Path]:
    """The ``NAME=PATH`` pairs of the agent's configuration, checked."""
    found: dict[str, Path] = {}
    for pair in pairs:
        name, _, path = pair.partition("=")
        if not APP.fullmatch(name) or not path.startswith("/") or name in found:
            raise ValueError("a version file is NAME=/absolute/path, each name once")
        found[name] = Path(path)
    return found


def apps(files: Mapping[str, Path]) -> list[dict[str, str | None]]:
    """The versions; None for a file that is missing or does not look like a version."""
    found: list[dict[str, str | None]] = []
    for name, path in sorted(files.items()):
        try:
            with path.open("rb") as fh:
                line = fh.read(200).decode("utf-8", "replace").split("\n", 1)[0].strip()
        except OSError:
            line = ""
        found.append({"name": name, "version": line if VERSION.fullmatch(line) else None})
    return found[:MAX_ITEMS]


ERRORS_MAX_AGE = 3600  # mvd-agent-logs runs every five minutes


def errors(path: Path, now: datetime) -> list[dict[str, Any]] | None:
    """The errors per service that ``mvd-agent-logs`` counted; None when it did not run."""
    try:
        with path.open("rb") as fh:
            data = json.loads(fh.read(facts_file.MAX_BYTES))
        age = now.timestamp() - data["taken_at"]
        fresh = data["version"] == 1 and -facts_file.CLOCK_SLACK <= age <= ERRORS_MAX_AGE
        found = data["services"] if fresh else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    # MVD refuses a whole report for one odd part, so this file is checked first.
    return found if isinstance(found, list) and all(map(_is_count, found)) else None


SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,130}")
KIND = re.compile(r"[0-9a-f]{12}|other")


def _is_count(item: Any) -> bool:
    def number(value: Any) -> bool:
        return type(value) is int and value >= 0

    try:
        return (
            set(item) == {"service", "day", "week", "jump_at", "kinds"}
            and SERVICE.fullmatch(item["service"]) is not None
            and number(item["day"])
            and number(item["week"])
            and (item["jump_at"] is None or number(item["jump_at"]))
            and len(item["kinds"]) <= 50
            and all(
                set(kind) == {"id", "first", "last", "count"}
                and KIND.fullmatch(kind["id"]) is not None
                and all(number(kind[key]) for key in ("first", "last", "count"))
                for kind in item["kinds"]
            )
        )
    except (TypeError, KeyError):
        return False


def collect(
    facts: Path, versions: Mapping[str, Path], now: datetime, runner: Runner = _run
) -> dict[str, Any]:
    if macos.ACTIVE:
        return {
            "services": macos.services(runner=runner),
            "timers": None,
            "containers": None,
            "apps": apps(versions),
        }
    return {
        "services": units("service", runner),
        "timers": units("timer", runner),
        "containers": containers(facts, now),
        "apps": apps(versions),
    }
