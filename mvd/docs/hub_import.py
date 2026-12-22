"""Import the hub's handbook into the wiki (ADR 0013 decision 13).

Part of ``mvd hub import --hub-db COPY [--apply]``; :mod:`mvd.app` opens the hub database,
maps its participants to principals (:mod:`mvd.communication.hub_import`) and runs this part
and the conversations in one transaction. Carried over, with their times:

- **pages** with every version: title, text, reason, author, ``restored_from`` and time, and
  the page's owner. The hub kept a request's source inside the reason, so ``source`` stays
  empty; the hub's page class and domain are gone (rights come from grants);
- **registers** with their title, text and fields, and every version of every entry, retired
  ones included. A ``participant`` field (or a list of them) holds the MVD principal id. The
  hub kept no creation time of a register: the time of its first entry stands in. The
  hub's default registers, which it made itself, name nobody who changed them: MVD's first
  administrator stands in (counted);
- **values**: the hub kept only the current value, so each becomes version 1;
- the **decision log** with its ``seq``, so the order stays; the day is the UTC day of the
  line's time, as MVD's default.

History is kept as it was: the privacy check that refuses new text does not refuse an old
version. The import counts the page versions, entry versions and log lines it would refuse
now (values are meant to hold such things and are hidden when read). The hub's proposals
are not imported here: MVD's review of proposals arrives in its own change.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mvd.docs import registers, values
from mvd.docs.log import KINDS
from mvd.docs.pages import PageError, check_path
from mvd.docs.privacy import findings

TABLES = ("docs_page", "docs_version", "docs_register", "docs_entry", "docs_value", "docs_log")


class HubImportError(ValueError):
    """The handbook in the hub database cannot be imported as it is; nothing was written.
    The message names tables and counts, never content."""


def _time(value: object) -> str:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        raise HubImportError("the handbook holds a time that is not ISO 8601") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass
class Report:
    pages: int = 0
    versions: int = 0
    owners: int = 0
    registers: int = 0
    entries: int = 0
    entry_versions: int = 0
    retired: int = 0
    values: int = 0
    log: int = 0
    # Registers the hub made itself, naming nobody: the first administrator stands in.
    unnamed: int = 0
    # Rows written with the hub's own command line on the machine (its participant
    # ``local-operator``, never in the participant table): the first administrator stands in.
    operator: int = 0
    # Kept versions that the privacy check would refuse as new text.
    flagged: int = 0
    proposals: int = 0


@dataclass
class Rows:
    pages: list[tuple[Any, ...]] = field(default_factory=list)
    versions: list[tuple[Any, ...]] = field(default_factory=list)
    registers: list[tuple[Any, ...]] = field(default_factory=list)
    entries: list[tuple[Any, ...]] = field(default_factory=list)
    values: list[tuple[Any, ...]] = field(default_factory=list)
    log: list[tuple[Any, ...]] = field(default_factory=list)
    # Per register, the names of fields that hold principals (and whether as a list).
    people_fields: dict[str, dict[str, bool]] = field(default_factory=dict)


# The participant the hub's command line acts as (hub ``service.LOCAL_OPERATOR``).
LOCAL_OPERATOR = "local-operator"


def _flag(*texts: str) -> int:
    return int(any(findings(t) for t in texts if t))


def read(conn: sqlite3.Connection, known: Mapping[str, str]) -> tuple[Rows, Report]:
    """The handbook rows to write and their counts. ``known`` maps the hub ids of the
    participants that are imported to their actor text; references to others refuse."""
    rows, report = Rows(), Report()

    def who(hub_id: object, what: str) -> str:
        if str(hub_id) == LOCAL_OPERATOR:
            report.operator += 1
            return LOCAL_OPERATOR
        if str(hub_id) not in known:
            raise HubImportError(f"a {what} names a participant that is not imported")
        return str(hub_id)

    current: dict[str, str] = {}
    for path, version, title, body, reason, author, restored, created_at in conn.execute(
        "SELECT path, version, title, body, reason, author, restored_from, created_at"
        " FROM hb_version ORDER BY path, version"
    ):
        report.flagged += _flag(str(title), str(body), str(reason))
        rows.versions.append(
            (
                str(path),
                int(version),
                str(title),
                str(body),
                str(reason or ""),
                who(author, "page version"),
                None if restored is None else int(restored),
                _time(created_at),
            )
        )
    for r in rows.versions:
        current[f"{r[0]}\0{r[1]}"] = r[7]
    for path, version, owner, created_at in conn.execute(
        "SELECT path, version, owner, created_at FROM hb_page ORDER BY path"
    ):
        try:
            check_path(path)
        except PageError:
            raise HubImportError("a handbook path does not fit MVD's spelling") from None
        updated = current.get(f"{path}\0{version}")
        if updated is None:
            raise HubImportError("a handbook page points at a version that is not there")
        report.owners += int(owner is not None)
        rows.pages.append(
            (
                str(path),
                int(version),
                None if owner is None else who(owner, "page owner"),
                _time(created_at),
                updated,
            )
        )
    report.pages = len(rows.pages)
    report.versions = len(rows.versions)

    first_entry = {
        str(r): (str(a), str(t))
        for r, a, t in conn.execute(
            "SELECT register, author, min(created_at) FROM hb_entry GROUP BY register"
        )
    }
    for name, title, about, fields, owner, updated_by, updated_at in conn.execute(
        "SELECT name, title, about, fields, owner, updated_by, updated_at FROM hb_register"
        " ORDER BY name"
    ):
        try:
            registers.check_name(name)
            checked = registers.check_fields(json.loads(str(fields)))
        except (ValueError, PageError):
            raise HubImportError("a register's name or fields do not fit MVD") from None
        rows.people_fields[str(name)] = {
            f["name"]: f["type"] == "list"
            for f in checked
            if f["type"] == "participant" or f.get("of") == "participant"
        }
        first = first_entry.get(str(name))
        by = next(
            (str(c) for c in (updated_by, owner, first and first[0]) if c and str(c) in known),
            None,
        )
        report.unnamed += int(by is None)
        rows.registers.append(
            (
                str(name),
                str(title),
                str(about or ""),
                json.dumps(checked),
                by,
                _time(first[1] if first else updated_at),
                _time(updated_at),
            )
        )
    report.registers = len(rows.registers)

    keys: set[tuple[str, str]] = set()
    for register, key, version, data, retired, reason, author, created_at in conn.execute(
        "SELECT register, key, version, data, retired, reason, author, created_at"
        " FROM hb_entry ORDER BY register, key, version"
    ):
        try:
            registers.check_key(key)
            parsed = json.loads(str(data))
        except (ValueError, PageError):
            raise HubImportError("a register entry's key or data do not fit MVD") from None
        if not isinstance(parsed, dict):
            raise HubImportError("a register entry's data is not an object")
        report.flagged += _flag(str(data), str(reason or ""))
        keys.add((str(register), str(key)))
        rows.entries.append(
            (
                str(register),
                str(key),
                int(version),
                parsed,
                int(bool(retired)),
                str(reason or ""),
                who(author, "register entry"),
                _time(created_at),
            )
        )
    report.entries = len(keys)
    report.entry_versions = len(rows.entries)
    latest: dict[tuple[str, str], int] = {}
    for e in rows.entries:
        latest[(e[0], e[1])] = e[4]
    report.retired = sum(latest.values())

    for key, value, updated_by, updated_at in conn.execute(
        "SELECT key, value, updated_by, updated_at FROM hb_value ORDER BY key"
    ):
        if not values.KEY.fullmatch(str(key)):
            raise HubImportError("a value key does not fit MVD")
        rows.values.append((str(key), str(value), who(updated_by, "value"), _time(updated_at)))
    report.values = len(rows.values)

    for seq, author, kind, text, page, created_at in conn.execute(
        "SELECT seq, author, kind, text, page, created_at FROM hb_log ORDER BY seq"
    ):
        if kind not in KINDS:
            raise HubImportError("a log line has a kind MVD does not know")
        moment = _time(created_at)
        report.flagged += _flag(str(text))
        rows.log.append(
            (
                int(seq),
                str(kind),
                moment[:10],
                str(text),
                None if page in (None, "") else str(page),
                who(author, "log line"),
                moment,
            )
        )
    report.log = len(rows.log)
    report.proposals = int(conn.execute("SELECT count(*) FROM hb_proposal").fetchone()[0])
    return rows, report


def _people(data: dict[str, Any], fields: Mapping[str, bool], ids: Mapping[str, str]) -> str:
    """Entry data with principals named by their MVD id; other values as they were."""
    out = dict(data)
    for name, is_list in fields.items():
        value = out.get(name)
        if is_list and isinstance(value, list):
            out[name] = [ids.get(v, v) if isinstance(v, str) else v for v in value]
        elif not is_list and isinstance(value, str):
            out[name] = ids.get(value, value)
    return json.dumps(out, sort_keys=True, ensure_ascii=False)


def write(
    db: sqlite3.Connection,
    rows: Rows,
    ids: Mapping[str, str],
    actors: Mapping[str, str],
    stand_in: str | None = None,
) -> None:
    """Write the rows inside the caller's transaction, hub ids turned into MVD ids.
    ``stand_in`` is the MVD principal for a register that names nobody and for what the
    hub's command line wrote."""

    def pid(hub_id: str) -> str | None:
        return stand_in if hub_id == LOCAL_OPERATOR else ids[hub_id]

    def act(hub_id: str) -> str:
        return "operator:hub-cli (hub)" if hub_id == LOCAL_OPERATOR else actors[hub_id]

    db.executemany(
        "INSERT INTO docs_page (path, version, owner, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [(p[0], p[1], None if p[2] is None else ids[p[2]], p[3], p[4]) for p in rows.pages],
    )
    db.executemany(
        "INSERT INTO docs_version (path, version, title, body, reason, source, author, actor,"
        " restored_from, created_at) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?)",
        [(*v[:5], pid(v[5]), act(v[5]), v[6], v[7]) for v in rows.versions],
    )
    db.executemany(
        "INSERT INTO docs_register (name, title, about, fields, updated_by, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(*r[:4], stand_in if r[4] is None else ids[r[4]], r[5], r[6]) for r in rows.registers],
    )
    db.executemany(
        "INSERT INTO docs_entry (register, key, version, data, retired, reason, author, actor,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                e[0],
                e[1],
                e[2],
                _people(e[3], rows.people_fields.get(e[0], {}), ids),
                e[4],
                e[5],
                pid(e[6]),
                act(e[6]),
                e[7],
            )
            for e in rows.entries
        ],
    )
    db.executemany(
        "INSERT INTO docs_value (key, version, value, reason, author, actor, created_at)"
        " VALUES (?, 1, ?, '', ?, ?, ?)",
        [(v[0], v[1], pid(v[2]), act(v[2]), v[3]) for v in rows.values],
    )
    db.executemany(
        "INSERT INTO docs_log (seq, kind, day, text, page, source, author, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, '', ?, ?, ?)",
        [(*line[:5], pid(line[5]), act(line[5]), line[6]) for line in rows.log],
    )
