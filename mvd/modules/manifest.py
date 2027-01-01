"""What a module says about itself (ADR 0027 decisions 3 and 4): read, checked, and never trusted
for a right. Everything here is text of somebody else: shown as plain text, and passed on to an
AI only after a person said yes to exactly this."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

from mvd.core.actions import Risk

PATH: Final = "/.well-known/mvd-module.json"
MAX_BYTES: Final = 256 * 1024
MAX_ACTIONS: Final = 250
MAX_TOOL: Final = 4000  # characters of one tool in the list (decision 39)
NAME: Final = re.compile(r"[a-z0-9]{2,16}")
ACTION: Final = re.compile(r"[a-z0-9_]{1,32}")
RESERVED: Final = frozenset({"mvd", "mcp", "all", "new"})
LABELS: Final = ("own", "trusted", "free")
KNOWN: Final = frozenset(
    {
        *("mvd", "name", "version", "label", "open", "health", "actions", "secrets"),
        *("search", "workspace", "wiki"),
    }
)
_DEPTH: Final = 12
_RANK: Final = {Risk.READ: 0, Risk.WRITE: 1, Risk.RISKY: 2}


class ManifestError(ValueError):
    """What is wrong with the manifest, in words for the person who registers the module."""


@dataclass(frozen=True)
class ModuleAction:
    name: str
    risk: Risk  # as the module says
    label: str  # where its data may go; not enforced yet
    text: str
    input: Mapping[str, Any]


@dataclass(frozen=True)
class Manifest:
    raw: str
    digest: str  # SHA-256 of exactly this text
    name: str
    version: str
    actions: tuple[ModuleAction, ...]
    unknown: tuple[str, ...]  # fields that do nothing in contract 1
    whole: Mapping[str, Any]

    def same_but_version(self, other: Manifest) -> bool:
        """Whether only the version number differs: that needs no new yes (decision 6)."""
        mine, theirs = ({**m.whole, "version": ""} for m in (self, other))
        return mine == theirs and _kinds(mine) == _kinds(theirs)


def _kinds(value: Any) -> str:
    """Tells ``1`` from ``true`` and ``1.0``, which are equal in Python."""
    return json.dumps(value, sort_keys=True)


def stricter(one: Risk, other: Risk) -> Risk:
    return one if _RANK[one] >= _RANK[other] else other


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ManifestError("the manifest names a field twice")
    return found


def _constant(_: str) -> Any:
    raise ManifestError("the manifest is not JSON")


def _texts(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > _DEPTH:
        raise ManifestError("the manifest is nested too deep")
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _texts(inner, depth + 1)
    elif isinstance(value, list):
        for inner in value:
            yield from _texts(inner, depth + 1)


# Blank on a page although they count as a letter, a mark or a symbol.
_BLANK: Final = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff]"
)
_UNSEEN: Final = frozenset(("Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp", "Zs", "Me"))


def _plain(text: str) -> bool:
    """Nothing a person does not see: an AI would read what nobody said yes to. An accent goes
    on a letter, and a few at most."""
    if _BLANK.search(text):
        return False
    marks = len(text)  # an accent at the start is on nothing
    for c in text:
        kind = unicodedata.category(c)
        if kind in _UNSEEN and c not in " \n":
            return False
        marks = 0 if kind[0] == "L" else marks + 1 if kind[0] == "M" else len(text)
        if kind[0] == "M" and marks > 4:
            return False
    return True


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ManifestError(f"{what} is a text of 1 to {limit} characters")
    return value.strip()


def _path(value: object, what: str) -> None:
    good = isinstance(value, str) and re.fullmatch(r"/[A-Za-z0-9/_.~-]{0,200}", value)
    if not good or "//" in str(value) or ".." in str(value):
        raise ManifestError(f"{what} is a path on the address of the module")


def _refs(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in ("$ref", "$dynamicRef", "$id", "$schema"):
                yield key, inner
            yield from _refs(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _refs(inner)


def _action(found: object, module: str) -> ModuleAction:
    if not isinstance(found, dict) or not isinstance(found.get("name"), str):
        raise ManifestError("an action has no name")
    name = found["name"]
    if not ACTION.fullmatch(name):
        raise ManifestError("the name of an action is up to 32 lower-case letters, digits and _")
    what = f"action {name}"
    if extra := set(found) - {"name", "risk", "label", "text", "input"}:
        raise ManifestError(f"{what} has unknown fields: {', '.join(sorted(extra))[:200]}")
    try:
        risk = Risk(str(found.get("risk")))
    except ValueError:
        raise ManifestError(f"{what}: the risk is read, write or risky") from None
    label = found.get("label")
    text = _text(found.get("text"), f"{what}: the text", 1000)
    given = found.get("input", {"type": "object", "properties": {}})
    fields = given.get("properties", {}) if isinstance(given, dict) else None
    if not isinstance(given, dict) or given.get("type") != "object" or not isinstance(fields, dict):
        raise ManifestError(f"{what}: the input is an object with properties")
    if any(f.startswith("mvd_") for f in fields):
        raise ManifestError(f"{what}: a field does not start with mvd_")
    if any(k != "$ref" or not str(v).startswith("#") for k, v in _refs(given)):
        raise ManifestError(f"{what}: the input points at nothing outside itself")
    action = ModuleAction(
        name,
        risk,
        str(label) if label in LABELS else "own",
        text,
        {**given, "properties": fields, "additionalProperties": False},
    )
    listed = {"name": f"{module}_{name}", "description": text, "inputSchema": dict(action.input)}
    if len(json.dumps(listed, ensure_ascii=False)) > MAX_TOOL:
        raise ManifestError(f"{what} takes more than {MAX_TOOL} characters in the list of tools")
    return action


def parse(body: bytes) -> Manifest:
    """The manifest in ``body``; :class:`ManifestError` names the first thing wrong."""
    if len(body) > MAX_BYTES:
        raise ManifestError("the manifest is larger than 256 kB")
    try:
        raw = body.decode("utf-8")
        whole = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
    except ManifestError:
        raise
    except (ValueError, RecursionError):
        raise ManifestError("the manifest is not JSON") from None
    if not isinstance(whole, dict):
        raise ManifestError("the manifest is not an object")
    if not all(_plain(text) for text in _texts(whole)):
        raise ManifestError("the manifest has characters that nobody can see")
    if type(whole.get("mvd")) is not int or whole["mvd"] != 1:
        raise ManifestError("this MVD knows contract 1 only")
    if "mcp" in whole:
        raise ManifestError("a module with its own MCP server is not supported yet")
    name = whole.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED:
        raise ManifestError("the name of a module is 2 to 16 lower-case letters and digits")
    version = _text(whole.get("version"), "the version", 40)
    for field in ("open", "health"):
        if field in whole:
            _path(whole[field], field)
    listed = whole.get("actions", [])
    if not isinstance(listed, list) or len(listed) > MAX_ACTIONS:
        raise ManifestError(f"the actions are a list of at most {MAX_ACTIONS}")
    actions = tuple(_action(one, name) for one in listed)
    if len({a.name for a in actions}) != len(actions):
        raise ManifestError("two actions have the same name")
    return Manifest(
        raw,
        hashlib.sha256(body).hexdigest(),
        name,
        version,
        actions,
        tuple(sorted(set(whole) - KNOWN)),
        whole,
    )
