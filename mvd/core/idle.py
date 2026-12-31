"""What stops after a number of days without use (ADR 0028 decisions 27 and 31): a way in, a role
somebody has or a single right.

The end that every check reads (``expires_at`` of a key or sign-in, ``ends_at`` of a role or
right) is then the day it stops when nobody uses it. Each use moves it, never past ``last``, the
end that a person chose. So nothing but this module and whoever sets an end knows about use.

*Use* is an action that succeeded and that this right was needed for (:meth:`Core.perform`);
connecting or asking for the list of tools is not. When several roles or rights cover an action it
counts for each.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from mvd.core.ends import outlasts, passed

# At most this often one use is written down: a busy agent acts many times a minute.
_EVERY: Final = timedelta(hours=1)

TABLES = (
    """CREATE TABLE idle (
        subject TEXT PRIMARY KEY,
        kind    TEXT NOT NULL CHECK (kind IN ('key', 'app', 'role', 'right')),
        who     TEXT NOT NULL REFERENCES principal(id),
        days    INTEGER NOT NULL CHECK (days BETWEEN 1 AND 365),
        last    TEXT
    ) STRICT""",
    "CREATE INDEX idle_who ON idle (who)",
)

# Where the end of each kind stands, and with how many digits.
_WHERE: Final = {
    "key": ("token", "expires_at", "seconds"),
    "app": ("oauth_grant", "expires_at", "microseconds"),
    "role": ("assignment", "ends_at", "seconds"),
    "right": ("grant_entry", "ends_at", "seconds"),
}


STAYS: Final = "what belongs to a machine or to MVD itself never stops for not being used"


def stays(conn: sqlite3.Connection, who: str) -> bool:
    """Whether nothing of ``who`` may stop for not being used (ADR 0028 decision 31): a machine,
    or an agent that comes with MVD. That one nobody made, and it never had a way in."""
    row = conn.execute(
        "SELECT name LIKE 'machine.%' OR (kind = 'agent' AND created_by IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM token WHERE principal = p.id)"
        " AND NOT EXISTS (SELECT 1 FROM oauth_grant WHERE principal = p.id))"
        " FROM principal p WHERE id = ?",
        (who,),
    ).fetchone()
    return row is not None and bool(row[0])


@dataclass(frozen=True)
class Idle:
    days: int
    last: str | None  # the end a person chose; None: none


def _ahead(days: int, last: str | None, digits: str) -> str:
    until = datetime.now(UTC) + timedelta(days=days)
    if last is not None and datetime.fromisoformat(last) <= until:
        return last
    return until.isoformat(timespec=digits)


def keep(
    conn: sqlite3.Connection,
    kind: str,
    subject: str,
    who: str,
    last: str | None,
    days: int | None,
) -> str | None:
    """Write down that ``subject`` stops after ``days`` without use (None: it does not), and
    return the end to store with it. ``last``: the end a person chose."""
    conn.execute("DELETE FROM idle WHERE subject = ?", (subject,))
    if days is None:
        return last
    conn.execute(
        "INSERT INTO idle (subject, kind, who, days, last) VALUES (?, ?, ?, ?, ?)",
        (subject, kind, who, days, last),
    )
    return _ahead(days, last, _WHERE[kind][2])


def forget(conn: sqlite3.Connection) -> None:
    """Drop the rules of single rights that are gone."""
    conn.execute(
        "DELETE FROM idle WHERE kind = 'right' AND subject NOT IN (SELECT id FROM grant_entry)"
    )


def hand_on(conn: sqlite3.Connection, old: str, new: str | None) -> None:
    """``old`` is replaced: use no longer moves its end. With ``new``, what takes its place with
    the same end stops by the same rule."""
    if new is None:
        conn.execute("DELETE FROM idle WHERE subject = ?", (old,))
    else:
        conn.execute("UPDATE idle SET subject = ? WHERE subject = ?", (new, old))


def longer(now: str | None, rule: Idle | None, last: str | None, days: int | None) -> bool:
    """Whether something that ends at ``now`` by ``rule`` goes on for longer with ``last`` as its
    end and ``days`` without use; also when only its days would start again."""
    ahead = last if days is None else _ahead(days, last, "seconds")
    return outlasts(ahead, now) or outlasts(last, rule.last if rule is not None else now)


def of(conn: sqlite3.Connection, who: str) -> dict[str, Idle]:
    """Everything of somebody that stops without use, by its id."""
    rows = conn.execute("SELECT subject, days, last FROM idle WHERE who = ?", (who,)).fetchall()
    return {str(r[0]): Idle(int(r[1]), None if r[2] is None else str(r[2])) for r in rows}


def shown(rules: dict[str, Idle], subject: str) -> dict[str, Any]:
    """For whoever reads until when something lasts."""
    rule = rules.get(subject)
    return {"unused_days": rule and rule.days, "last_end": rule and rule.last}


@dataclass(frozen=True)
class Move:
    """The end of something that was used just now, and the later one it gets."""

    kind: str
    subject: str
    now: str
    until: str


def due(conn: sqlite3.Connection, who: str, subjects: Collection[str]) -> list[Move]:
    """What of these goes on for as many days again now that somebody used it. Not what ended,
    nor what was written down less than an hour ago."""
    found = []
    for subject, kind, days, last in conn.execute(
        "SELECT subject, kind, days, last FROM idle WHERE who = ?", (who,)
    ).fetchall():
        if subject not in subjects:
            continue
        table, column, digits = _WHERE[str(kind)]
        row = conn.execute(
            f"SELECT {column} FROM {table} WHERE id = ?",  # noqa: S608 (constants)
            (subject,),
        ).fetchone()
        if row is None or row[0] is None:
            continue
        now = str(row[0])
        until = _ahead(int(days), None if last is None else str(last), digits)
        further = datetime.fromisoformat(until) - datetime.fromisoformat(now)
        if not passed(now) and further > (timedelta() if until == last else _EVERY):
            found.append(Move(str(kind), str(subject), now, until))
    return found


def move(conn: sqlite3.Connection, moves: Iterable[Move]) -> None:
    for one in moves:
        table, column, _ = _WHERE[one.kind]
        conn.execute(
            f"UPDATE {table} SET {column} = ? WHERE id = ? AND {column} = ?",  # noqa: S608 (constants)
            (one.until, one.subject, one.now),
        )
