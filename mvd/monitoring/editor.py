"""Editing what is watched (plan step 17), one system or check at a time.

Every change is made on a copy of the whole registry, which then goes through the same
rules as a registry file (:func:`mvd.monitoring.registry.parse`) and the rules of the
monitor type; only then is the one row written. Nothing here checks permissions, and every
writing method is meant to run inside the transaction of its action.

What stays fixed: an id (the history hangs on it), and the type and system of a check. A
setting that a type marks ``server_only``, and one that this version does not know, is kept as
it is and only changes with ``mvd monitoring merge`` on the server.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from mvd.monitoring.catalog import Catalog
from mvd.monitoring.model import has_control
from mvd.monitoring.monitors import PUSH, PullType
from mvd.monitoring.monitors.common import Field
from mvd.monitoring.registry import Check, Registry, System, parse, raw_tables, to_tables
from mvd.monitoring.store import Ledger

DEFAULT_INTERVAL = 300
DEFAULT_SEVERITY = 2
# A reading counts as fresh for two days at most, so a slower check would look stale.
MAX_INTERVAL = 2 * 24 * 3600
MAX_PAUSE = timedelta(days=366)
MAX_LIST = 50
MAX_VALUE = 2000
MAX_ID = 63
CONFLICTS = frozenset({"import_first", "has_checks", "has_systems", "open_incident"})


class EditError(ValueError):
    """A change that is refused. ``code`` is for the page to translate, ``field`` the setting
    it is about; the message never repeats a value."""

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field

    @property
    def conflict(self) -> bool:
        """Whether the change fits, but not in the present state."""
        return self.code in CONFLICTS


@dataclass(frozen=True)
class Merge:
    """What a merge adds and changes, by id."""

    added: list[str]
    changed: list[str]


def _fits(field: Field, value: object) -> bool:
    if field.kind == "flag":
        return isinstance(value, bool)
    if field.kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if field.kind == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if field.kind == "list":
        return (
            isinstance(value, list)
            and len(value) <= MAX_LIST
            and all(isinstance(v, str) and _plain(v) for v in value)
        )
    return isinstance(value, str) and _plain(value)


def _plain(text: str) -> bool:
    return len(text) <= MAX_VALUE and not has_control(text)


def settings_of(
    kind: PullType | None, given: Mapping[str, Any], old: Mapping[str, Any]
) -> dict[str, Any]:
    """The settings a check gets: what was given for the fields of its type (nothing, an empty
    text or list clears one), and unchanged whatever only the server may set."""
    fields = {f.name: f for f in kind.fields} if kind is not None else {}
    result = {n: v for n, v in old.items() if n not in fields or fields[n].server_only}
    for name, value in given.items():
        if name in old and value == old[name] and type(value) is type(old[name]):
            result[name] = value
            continue
        field = fields.get(name)
        if field is None:
            raise EditError("unknown_setting", f"this kind of check has no setting {name!r}", name)
        if field.server_only:
            raise EditError("server_only", f"{name} can only be set on the server", name)
        if value is None or value in ("", []):
            continue
        if not _fits(field, value):
            raise EditError("wrong_kind", f"{name} is not a {field.kind} that fits", name)
        if field.kind in ("int", "number") and not (
            (field.minimum is None or value >= field.minimum)
            and (field.maximum is None or value <= field.maximum)
        ):
            raise EditError(
                "out_of_range",
                f"{name} must be from {field.minimum:g} to {field.maximum:g}",
                name,
            )
        result[name] = value
    for field in fields.values():
        if field.required and field.name not in result:
            if field.server_only:
                raise EditError("server_only", "add this kind of check on the server", field.name)
            raise EditError("required", f"{field.name} is required", field.name)
    return result


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def _free(wanted: str, taken: Collection[str]) -> str:
    base = wanted[: MAX_ID - 5].rstrip("-.") or "item"
    if base not in taken:
        return base
    number = 2
    while f"{base}-{number}" in taken:
        number += 1
    return f"{base}-{number}"


class Editor:
    def __init__(
        self, catalog: Catalog, ledger: Ledger, pull: Mapping[str, PullType], has_file: bool
    ) -> None:
        self.catalog = catalog
        self.ledger = ledger
        self.pull = pull
        self.has_file = has_file

    # -- reading ------------------------------------------------------------------

    def _current(self) -> Registry:
        found = self.catalog.read()
        if found is not None:
            return found
        if self.has_file:
            raise EditError("import_first", "move the registry file into the database first")
        return Registry({}, {})

    def _system(self, registry: Registry, system_id: str) -> System:
        found = registry.systems.get(system_id)
        if found is None:
            raise KeyError(system_id)
        return found

    def _check(self, registry: Registry, check_id: str) -> Check:
        found = registry.checks.get(check_id)
        if found is None:
            raise KeyError(check_id)
        return found

    def _validated(self, registry: Registry, check: Check | None = None) -> None:
        """The whole registry as a file would be judged; a type of another version that is
        in it already does not stand in the way."""
        known = set(self.pull) | PUSH | {c.type for c in registry.checks.values()}
        try:
            parse(to_tables(registry), frozenset(known))
            if check is not None and check.type in self.pull:
                self.pull[check.type].validate(check)
        except ValueError as exc:
            raise EditError("invalid", str(exc)) from None

    def _start(self, by: str, at: datetime) -> None:
        if not self.catalog.active():
            self.catalog.fill(Registry({}, {}), by, at)

    # -- systems ------------------------------------------------------------------

    def add_system(
        self, *, name: str, kind: str, parent: str | None, by: str, at: datetime
    ) -> System:
        registry = self._current()
        system = System(_free(_slug(name), registry.systems), kind, name.strip(), parent)
        self._validated(Registry({**registry.systems, system.id: system}, registry.checks))
        self._start(by, at)
        self.catalog.save_system(system)
        return system

    def change_system(self, system_id: str, changes: Mapping[str, Any]) -> System:
        """``changes`` holds ``name``, ``kind`` or ``parent``; what is not in it stays."""
        registry = self._current()
        system = replace(self._system(registry, system_id), **changes)
        self._validated(Registry({**registry.systems, system_id: system}, registry.checks))
        self.catalog.save_system(system)
        return system

    def remove_system(self, system_id: str) -> None:
        registry = self._current()
        self._system(registry, system_id)
        if any(c.system == system_id for c in registry.checks.values()):
            raise EditError("has_checks", "remove its checks first")
        if any(s.parent == system_id for s in registry.systems.values()):
            raise EditError("has_systems", "move or remove what runs on it first")
        self.catalog.remove_system(system_id)

    # -- checks -------------------------------------------------------------------

    def _kind(self, type_: str) -> PullType | None:
        """The type for a new check; None for a push type."""
        if type_ in PUSH:
            return None
        kind = self.pull.get(type_)
        if kind is None:
            raise EditError("unknown_type", "there is no such kind of check", "type")
        if not kind.fields:
            raise EditError("server_only", "add this kind of check on the server", "type")
        return kind

    def draft(self, type_: str, settings: Mapping[str, Any], check_id: str | None) -> Check:
        """A check to try, stored nowhere. ``check_id`` names the check it would change."""
        old = self._check(self._current(), check_id) if check_id else None
        if type_ in PUSH:
            raise EditError("not_measured", "a check that reports by itself cannot be tried")
        kind = self._kind(type_)
        if old is not None and old.type != type_:
            raise EditError("invalid", "the kind of a check cannot change", "type")
        found = settings_of(kind, settings, old.settings if old else {})
        check = Check("test", "test", type_, DEFAULT_INTERVAL, DEFAULT_SEVERITY, found)
        self._validated(Registry({"test": System("test", "service", "Test")}, {}), check)
        return check

    def add_check(
        self,
        *,
        system: str,
        type_: str,
        interval_seconds: int | None = None,
        severity: int | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> Check:
        registry = self._current()
        found = settings_of(self._kind(type_), settings or {}, {})
        check = Check(
            _free(f"{system}.{type_}", registry.checks),
            system,
            type_,
            DEFAULT_INTERVAL if interval_seconds is None else interval_seconds,
            DEFAULT_SEVERITY if severity is None else severity,
            found,
        )
        return self._save(registry, check, None)

    def change_check(
        self,
        check_id: str,
        *,
        interval_seconds: int | None = None,
        severity: int | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> Check:
        """What is None stays; ``settings`` replaces every setting that may be edited here."""
        registry = self._current()
        old = self._check(registry, check_id)
        check = replace(
            old,
            interval_seconds=old.interval_seconds if interval_seconds is None else interval_seconds,
            severity=old.severity if severity is None else severity,
            settings=old.settings
            if settings is None
            else settings_of(self.pull.get(old.type), settings, old.settings),
        )
        return self._save(registry, check, old)

    def _save(self, registry: Registry, check: Check, old: Check | None) -> Check:
        if check.interval_seconds > MAX_INTERVAL and (
            old is None or check.interval_seconds != old.interval_seconds
        ):
            raise EditError(
                "out_of_range", "a check runs at least every two days", "interval_seconds"
            )
        self._validated(Registry(registry.systems, {**registry.checks, check.id: check}), check)
        self.catalog.save_check(check)
        return check

    def pause(self, check_id: str, until: datetime | None, now: datetime) -> Check:
        """No measuring and no alarms until then; None ends a pause."""
        old = self._check(self._current(), check_id)
        if until is not None and not now < until <= now + MAX_PAUSE:
            raise EditError("out_of_range", "a pause ends later than now, within a year", "until")
        check = replace(old, paused_until=until)
        self.catalog.save_check(check)
        return check

    def remove_check(self, check_id: str) -> None:
        self._check(self._current(), check_id)
        if self.ledger.open_incident_of(check_id) is not None:
            raise EditError("open_incident", "it has an open problem; close that first")
        self.catalog.remove_check(check_id)

    # -- on the server --------------------------------------------------------------

    def merge(self, data: dict[str, Any], *, by: str, at: datetime, apply: bool) -> Merge:
        """Add the systems and checks of a parsed file, and replace those with the same id.
        Nothing is removed; a check keeps its type, system and pause. The file may hang new
        things on systems that are there already."""
        registry = self._current()
        tables = to_tables(registry)
        for key in ("system", "check"):
            extra = raw_tables(data, key)
            rows = {row["id"]: row for row in tables[key]}
            tables[key] = [*({**rows, **{str(r.get("id")): r for r in extra}}).values()]
        known = frozenset(set(self.pull) | PUSH | {c.type for c in registry.checks.values()})
        whole = parse({**data, **tables}, known)
        result = Merge([], [])
        for system in whole.systems.values():
            if system != registry.systems.get(system.id):
                new = system.id not in registry.systems
                (result.added if new else result.changed).append(system.id)
        checks: list[Check] = []
        for check in whole.checks.values():
            old = registry.checks.get(check.id)
            if old is not None:
                if (old.type, old.system) != (check.type, check.system):
                    raise EditError("invalid", f"{check.id}: its type and system cannot change")
                check = replace(check, paused_until=old.paused_until)
            if check == old:
                continue
            if check.type in self.pull:
                try:
                    self.pull[check.type].validate(check)
                except ValueError as exc:
                    raise EditError("invalid", str(exc)) from None
            (result.added if old is None else result.changed).append(check.id)
            checks.append(check)
        if apply:
            self._start(by, at)
            for system in whole.systems.values():
                self.catalog.save_system(system)
            for check in checks:
                self.catalog.save_check(check)
        return result
