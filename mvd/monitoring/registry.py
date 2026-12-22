"""The registry: which systems exist, how they hang together, and which checks watch them.

One TOML file whose path is configured (``--registry`` or ``MVD_MONITORING_REGISTRY``);
the real file stays outside the repository. Systems form a tree through ``parent``
(network > machine > service), so a machine can group its services. Checks name a monitor
type and its settings; there are no free-form commands, by design.

Mail settings do not belong here: they live in the environment or a separate file (see
``notify``).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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


def _tables(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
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
    for i, raw in enumerate(_tables(data, "system")):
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
    for i, raw in enumerate(_tables(data, "check")):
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


def load(path: Path, known_types: frozenset[str]) -> Registry:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except OSError as exc:
        raise RegistryError(f"{path.name}: cannot read the file ({type(exc).__name__})") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RegistryError(f"{path.name}: {exc}") from exc
    return parse(data, known_types)
