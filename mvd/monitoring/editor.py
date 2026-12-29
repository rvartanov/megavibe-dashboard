"""Editing what is watched (plan step 17), one system or check at a time.

Every change is made on a copy of the whole registry, which then goes through the same
rules as a registry file (:func:`mvd.monitoring.registry.parse`) and the rules of the
monitor type; only then is the one row written. Nothing here checks permissions, and every
writing method is meant to run inside the transaction of its action.

What stays fixed: an id (the history hangs on it), and the type, system and machine (``via``)
of a check. A
setting that a type marks ``server_only``, and one that this version does not know, is kept as
it is and only changes with ``mvd monitoring merge`` on the server.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from mvd.monitoring.catalog import Catalog, settings_text
from mvd.monitoring.model import has_control
from mvd.monitoring.monitors import (
    AGENT_EDITABLE,
    PUSH,
    AgentType,
    PullType,
    PushType,
    validate_check,
)
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.common import Field
from mvd.monitoring.registry import (
    ADDRESSES,
    Check,
    Registry,
    System,
    digest,
    parse,
    raw_tables,
    to_tables,
    without_keys,
)
from mvd.monitoring.runner import changed_note
from mvd.monitoring.store import Ledger

DEFAULT_INTERVAL = 300
DEFAULT_SEVERITY = 2
# A reading counts as fresh for two days at most, so a slower check would look stale.
MAX_INTERVAL = 2 * 24 * 3600
MAX_PAUSE = timedelta(days=366)
MAX_LIST = 50
MAX_VALUE = 2000
MAX_HOURS = 9000
MAX_ID = 63
CONFLICTS = frozenset(
    {"import_first", "file_elsewhere", "has_checks", "has_systems", "open_incident"}
)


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
    """What a merge adds and changes, by id. ``twins`` pairs an added check with one that
    already measures the same thing under another id: allowed, but often not meant."""

    added: list[str]
    changed: list[str]
    twins: list[tuple[str, str]]


def _measures(check: Check) -> tuple[object, ...] | None:
    """What a check looks at, to notice a second one; None when that says nothing."""
    settings = check.settings
    if check.type in PUSH:
        return None
    if check.type in AGENT:
        if check.type == "snmp":  # looks at another device
            return (check.type, str(settings.get("host")), str(settings.get("port", 161)))
        # Of the others the settings say what they are about (which services, which backup).
        what = settings.get("path", "/") if check.type == "disk" else settings_text(check)
        return (check.type, check.via, str(what))
    url = settings.get("url")
    if isinstance(url, str):
        try:
            parts = urlsplit(url)
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return None
        return (check.type, parts.scheme, parts.hostname, port, parts.path.rstrip("/"), parts.query)
    place = settings.get("host", settings.get("name"))
    port = settings.get("port", 443)
    if not isinstance(place, str) or not isinstance(port, int):
        return None
    return (check.type, place.lower().rstrip("."), port)


def _fits(field: Field, value: object) -> bool:
    if field.kind == "flag":
        return isinstance(value, bool)
    if field.kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if field.kind == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if field.kind == "hours":
        return (
            isinstance(value, dict)
            and len(value) <= MAX_LIST
            and all(isinstance(name, str) and _plain(name) for name in value)
            and all(
                isinstance(h, int | float) and not isinstance(h, bool) and 0 < h <= MAX_HOURS
                for h in value.values()
            )
        )
    if field.kind == "list":
        return (
            isinstance(value, list)
            and len(value) <= MAX_LIST
            and all(isinstance(v, str) and _plain(v) for v in value)
        )
    if field.choices:
        return value in field.choices
    return isinstance(value, str) and _plain(value)


def _reachable(name: str, value: object) -> bool:
    """Whether an address could exist at all; other settings always pass."""
    if not isinstance(value, str) or name not in ("url", "host"):
        return True
    host: str | None = value
    if name == "url":
        try:
            parts = urlsplit(value)
            host, _ = parts.hostname, parts.port
        except ValueError:
            return False
        if any(c.isspace() for c in value):
            return False
    try:
        ipaddress.ip_address((host or "").strip("[]").split("%", 1)[0])
        return True
    except ValueError:
        pass
    try:
        # As it goes to the name server, so a name in any language counts.
        asked = (host or "").encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return bool(re.fullmatch(r"(?!-)[\w-]{1,63}(\.(?!-)[\w-]{1,63})*\.?", asked, re.ASCII))


def _plain(text: str) -> bool:
    lone = any(unicodedata.category(c) == "Cs" for c in text)
    return len(text) <= MAX_VALUE and not lone and not has_control(text)


def _name(text: str) -> str:
    if not text.strip() or not _plain(text):
        raise EditError("invalid", "the name does not fit", "thing")
    return text.strip()


def settings_of(
    kind: PullType | PushType | AgentType | None, given: Mapping[str, Any], old: Mapping[str, Any]
) -> dict[str, Any]:
    """The settings a check gets: what was given for the fields of its type (nothing, an empty
    text or list clears one), and unchanged whatever only the server may set."""
    fields = {f.name: f for f in kind.fields} if kind is not None else {}
    result = {n: v for n, v in old.items() if n not in fields or fields[n].server_only}
    for name, value in given.items():
        if name in old and value == old[name] and type(value) is type(old[name]):
            result[name] = value
            continue
        if name in ADDRESSES and name in old and value == without_keys(old[name]):
            # Who may not see the keys in an address sends back what was shown.
            result[name] = old[name]
            continue
        field = fields.get(name)
        if field is None:
            raise EditError("unknown_setting", f"this kind of check has no setting {name!r}", name)
        if field.server_only:
            raise EditError("server_only", f"{name} can only be set on the server", name)
        if value is None or value in ("", [], {}):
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
        if not _reachable(name, value):
            raise EditError("wrong_kind", f"{name} is not an address", name)
        if name not in old and value == field.default:
            continue  # the form shows the default; saving it as it was changes nothing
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


def _free(wanted: str, taken: Callable[[str], bool]) -> str:
    base = wanted[: MAX_ID - 5].rstrip("-.") or "item"
    if not taken(base):
        return base
    number = 2
    while taken(f"{base}-{number}"):
        number += 1
    return f"{base}-{number}"


class Editor:
    def __init__(
        self,
        catalog: Catalog,
        ledger: Ledger,
        pull: Mapping[str, PullType],
        has_file: bool,
        machines: Callable[[], Collection[str]] = lambda: (),
    ) -> None:
        """``machines`` names the machines with an agent, which can measure a check."""
        self.catalog = catalog
        self.ledger = ledger
        self.pull = pull
        self.has_file = has_file
        self.machines = machines

    # -- reading ------------------------------------------------------------------

    def _current(self) -> Registry:
        found = self.catalog.read()
        if found is not None:
            return found
        empty = Registry({}, {})
        # The scheduled run may read a file that this process does not know of. Starting an
        # empty registry would then end every one of its checks without anyone noticing.
        used = self.ledger.last_registry()
        ran = used != digest(empty) if used is not None else self.ledger.last_generated()
        if self.has_file:
            raise EditError("import_first", "move the registry file into the database first")
        if ran:
            raise EditError(
                "file_elsewhere",
                "the scheduled run has used a registry file that this process does not know;"
                " see Changing what is watched in docs/domains/monitoring.md",
            )
        return empty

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

    def _known(self, registry: Registry) -> frozenset[str]:
        used = {c.type for c in registry.checks.values()}
        return frozenset({*self.pull, *PUSH, *AGENT, *used})

    def _validated(self, registry: Registry, check: Check | None = None) -> None:
        """The whole registry as a file would be judged; a type of another version that is
        in it already does not stand in the way."""
        try:
            parse(to_tables(registry), self._known(registry))
            if check is not None:
                validate_check(check, self.pull)
        except ValueError as exc:
            raise EditError("invalid", str(exc)) from None

    def registry(self) -> Registry:
        return self._current()

    def _start(self, by: str, at: datetime) -> None:
        if not self.catalog.active():
            self.catalog.fill(Registry({}, {}), by, at)

    # -- systems ------------------------------------------------------------------

    def add_system(
        self, *, name: str, kind: str, parent: str | None, by: str, at: datetime
    ) -> System:
        registry = self._current()
        name = _name(name)
        system = System(_free(_slug(name), registry.systems.__contains__), kind, name, parent)
        self._validated(Registry({**registry.systems, system.id: system}, registry.checks))
        self._start(by, at)
        self.catalog.save_system(system)
        return system

    def change_system(self, system_id: str, changes: Mapping[str, Any]) -> System:
        """``changes`` holds ``name``, ``kind`` or ``parent``; what is not in it stays."""
        registry = self._current()
        if "name" in changes:
            changes = {**changes, "name": _name(changes["name"])}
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

    def _kind(self, type_: str) -> PullType | PushType | AgentType:
        """The type for a new check."""
        if type_ in PUSH:
            return PUSH[type_]
        if type_ in AGENT_EDITABLE:
            return AGENT_EDITABLE[type_]
        kind = self.pull.get(type_)
        if type_ in AGENT:
            raise EditError("server_only", "add this kind of check on the server", "type")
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
        if type_ in AGENT_EDITABLE:
            raise EditError("not_measured", "the machine measures this, at its next report")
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
        via: str | None = None,
        interval_seconds: int | None = None,
        severity: int | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> Check:
        registry = self._current()
        kind = self._kind(type_)
        if isinstance(kind, AgentType):
            if not via:
                raise EditError("required", "name the machine that measures this", "via")
            if via not in self.machines():
                raise EditError("unknown_machine", "no agent of that machine reports here", "via")
        elif via is not None:
            raise EditError("unknown_setting", "this kind of check has no machine", "via")
        found = settings_of(kind, settings or {}, {})
        check = Check(
            # Not the id of a removed check: its measurements are not about this one.
            _free(f"{system}.{type_}", lambda i: i in registry.checks or self.ledger.knows(i)),
            system,
            type_,
            DEFAULT_INTERVAL if interval_seconds is None else interval_seconds,
            DEFAULT_SEVERITY if severity is None else severity,
            found,
            via,
        )
        return self._save(registry, check, None)

    def add_device_check(
        self, system: str, via: str, device: str, interval: int, had: Collection[str]
    ) -> Check:
        """The check of a device at home; only the list of those devices makes one. ``had``: the
        ids of earlier ones, which never go to another device."""
        registry = self._current()
        if via not in self.machines():
            raise EditError("unknown_machine", "no agent of that machine reports here", "via")
        check = Check(
            _free(
                f"{system}.device",
                lambda i: i in registry.checks or i in had or self.ledger.knows(i),
            ),
            system,
            "device",
            interval,
            DEFAULT_SEVERITY,
            {"device": device},
            via,
        )
        return self._save(registry, check, None)

    def change_check(
        self,
        check_id: str,
        *,
        interval_seconds: int | None = None,
        severity: int | None = None,
        settings: Mapping[str, Any] | None = None,
        at: datetime,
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
            else settings_of(
                self.pull.get(old.type) or PUSH.get(old.type) or AGENT_EDITABLE.get(old.type),
                settings,
                old.settings,
            ),
        )
        self._save(registry, check, old)
        self._measure_again(check, old, at)
        return check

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

    def _measure_again(self, check: Check, old: Check, at: datetime) -> None:
        """The last reading is about the old settings: note that, and the check is due."""
        if check.settings == old.settings or check.type not in self.pull:
            return
        self.ledger.note_change(check.id, changed_note(check, at))
        state = self.ledger.state(check.id)
        if not state.incident_open:  # a failure of the old settings counts no longer
            self.ledger.save_state(check.id, replace(state, bad_streak=0, good_streak=0))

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
        Nothing is removed; a check keeps its type, system and pause, and how often and how
        urgent unless the file says so. The file may hang new things on systems that are there
        already."""
        registry = self._current()
        tables = to_tables(registry)
        for key in ("system", "check"):
            extra = raw_tables(data, key)
            ids = [str(r.get("id")) for r in extra]
            if len(set(ids)) != len(ids):
                raise EditError("invalid", f"the file names the same {key} twice")
            rows = {row["id"]: row for row in tables[key]}
            for row in extra:
                kept = rows.get(str(row.get("id")), {})
                keep = {k: kept[k] for k in ("interval_seconds", "severity") if k in kept}
                rows[str(row.get("id"))] = {**keep, **row}
            tables[key] = [*rows.values()]
        known = frozenset(
            set(self.pull) | set(PUSH) | set(AGENT) | {c.type for c in registry.checks.values()}
        )
        whole = parse({**data, **tables}, known)
        result = Merge([], [], [])
        for system in whole.systems.values():
            if system != registry.systems.get(system.id):
                new = system.id not in registry.systems
                (result.added if new else result.changed).append(system.id)
        checks: list[Check] = []
        seen: dict[tuple[object, ...], str] = {}
        for check in whole.checks.values():
            place = _measures(check)
            if place is not None and check.id in registry.checks:
                seen.setdefault(place, check.id)
        for check in whole.checks.values():
            old = registry.checks.get(check.id)
            if old is not None:
                if (old.type, old.system) != (check.type, check.system):
                    raise EditError("invalid", f"{check.id}: its type and system cannot change")
                check = replace(check, paused_until=old.paused_until)
            if check == old:
                continue
            try:
                validate_check(check, self.pull)
            except ValueError as exc:
                raise EditError("invalid", str(exc)) from None
            settings_text(check)  # what cannot be stored fails in the dry run too
            (result.added if old is None else result.changed).append(check.id)
            checks.append(check)
            place = _measures(check)
            if old is None and place is not None:
                first = seen.setdefault(place, check.id)
                if first != check.id:
                    result.twins.append((check.id, first))
        if apply:
            self._start(by, at)
            for system in whole.systems.values():
                self.catalog.save_system(system)
            for check in checks:
                self.catalog.save_check(check)
                if check.id in registry.checks:
                    self._measure_again(check, registry.checks[check.id], at)
        return result
