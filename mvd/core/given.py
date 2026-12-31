"""Who gave a right, when and how: the record behind ``mvd_whoami``'s ``rights``.

A grant's ``granted_by`` names whoever's rights it was given under. That is no proof that this
person decided it: ``mvd operator --admin NAME`` runs as that person whoever typed it, and an
agent under a standing order acts for one. So every grant and every assignment of a role also gets
a **decision** (table ``given``): one of the fixed ways below, the person, and the time.

The way comes from the path the change took, never from the caller: :meth:`Core.perform` opens
:func:`giving` around an action when it knows a person decided it (a strong browser session, an
approval that was used), the command line opens it as ``server``. Where nobody opened it nothing is
recorded, and the right reads as ``not_recorded``: never as somebody's decision.

What came from the server waits on the list of the person it names. Their yes (:func:`confirm`)
makes it their decision from then on; the right works the same before and after.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mvd.core.storage import utc_now


class Way(StrEnum):
    SESSION = "session"  # the person, in a browser session from a strong sign-in
    APPROVAL = "approval"  # asked by someone else, approved by the person in MVD
    ORDER = "standing_order"  # an agent, under the person's standing order
    SERVER = "server"  # a command on the server, under the person's name
    MVD = "mvd"  # MVD itself: a built-in role, or a right that moved along with its object


NOT_RECORDED = "not_recorded"  # from before this was recorded, or by another path

# The table of migration 9 of the permissions schema. The triggers keep it to what exists,
# whichever code takes a grant away.
TABLES = (
    """CREATE TABLE given (
        subject      TEXT PRIMARY KEY,
        way          TEXT NOT NULL
                     CHECK (way IN ('session', 'approval', 'standing_order', 'server', 'mvd')),
        person       TEXT REFERENCES principal(id),
        at           TEXT NOT NULL,
        confirmed_at TEXT,
        first_at     TEXT,
        CHECK (confirmed_at IS NULL OR way = 'server')
    ) STRICT""",
    "CREATE INDEX given_unconfirmed ON given (person) WHERE way = 'server'"
    " AND confirmed_at IS NULL",
    "CREATE TRIGGER given_grant_gone AFTER DELETE ON grant_entry"
    " BEGIN DELETE FROM given WHERE subject = OLD.id; END",
    "CREATE TRIGGER given_holder_grant_gone AFTER DELETE ON holder_grant"
    " BEGIN DELETE FROM given WHERE subject = OLD.id; END",
)


@dataclass(frozen=True)
class Given:
    """The last decision on a grant or an assignment. ``person`` is a principal id.
    ``first_at``: when a person decided to give it at all, kept through later changes of its
    mode; None while no person did."""

    way: Way
    person: str | None
    at: str
    confirmed_at: str | None = None
    first_at: str | None = None

    @property
    def decided_at(self) -> str | None:
        """Since when it is the person's own decision; None while it is not."""
        if self.way in (Way.SESSION, Way.APPROVAL):
            return self.at
        return self.confirmed_at if self.way is Way.SERVER else None


_giving: ContextVar[tuple[Way, str | None] | None] = ContextVar("mvd_giving", default=None)


@contextmanager
def giving(way: Way | None, person: str | None = None) -> Iterator[None]:
    """What is given inside was decided this way; None: nobody knows."""
    token = _giving.set(None if way is None else (way, person))
    try:
        yield
    finally:
        _giving.reset(token)


def record(conn: sqlite3.Connection, subject: str, *, changed: bool = False) -> None:
    """Record how the grant or assignment ``subject`` came about, or how it was changed: the
    last decision counts. An unknown way leaves nothing of an earlier one.

    ``changed``: it was there already, so this decides how it works and not that it was given.
    While no person decided that, a change leaves the record alone: what came from the server
    goes on waiting for the yes, and what was not recorded stays so."""
    now = _giving.get()
    before = of(conn, subject) if changed else None
    if changed and (before is None or before.first_at is None):
        return
    conn.execute("DELETE FROM given WHERE subject = ?", (subject,))
    if now is not None:
        made = Given(now[0], now[1], utc_now())
        first = before.first_at if before is not None else made.decided_at
        conn.execute(
            "INSERT INTO given (subject, way, person, at, first_at) VALUES (?, ?, ?, ?, ?)",
            (subject, made.way.value, made.person, made.at, first),
        )


def of(conn: sqlite3.Connection, subject: str) -> Given | None:
    row = conn.execute(
        "SELECT way, person, at, confirmed_at, first_at FROM given WHERE subject = ?", (subject,)
    ).fetchone()
    return Given(Way(str(row[0])), row[1], str(row[2]), row[3], row[4]) if row else None


# -- what came from the server and waits for a yes ------------------------------

# Grants to somebody else, and assignments that still stand, that carry this person's name.
_WAITING = """
    SELECT 'principal:' || g.principal, g.id, w.at FROM given w JOIN grant_entry g
      ON g.id = w.subject AND g.principal <> w.person
      WHERE w.way = 'server' AND w.confirmed_at IS NULL AND w.person = :person
      AND (g.ends_at IS NULL OR g.ends_at > :now)
    UNION ALL
    SELECT CASE WHEN g.role IS NULL THEN 'group:' || g.grp ELSE 'role:' || g.role END, g.id, w.at
      FROM given w JOIN holder_grant g ON g.id = w.subject
      WHERE w.way = 'server' AND w.confirmed_at IS NULL AND w.person = :person
    UNION ALL
    SELECT 'role:' || a.role, a.id, w.at FROM given w JOIN assignment a ON a.id = w.subject
      WHERE w.way = 'server' AND w.confirmed_at IS NULL AND w.person = :person
      AND a.ended_at IS NULL AND (a.ends_at IS NULL OR a.ends_at > :now)
"""


def waiting(conn: sqlite3.Connection, person: str) -> list[dict[str, Any]]:
    """What was given on the server under this person's name and has no yes yet: one item per
    role, group or agent, with everything the yes covers. ``state`` marks exactly that."""
    held: dict[str, dict[str, str]] = {}
    for holder, subject, at in conn.execute(
        _WAITING, {"person": person, "now": utc_now()}
    ).fetchall():
        held.setdefault(str(holder), {})[str(subject)] = str(at)
    found = []
    for holder, subjects in held.items():
        kind, _, holder_id = holder.partition(":")
        table = {"principal": "principal", "role": "role", "group": "principal_group"}[kind]
        name = conn.execute(
            f"SELECT name FROM {table} WHERE id = ?",  # noqa: S608 (fixed table names)
            (holder_id,),
        ).fetchone()
        filled = _filled(conn, holder_id) if kind == "role" else []
        item = {
            "holder": holder,
            "kind": kind,
            "id": holder_id,
            "name": str(name[0]),
            "at": min(subjects.values()),
            "rights": [r for s in sorted(subjects) if (r := _right(conn, s)) is not None],
            # Who gets them: a yes to a role's rights is a yes to who fills it now.
            "filled": [{"name": n, "new": a in subjects} for a, n in filled],
        }
        seen = json.dumps([item, sorted(subjects), filled], sort_keys=True)
        found.append({**item, "state": hashlib.sha256(seen.encode()).hexdigest()})
    return sorted(found, key=lambda i: (i["at"], i["holder"]))


def _filled(conn: sqlite3.Connection, role: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT a.id, COALESCE(p.name, g.name) FROM assignment a"
        " LEFT JOIN principal p ON p.id = a.principal"
        " LEFT JOIN principal_group g ON g.id = a.grp"
        " WHERE a.role = ? AND a.ended_at IS NULL ORDER BY a.created_at, a.id",
        (role,),
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _right(conn: sqlite3.Connection, grant: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT role, pattern, scope, mode, excluded, actions FROM grant_entry WHERE id = :id"
        " UNION ALL SELECT template, pattern, scope, mode, excluded, actions FROM holder_grant"
        " WHERE id = :id",
        {"id": grant},
    ).fetchone()
    if row is None:
        return None  # an assignment
    return {
        "id": grant,
        "role": row[0],
        "pattern": row[1],
        "scope": row[2],
        "mode": str(row[3]),
        "excluded": json.loads(row[4]) if row[4] else [],
        **({"actions": json.loads(row[5])} if row[5] else {}),
    }


def confirm(conn: sqlite3.Connection, person: str, holder: str, state: str) -> list[str]:
    """The person's yes to what :func:`waiting` showed for ``holder``: the grants and assignments it
    covers, none when that is no longer what they saw. In the caller's write transaction."""
    if not any(i["holder"] == holder and i["state"] == state for i in waiting(conn, person)):
        return []
    rows = conn.execute(_WAITING, {"person": person, "now": utc_now()}).fetchall()
    subjects = [str(r[1]) for r in rows if r[0] == holder]
    now = utc_now()
    for subject in subjects:
        conn.execute(
            "UPDATE given SET confirmed_at = ?, first_at = ? WHERE subject = ?", (now, now, subject)
        )
    return subjects
