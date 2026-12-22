"""The actions of this machine: ``/etc/mvd-agent/actions.d/<name>.toml``, one file each.

    right = "actions"                       # or "sudo", for the heavy ones
    program = "/usr/bin/systemctl"
    arguments = ["restart", "{service}"]    # a parameter is always a whole argument
    account = "root"                        # an account here, or "role": the role's own
    seconds = 60                            # the time limit

    [parameter.service]
    values = ["web-app.service", "worker.service"]

    [parameter.lines]
    characters = "0-9"                      # ranges and single characters
    max_length = 4

There is no shell. A parameter must be in its list, or hold only the given characters up to the
given length, and never starts with ``-``. There are no regular expressions: the value comes from
an assistant, and one that almost matches could keep the runner busy for ever. A program that others
than root can change is not run.
"""

from __future__ import annotations

import hashlib
import re
import stat
import string
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mvd_agent.runner import Refused, trusted

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}", re.ASCII)
PARAMETER = re.compile(r"[a-z][a-z0-9_]{0,30}", re.ASCII)
PLACE = re.compile(r"\{([a-z][a-z0-9_]{0,30})\}", re.ASCII)
# An account name as Debian makes them; the runner looks it up before it uses it.
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}", re.ASCII)
ROLE_ACCOUNT = "role"
RIGHTS = ("actions", "sudo")
FIELDS = {"right", "program", "arguments", "account", "seconds"}
MAX_ARGUMENTS = 64
MAX_VALUE = 200
MAX_VALUES = 200
MAX_SECONDS = 3600


@dataclass(frozen=True)
class Parameter:
    values: tuple[str, ...] = ()
    characters: frozenset[str] = frozenset()
    max_length: int = 0

    def takes(self, value: str) -> bool:
        if not _plain(value) or value.startswith("-"):
            return False
        if self.values:
            return value in self.values
        return len(value) <= self.max_length and self.characters.issuperset(value)


@dataclass(frozen=True)
class Action:
    digest: str
    right: str
    program: str
    arguments: tuple[str, ...]
    account: str
    seconds: int
    parameters: dict[str, Parameter]

    def command(self, given: Mapping[str, str]) -> tuple[str, ...]:
        """The program and its arguments; every parameter has to be given, and no other."""
        if set(given) != set(self.parameters):
            raise Refused("parameters_invalid")
        if not all(self.parameters[name].takes(value) for name, value in given.items()):
            raise Refused("parameters_invalid")
        filled = []
        for argument in self.arguments:
            place = PLACE.fullmatch(argument)
            filled.append(given[place[1]] if place else argument)
        return (self.program, *filled)


def load(folder: Path, name: str, owner: int = trusted.ROOT) -> Action:
    """The action ``name``, with a program that only root can have changed."""
    if not NAME.fullmatch(name):
        raise Refused("action_unknown")
    path = folder / f"{name}.toml"
    if not path.is_file():
        raise Refused("action_unknown")
    data = trusted.read(path, "action_unusable", owner)
    try:
        action = _action(tomllib.loads(data.decode("utf-8")), hashlib.sha256(data).hexdigest())
    except (ValueError, RecursionError):
        raise Refused("action_unusable") from None
    info = trusted.check(Path(action.program), "program_unsafe", owner)
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & stat.S_IXUSR:
        raise Refused("program_unsafe")
    return action


def _action(raw: dict[str, Any], digest: str) -> Action:
    sections = raw.pop("parameter", {})
    if set(raw) != FIELDS or not isinstance(sections, dict):
        raise ValueError("fields")
    program, arguments, seconds = raw["program"], raw["arguments"], raw["seconds"]
    account = raw["account"]
    if raw["right"] not in RIGHTS:
        raise ValueError("right")
    if not isinstance(program, str) or not program.startswith("/") or not _plain(program):
        raise ValueError("program")
    if not isinstance(account, str) or not ACCOUNT.fullmatch(account):
        raise ValueError("account")
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise ValueError("seconds")
    if not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("seconds")
    if not isinstance(arguments, list) or len(arguments) > MAX_ARGUMENTS:
        raise ValueError("arguments")
    parameters = {name: _parameter(name, section) for name, section in sections.items()}
    used = set()
    for argument in arguments:
        if not isinstance(argument, str) or not _plain(argument):
            raise ValueError("arguments")
        place = PLACE.fullmatch(argument)
        if place:
            used.add(place[1])
        elif "{" in argument or "}" in argument:
            raise ValueError("a parameter is a whole argument")
    if used != set(parameters):
        raise ValueError("a parameter without a place, or a place without a parameter")
    return Action(digest, raw["right"], program, tuple(arguments), account, seconds, parameters)


def _parameter(name: str, raw: object) -> Parameter:
    if not PARAMETER.fullmatch(name) or not isinstance(raw, dict):
        raise ValueError("parameter")
    if set(raw) == {"values"}:
        values = raw["values"]
        if (
            isinstance(values, list)
            and 0 < len(values) <= MAX_VALUES
            and all(isinstance(v, str) for v in values)
        ):
            found = Parameter(values=tuple(values))
            if all(found.takes(v) for v in values):
                return found
    elif set(raw) == {"characters", "max_length"}:
        longest = raw["max_length"]
        if isinstance(longest, bool) or not isinstance(longest, int):
            raise ValueError("max_length")
        if 1 <= longest <= MAX_VALUE:
            return Parameter(characters=_characters(raw["characters"]), max_length=longest)
    raise ValueError("parameter")


def _characters(text: object) -> frozenset[str]:
    """``a-z0-9._``: ranges of letters or digits, and single characters; ``-`` itself goes last."""
    if not isinstance(text, str) or not text or not text.isascii() or not text.isprintable():
        raise ValueError("characters")
    found: set[str] = set()
    at = 0
    while at < len(text):
        if at + 2 < len(text) and text[at + 1] == "-":
            first, last = text[at], text[at + 2]
            same = any(
                first in kind and last in kind
                for kind in (string.ascii_lowercase, string.ascii_uppercase, string.digits)
            )
            if not same or first > last:
                raise ValueError("characters")
            found.update(chr(c) for c in range(ord(first), ord(last) + 1))
            at += 3
        else:
            if text[at] == "-" and at + 1 < len(text):
                raise ValueError("characters")
            found.add(text[at])
            at += 1
    return frozenset(found)


def _plain(value: str) -> bool:
    return 0 < len(value) <= MAX_VALUE and value.isprintable()
