"""The registry: which systems exist, how they hang together, and which checks watch them.

A TOML file whose path is configured (``--registry`` or ``MVD_MONITORING_REGISTRY``) until it
is imported into the database (see ``catalog``); :func:`dump` writes the same format back.
The real file stays outside the repository. Systems form a tree through ``parent``
(network > machine > service), so a machine can group its services. Checks name a monitor
type and its settings; there are no free-form commands, by design.

Mail settings do not belong here: they live in the environment or a separate file (see
``notify``).
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mvd.monitoring.model import has_control

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
SYSTEM_KINDS = frozenset({"network", "machine", "service", "domain", "external"})
MIN_INTERVAL = 30
MAX_NAME = 120
TOP_LEVEL = frozenset({"system", "check"})
CHECK_KEYS = frozenset({"id", "system", "type", "interval_seconds", "severity", "via"})
# A machine as MVD names it on the Machines page (`mvd.system.machines`).
MACHINE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")


class RegistryError(ValueError):
    """The registry file is not valid. The message says where."""


@dataclass(frozen=True)
class System:
    id: str
    kind: str
    name: str
    parent: str | None = None


# A setting of every check that a machine measures: MVD keeps it, the agent never gets it.
AWAY = "away_days"
MAX_AWAY_DAYS = 365


@dataclass(frozen=True)
class Check:
    id: str
    system: str
    type: str
    interval_seconds: int
    severity: int
    settings: dict[str, Any] = field(default_factory=dict)
    # The machine whose agent measures this check; None: MVD measures it, or it is pushed.
    via: str | None = None
    # Not measured and no alarms until then. Set in the database only, never in a file.
    paused_until: datetime | None = None

    @property
    def away(self) -> timedelta:
        """How long its machine may be away (a laptop that sleeps) without an alarm."""
        return timedelta(days=0 if self.via is None else self.settings.get(AWAY, 0))

    def paused(self, now: datetime) -> bool:
        return self.paused_until is not None and now < self.paused_until


@dataclass(frozen=True)
class Registry:
    systems: dict[str, System]
    checks: dict[str, Check]

    def ancestors(self, system_id: str) -> list[str]:
        """The chain of parents, nearest first."""
        chain: list[str] = []
        current = self.systems[system_id].parent
        while current is not None:
            chain.append(current)
            current = self.systems[current].parent
        return chain


def _id(value: object, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise RegistryError(f"{where}: id must be lowercase letters, digits, '.', '_' or '-'")
    return value


def raw_tables(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The ``[[system]]`` or ``[[check]]`` entries of a file, not checked yet."""
    items = data.get(key, [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise RegistryError(f"[[{key}]] must be a list of tables")
    return items


def parse(data: dict[str, Any], known_types: frozenset[str]) -> Registry:
    unknown = sorted(set(data) - TOP_LEVEL)
    if unknown:
        hint = " (mail settings moved to the environment or MVD_MONITORING_MAIL_FILE)"
        raise RegistryError(
            f"unknown top-level entry {unknown[0]!r}; only [[system]] and [[check]] are allowed"
            + (hint if "notify" in unknown else "")
        )
    systems: dict[str, System] = {}
    for i, raw in enumerate(raw_tables(data, "system")):
        where = f"system[{i}]"
        sid = _id(raw.get("id"), where)
        if sid in systems:
            raise RegistryError(f"{where}: duplicate id {sid!r}")
        kind = raw.get("kind")
        if kind not in SYSTEM_KINDS:
            raise RegistryError(f"{where}: kind must be one of {sorted(SYSTEM_KINDS)}")
        parent = raw.get("parent")
        name = str(raw.get("name", sid))
        if not name.strip() or len(name) > MAX_NAME:
            raise RegistryError(f"{where}: name must be 1 to {MAX_NAME} characters")
        if has_control(name):
            raise RegistryError(f"{where}: name must not hold control characters or line breaks")
        systems[sid] = System(
            id=sid,
            kind=kind,
            name=name,
            parent=None if parent is None else _id(parent, where + ".parent"),
        )
    for sid, system in systems.items():
        seen = {sid}
        current = system.parent
        while current is not None:
            if current not in systems:
                raise RegistryError(f"system {sid!r}: unknown parent {current!r}")
            if current in seen:
                raise RegistryError(f"system {sid!r}: parent chain loops")
            seen.add(current)
            current = systems[current].parent

    checks: dict[str, Check] = {}
    for i, raw in enumerate(raw_tables(data, "check")):
        where = f"check[{i}]"
        cid = _id(raw.get("id"), where)
        if cid in checks:
            raise RegistryError(f"{where}: duplicate id {cid!r}")
        system_id = raw.get("system")
        if system_id not in systems:
            raise RegistryError(f"{where}: unknown system {system_id!r}")
        ctype = raw.get("type")
        if ctype not in known_types:
            raise RegistryError(f"{where}: unknown monitor type {ctype!r}")
        interval = raw.get("interval_seconds", 300)
        if isinstance(interval, bool) or not isinstance(interval, int) or interval < MIN_INTERVAL:
            raise RegistryError(f"{where}: interval_seconds must be an integer >= {MIN_INTERVAL}")
        severity = raw.get("severity", 2)
        if isinstance(severity, bool) or severity not in (1, 2, 3):
            raise RegistryError(f"{where}: severity must be 1, 2 or 3")
        via = raw.get("via")
        if via is not None and (not isinstance(via, str) or not MACHINE_RE.fullmatch(via)):
            raise RegistryError(f"{where}: via must be the name of a machine")
        checks[cid] = Check(
            id=cid,
            system=system_id,
            type=ctype,
            interval_seconds=interval,
            severity=severity,
            settings={k: v for k, v in raw.items() if k not in CHECK_KEYS},
            via=via,
        )
    return Registry(systems=systems, checks=checks)


def read_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except OSError as exc:
        raise RegistryError(f"{path.name}: cannot read the file ({type(exc).__name__})") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RegistryError(f"{path.name}: {exc}") from exc


def load(path: Path, known_types: frozenset[str]) -> Registry:
    return parse(read_file(path), known_types)


# -- writing the file format -----------------------------------------------------------------

# Settings that hold a web address, which may carry a sign-in or a key.
ADDRESSES = frozenset({"url", "rdap_base"})
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")


def _text(value: str) -> str:
    # A JSON string is a TOML basic string, except that TOML also escapes DEL.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key(name: str) -> str:
    return name if _BARE_KEY.match(name) else _text(name)


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_key(str(k))} = {_value(v)}" for k, v in value.items()) + "}"
    raise RegistryError(f"a setting of type {type(value).__name__} cannot be written")


def without_keys(url: object) -> str:
    """A web address without its sign-in, path and query: each may hold a key."""
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
    except ValueError:
        return "removed"
    if not parts.netloc:
        return "removed"
    host = parts.netloc.rpartition("@")[2]
    rest = "/removed" if parts.path not in ("", "/") or parts.query else parts.path
    return urlunsplit((parts.scheme, host, rest, "", ""))


def to_tables(registry: Registry) -> dict[str, Any]:
    """The registry as :func:`parse` takes it (a pause is not part of a file)."""
    systems = [
        {k: v for k, v in asdict(s).items() if v is not None} for s in registry.systems.values()
    ]
    checks = [
        {
            **c.settings,
            "id": c.id,
            "system": c.system,
            "type": c.type,
            "interval_seconds": c.interval_seconds,
            "severity": c.severity,
            **({} if c.via is None else {"via": c.via}),
        }
        for c in registry.checks.values()
    ]
    return {"system": systems, "check": checks}


def dump(registry: Registry, *, hide_keys: bool = False) -> str:
    """The registry in the file format; :func:`parse` gives the same registry back.
    ``hide_keys`` leaves the sign-in, path and query out of web addresses, for a
    copy kept elsewhere."""
    lines = ["# Monitoring registry, written by MVD."]
    for system in registry.systems.values():
        lines += ["", "[[system]]", f"id = {_text(system.id)}", f"kind = {_text(system.kind)}"]
        lines.append(f"name = {_text(system.name)}")
        if system.parent is not None:
            lines.append(f"parent = {_text(system.parent)}")
    for check in registry.checks.values():
        lines += ["", "[[check]]", f"id = {_text(check.id)}", f"system = {_text(check.system)}"]
        lines.append(f"type = {_text(check.type)}")
        lines.append(f"interval_seconds = {check.interval_seconds}")
        lines.append(f"severity = {check.severity}")
        if check.via is not None:
            lines.append(f"via = {_text(check.via)}")
        for name, value in check.settings.items():
            shown = without_keys(value) if hide_keys and name in ADDRESSES else value
            lines.append(f"{_key(name)} = {_value(shown)}")
    return "\n".join(lines) + "\n"


def digest(registry: Registry) -> str:
    """Tells one list of systems and checks from another; comments and layout do not count."""
    # A date is allowed in a file and only refused by the import, so do not fail on one here.
    data = [[asdict(s) for s in registry.systems.values()]]
    data.append([asdict(c) for c in registry.checks.values()])
    text = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
