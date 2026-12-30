"""Registers: named lists of entries with typed fields that MVD can check.

A register is a name, a title and a list of fields. Every change to an entry is a new
version that is kept forever, like a page; ``retired`` takes an entry out of use without
losing it. Fields can point at principals, components (entries of the ``components``
register) or wiki pages, so the checks can show what needs attention: a required field
left empty, a principal who is no longer active, a link to nothing, a review date that
passed, a check that is too old.

Registers are defined at run time. Who may define a register or change its entries comes
from grants only (scope ``register:<name>``); this module holds no permission logic.
Rewritten from the hub's registers.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from mvd.core.identity import Principal
from mvd.core.storage import Store, utc_now
from mvd.docs.pages import MAX_NOTE, MAX_TITLE, PageError, PageNotFound, check_path, clean
from mvd.docs.privacy import findings

REGISTER_READ = "docs.register.read"
REGISTER_WRITE = "docs.register.write"
REGISTER_DEFINE = "docs.register.define"
SCOPE_PREFIX = "register:"

TYPES = ("text", "longtext", "participant", "component", "page", "url", "date", "enum", "list")
LIST_OF = ("text", "participant", "component", "page")
MAX_FIELDS = 40
MAX_VALUE = 4000
MAX_ABOUT = 4000
MAX_ITEMS = 50
# How many days ahead a due date warns (mvd.docs.dates), unless the field says otherwise.
WARN_DAYS = (30, 7, 1)
MAX_WARN_DAYS = 365
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
FIELD = re.compile(r"[a-z][a-z0-9_-]{0,39}")
KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
# Names the API uses for its own routes.
RESERVED = frozenset({"checks"})
COMPONENTS = "components"


class RegisterError(PageError):
    """A request about a register that cannot be done as asked."""


class RegisterNotFound(PageNotFound):
    """No such register or entry."""


class EntryConflict(Exception):
    """The entry moved on since the version the change builds on."""


def check_name(name: object) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED:
        raise RegisterError(
            "a register name is lower-case words with '-', like access", code="register_name"
        )
    return name


def check_key(key: object) -> str:
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise RegisterError(
            "an entry key is lower-case words with '-', like backup-disk", code="entry_key"
        )
    return key


def scope(name: str) -> str:
    """The permission scope of a register."""
    return SCOPE_PREFIX + check_name(name)


def _warn_days(name: str, field: dict[str, Any]) -> list[int]:
    days = field["warn_days"]
    if (
        field.get("due") is not True
        or not isinstance(days, list)
        or len(days) > 5
        or not all(type(d) is int and 1 <= d <= MAX_WARN_DAYS for d in days)
    ):
        raise RegisterError(
            f"warn_days of {name} is a list of at most 5 numbers from 1 to {MAX_WARN_DAYS},"
            " on a date field with due (an empty list turns the warning off)",
            code="fields",
        )
    return sorted(set(days), reverse=True)


def check_fields(fields: object) -> list[dict[str, Any]]:
    """Field definitions, cleaned: name, type, required, and per type its extras."""
    if not isinstance(fields, list) or not fields or len(fields) > MAX_FIELDS:
        raise RegisterError(
            f"fields is a list of 1 to {MAX_FIELDS} field definitions", code="fields"
        )
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for f in fields:
        if not isinstance(f, dict):
            raise RegisterError("each field is an object", code="fields")
        name, typ = f.get("name"), f.get("type")
        if not isinstance(name, str) or not FIELD.fullmatch(name) or name in seen:
            raise RegisterError(
                f"field name {name!r} must be unique lower-case words", code="fields"
            )
        if typ not in TYPES:
            raise RegisterError(f"field type is one of {', '.join(TYPES)}", code="fields")
        seen.add(name)
        field: dict[str, Any] = {"name": name, "type": typ, "required": f.get("required") is True}
        if typ == "enum":
            options = f.get("options")
            if not (
                isinstance(options, list)
                and options
                and len(options) <= MAX_ITEMS
                and all(isinstance(o, str) and o and len(o) <= 80 for o in options)
            ):
                raise RegisterError(f"enum field {name} needs options", code="fields")
            field["options"] = list(options)
        if typ == "list":
            of = f.get("of", "text")
            if of not in LIST_OF:
                raise RegisterError(f"list field {name} holds {', '.join(LIST_OF)}", code="fields")
            field["of"] = of
        if typ == "date":
            if f.get("due") is True:
                field["due"] = True
            if f.get("warn_days") is not None:
                field["warn_days"] = _warn_days(name, f)
            age = f.get("max_age_days")
            if isinstance(age, int) and not isinstance(age, bool) and age > 0:
                field["max_age_days"] = age
        out.append(field)
    return out


def _refuse_private(text: str, what: str) -> None:
    found = findings(text)
    if found:
        raise RegisterError(
            f"the {what} seems to hold "
            + ", ".join(sorted(set(found)))
            + "; point to where it is kept instead",
            code="private",
        )


@dataclass(frozen=True)
class Register:
    name: str
    title: str
    about: str
    fields: list[dict[str, Any]]
    updated_by: str
    updated_at: str

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "title": self.title,
            "about": self.about,
            "fields": self.fields,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class Entry:
    register: str
    key: str
    version: int
    data: dict[str, Any]
    retired: bool
    reason: str
    author: str
    author_name: str
    created_at: str

    def to_json(self) -> dict[str, object]:
        return {
            "key": self.key,
            "version": self.version,
            "data": self.data,
            "retired": self.retired,
            "reason": self.reason,
            "author": self.author,
            "author_name": self.author_name,
            "updated_at": self.created_at,
        }


def page_of(entry: Entry) -> str | None:
    """The wiki path in an entry's ``page``, or None when it holds no path."""
    page = entry.data.get("page")
    try:
        return check_path(page) if isinstance(page, str) else None
    except PageError:
        return None


_ENTRY_SELECT = """SELECT e.register, e.key, e.version, e.data, e.retired, e.reason, e.author,
        p.name, e.created_at
    FROM docs_entry e JOIN principal p ON p.id = e.author"""
# The current version of each entry.
_CURRENT = (
    " WHERE e.version = (SELECT MAX(x.version) FROM docs_entry x"
    " WHERE x.register = e.register AND x.key = e.key)"
)


def _entry(row: sqlite3.Row | tuple[object, ...]) -> Entry:
    return Entry(
        register=str(row[0]),
        key=str(row[1]),
        version=int(str(row[2])),
        data=json.loads(str(row[3])),
        retired=bool(row[4]),
        reason=str(row[5]),
        author=str(row[6]),
        author_name=str(row[7]),
        created_at=str(row[8]),
    )


class Registers:
    """Registers and their entries in the core store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    # -- reading ----------------------------------------------------------

    def registers(self) -> list[dict[str, object]]:
        """Every register with the number of entries in use, by name."""
        # Fixed text only; no caller input in the query.
        query = (
            "SELECT r.name, r.title, r.about, r.updated_at,"  # noqa: S608
            " (SELECT COUNT(*) FROM docs_entry e"
            + _CURRENT
            + " AND e.register = r.name AND e.retired = 0) FROM docs_register r ORDER BY r.name"
        )
        with self._store.reading() as conn:
            rows = conn.execute(query).fetchall()
        return [
            {"name": r[0], "title": r[1], "about": r[2], "updated_at": r[3], "entries": int(r[4])}
            for r in rows
        ]

    def register(self, name: str) -> Register:
        check_name(name)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT r.name, r.title, r.about, r.fields, p.name, r.updated_at"
                " FROM docs_register r JOIN principal p ON p.id = r.updated_by WHERE r.name = ?",
                (name,),
            ).fetchone()
        if row is None:
            raise RegisterNotFound("no such register")
        return Register(
            name=str(row[0]),
            title=str(row[1]),
            about=str(row[2]),
            fields=json.loads(str(row[3])),
            updated_by=str(row[4]),
            updated_at=str(row[5]),
        )

    def entries(self, name: str, *, retired: bool = False) -> list[Entry]:
        """The current version of every entry, by key; retired ones only when asked."""
        self.register(name)
        with self._store.reading() as conn:
            rows = conn.execute(
                _ENTRY_SELECT + _CURRENT + " AND e.register = ? AND (? OR e.retired = 0)"
                " ORDER BY e.key",
                (name, int(retired)),
            ).fetchall()
        return [_entry(r) for r in rows]

    def names(self, register: Register, entries: Sequence[Entry]) -> dict[str, str]:
        """The names of the people and agents these entries refer to, by principal id."""
        ids: set[str] = set()
        for f in register.fields:
            if "participant" in (f["type"], f.get("of")):
                for entry in entries:
                    value = entry.data.get(f["name"])
                    ids.update(str(v) for v in (value if isinstance(value, list) else [value]) if v)
        with self._store.reading() as conn:
            rows = conn.execute("SELECT id, name FROM principal").fetchall() if ids else []
        return {str(row[0]): str(row[1]) for row in rows if str(row[0]) in ids}

    def history(self, name: str, key: str) -> list[Entry]:
        """Every version of one entry, newest first."""
        self.register(name)
        check_key(key)
        with self._store.reading() as conn:
            rows = conn.execute(
                _ENTRY_SELECT + " WHERE e.register = ? AND e.key = ? ORDER BY e.version DESC",
                (name, key),
            ).fetchall()
        if not rows:
            raise RegisterNotFound("no such entry")
        return [_entry(r) for r in rows]

    # -- checking -----------------------------------------------------------

    def _principal(self, ref: str) -> str:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id FROM principal WHERE id = ? UNION ALL"
                " SELECT id FROM principal WHERE name = ? LIMIT 1",
                (ref, ref),
            ).fetchone()
        if row is None:
            raise RegisterError(f"{ref!r} is not a known principal", code="principal")
        return str(row[0])

    def _value(self, field: dict[str, Any], raw: object, typ: str) -> object:
        name = field["name"]
        if typ == "list":
            if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
                raise RegisterError(
                    f"{name} is a list of at most {MAX_ITEMS} items", code="field", field=name
                )
            return [self._value(field, item, field["of"]) for item in raw]
        if not isinstance(raw, str):
            raise RegisterError(f"{name} must be text", code="field", field=name)
        text = clean(raw, MAX_VALUE, name).strip()
        if typ == "participant":
            return self._principal(text)
        if typ == "page":
            return check_path(text)
        if typ == "component" and not KEY.fullmatch(text):
            raise RegisterError(f"{name} is a component key", code="field", field=name)
        if typ == "url" and not text.startswith("https://"):
            raise RegisterError(f"{name} must start with https://", code="field", field=name)
        if typ == "date":
            try:
                date.fromisoformat(text)
            except ValueError:
                raise RegisterError(
                    f"{name} is a date like 2026-12-31", code="field", field=name
                ) from None
            if len(text) != 10:
                raise RegisterError(f"{name} is a date like 2026-12-31", code="field", field=name)
        if typ == "enum" and text not in field["options"]:
            raise RegisterError(
                f"{name} is one of {', '.join(field['options'])}", code="field", field=name
            )
        if typ == "text" and "\n" in text:
            raise RegisterError(f"{name} is one line", code="field", field=name)
        return text

    def clean_entry(
        self, name: str, key: str, data: object, reason: object = ""
    ) -> tuple[dict[str, Any], str]:
        """The entry's data checked against the register's fields, and its reason; refuses
        unknown fields, a missing required field and private data."""
        register = self.register(name)
        check_key(key)
        if not isinstance(data, dict):
            raise RegisterError("data is an object of field values", code="field")
        known = {f["name"]: f for f in register.fields}
        unknown = set(data) - set(known)
        if unknown:
            raise RegisterError(
                "unknown fields: " + ", ".join(sorted(unknown)),
                code="field",
                field=", ".join(sorted(unknown)),
            )
        out: dict[str, Any] = {}
        for field_name, field in known.items():
            raw = data.get(field_name)
            # Normalise first, so a value of only spaces counts as empty.
            value = (
                None
                if raw is None or raw == "" or raw == []
                else self._value(field, raw, field["type"])
            )
            if value is None or value == "" or value == []:
                if field["required"]:
                    raise RegisterError(
                        f"{field_name} is required", code="required", field=field_name
                    )
                continue
            out[field_name] = value
        reason = clean(reason, MAX_NOTE, "reason").strip()
        _refuse_private(json.dumps(out, ensure_ascii=False), "entry")
        _refuse_private(reason, "reason")
        return out, reason

    @staticmethod
    def clean_definition(
        title: object, fields: object, about: object = ""
    ) -> tuple[str, list[dict[str, Any]], str]:
        title = clean(title, MAX_TITLE, "title").strip()
        about = clean(about, MAX_ABOUT, "about").strip()
        if not title:
            raise RegisterError("a register needs a title", code="title")
        checked = check_fields(fields)
        _refuse_private(title + "\n" + about + "\n" + json.dumps(checked), "definition")
        return title, checked, about

    # -- writing ----------------------------------------------------------

    def define(
        self, who: Principal, name: str, title: str, fields: object, about: str = ""
    ) -> Register:
        """Create a register or change its title, text and fields. Old entries keep their
        data; a field that is gone is no longer shown or checked."""
        check_name(name)
        title, checked, about = self.clean_definition(title, fields, about)
        now = utc_now()
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO docs_register (name, title, about, fields, updated_by, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET"
                " title = excluded.title, about = excluded.about, fields = excluded.fields,"
                " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                (name, title, about, json.dumps(checked), who.id, now, now),
            )
        return self.register(name)

    def put(
        self,
        who: Principal,
        name: str,
        key: str,
        data: object,
        base_version: int,
        *,
        reason: str = "",
        retired: bool = False,
    ) -> Entry:
        """Save a new version of an entry. ``base_version`` is the version the change builds
        on (0 for a new entry); an entry that moved on is an :class:`EntryConflict`."""
        checked, reason = self.clean_entry(name, key, data, reason)
        body = json.dumps(checked, sort_keys=True, ensure_ascii=False)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT version, data, retired FROM docs_entry WHERE register = ? AND key = ?"
                " ORDER BY version DESC LIMIT 1",
                (name, key),
            ).fetchone()
            current = int(row[0]) if row else 0
            if base_version != current:
                raise EntryConflict(
                    f"the entry is at version {current}, not {base_version}; read it again"
                )
            if row is not None and str(row[1]) == body and bool(row[2]) == retired:
                raise RegisterError("nothing changed", code="unchanged")
            conn.execute(
                "INSERT INTO docs_entry (register, key, version, data, retired, reason, author,"
                " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    key,
                    current + 1,
                    body,
                    int(retired),
                    reason,
                    who.id,
                    who.actor[:900],
                    utc_now(),
                ),
            )
        return self.history(name, key)[0]

    def open_entries(self, name: str) -> list[tuple[str, str, str, str, str | None]]:
        """The entries in use with status ``open``, for ``mvd tasks import``: key, ``what``,
        who raised it (else who wrote it), since when, and its page. None without the
        register. Imported entries were never checked, so a date or page that does not fit is
        left out here. Refuses a register whose ``status`` is not just open or done."""
        try:
            register = self.register(name)
        except RegisterNotFound:
            return []
        status = next((f for f in register.fields if f["name"] == "status"), {})
        if set(status.get("options", ())) != {"open", "done"}:
            raise RegisterError(f"the status of the register {name} is not open or done")
        with self._store.reading() as conn:
            known = {str(r[0]) for r in conn.execute("SELECT id FROM principal")}
        out = []
        for e in self.entries(name):
            what, raised = e.data.get("what"), e.data.get("raised_by")
            if e.data.get("status") != "open" or not isinstance(what, str) or not what.strip():
                continue
            try:
                day = date.fromisoformat(str(e.data.get("since"))).isoformat()
                made = f"{day}T00:00:00.000000+00:00"
            except ValueError:
                made = e.created_at
            maker = raised if isinstance(raised, str) and raised in known else e.author
            out.append((e.key, what, maker, made, page_of(e)))
        return out

    def set_status(self, who: Principal, name: str, key: str, status: str, reason: str) -> None:
        """A new version of an entry with only its ``status`` other: the task made from it
        changed (ADR 0015 decision 13). An entry out of use stays so: putting it back needs
        the right to write the register, so opening its task is refused."""
        entry = self.history(name, key)[0]
        if entry.retired and status == "open":
            raise RegisterError(f"the entry {key} of the register {name} is retired; use it again")
        if entry.retired or entry.data.get("status") == status:
            return
        data = {**entry.data, "status": status}
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO docs_entry (register, key, version, data, retired, reason, author,"
                " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    key,
                    entry.version + 1,
                    json.dumps(data, sort_keys=True, ensure_ascii=False),
                    0,
                    reason,
                    who.id,
                    who.actor[:900],
                    utc_now(),
                ),
            )

    # -- what needs attention ------------------------------------------------

    def order(self) -> list[str]:
        """Component keys in the order to build them: each after what it depends on."""
        try:
            entries = self.entries(COMPONENTS)
        except RegisterNotFound:
            return []
        comps: dict[str, list[str]] = {}
        for e in entries:
            depends = e.data.get("depends_on", [])
            comps[e.key] = [str(d) for d in depends] if isinstance(depends, list) else []
        done: list[str] = []
        state: dict[str, int] = {}

        def visit(key: str, trail: list[str]) -> None:
            if state.get(key) == 2 or key not in comps:
                return
            if state.get(key) == 1:
                raise RegisterError(
                    "components depend on each other in a circle: " + " > ".join([*trail, key]),
                    code="fields",
                )
            state[key] = 1
            for dep in comps[key]:
                visit(dep, [*trail, key])
            state[key] = 2
            done.append(key)

        for key in sorted(comps):
            visit(key, [])
        return done

    def checks(self, today: date | None = None, *, names: bool = False) -> list[dict[str, Any]]:
        """What in the registers needs attention, by register and key. People are named only
        with ``names``, for who may see who is here; else by id, as in the register itself."""
        today = today or date.fromisoformat(utc_now()[:10])
        with self._store.reading() as conn:
            people = {
                str(r[0]): (str(r[1]), bool(r[2]))
                for r in conn.execute("SELECT id, name, active FROM principal").fetchall()
            }
            pages = {str(r[0]) for r in conn.execute("SELECT path FROM docs_page").fetchall()}
            registers = conn.execute(
                "SELECT name, fields FROM docs_register ORDER BY name"
            ).fetchall()
        comps = (
            {e.key for e in self.entries(COMPONENTS)}
            if any(str(r[0]) == COMPONENTS for r in registers)
            else set()
        )
        out: list[dict[str, Any]] = []

        def flag(register: str, key: str, problem: str, code: str, **args: Any) -> None:
            # ``problem`` is English for agents; ``code`` and ``args`` are for the
            # interface, which words them from the NL/EN catalogues (docs.check.<code>).
            out.append(
                {"register": register, "key": key, "problem": problem, "code": code, "args": args}
            )

        for reg in registers:
            name, fields = str(reg[0]), json.loads(str(reg[1]))
            for entry in self.entries(name):
                data = entry.data
                for f in fields:
                    value = data.get(f["name"])
                    if value is None or value == "" or value == []:
                        if f["required"]:
                            flag(name, entry.key, f"{f['name']} is empty", "empty", field=f["name"])
                        continue
                    typ = f.get("of") if f["type"] == "list" else f["type"]
                    for item in value if isinstance(value, list) else [value]:
                        if typ == "participant":
                            known = people.get(str(item))
                            if known is None or not known[1]:
                                label = known[0] if known and names else str(item)
                                flag(
                                    name,
                                    entry.key,
                                    f"{f['name']}: {label} is not active",
                                    "inactive",
                                    field=f["name"],
                                    name=label,
                                )
                        if typ == "component" and item not in comps:
                            flag(
                                name,
                                entry.key,
                                f"{f['name']}: no component {item}",
                                "no_component",
                                field=f["name"],
                                item=item,
                            )
                        if typ == "page" and item not in pages:
                            flag(
                                name,
                                entry.key,
                                f"{f['name']}: no page {item}",
                                "no_page",
                                field=f["name"],
                                item=item,
                            )
                    if f["type"] == "date":
                        try:
                            day = date.fromisoformat(str(value))
                        except ValueError:
                            continue
                        if f.get("due") and day < today:
                            flag(
                                name,
                                entry.key,
                                f"{f['name']} passed ({value})",
                                "passed",
                                field=f["name"],
                                day=str(value),
                            )
                        age = f.get("max_age_days")
                        if age and (today - day).days > age:
                            flag(
                                name,
                                entry.key,
                                f"{f['name']} older than {age} days ({value})",
                                "stale",
                                field=f["name"],
                                days=age,
                                day=str(value),
                            )
                if name == COMPONENTS:
                    if data.get("status") in ("missing", "broken"):
                        flag(
                            name,
                            entry.key,
                            f"status {data['status']}",
                            "status",
                            status=data["status"],
                        )
                    if not data.get("owner"):
                        flag(name, entry.key, "no owner", "no_owner")
                    if not data.get("manual"):
                        flag(name, entry.key, "no manual path (works without AI)", "no_manual")
        return out

    def count(self) -> int:
        with self._store.reading() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM docs_register").fetchone()[0])
