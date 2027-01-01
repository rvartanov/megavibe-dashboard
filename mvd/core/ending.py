"""What stops soon, for the one notice beforehand (ADR 0028 decision 30): ways in, roles and single
rights. A week before; a day before when it lasts less than two weeks; nothing for what lasts a
day or less. A machine is told of by itself (``Identities.agent_token_ends``): its key does not
renew itself, so it is enrolled again. Nor is a person told of what MVD made
for their own sign-in (a passkey, password or link): they simply sign in again."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from mvd.core.identity import MACHINE
from mvd.core.storage import Store

WEEK: Final = timedelta(days=7)
DAY: Final = timedelta(days=1)
SHORT: Final = timedelta(days=14)

# (id, who, name to read, since when, until when) of everything with an end.
_ALL: Final = """
    SELECT id, principal, label, created_at, expires_at FROM token
     WHERE expires_at IS NOT NULL AND revoked_at IS NULL AND replaced_by IS NULL
       AND id NOT IN (SELECT token FROM passkey WHERE token IS NOT NULL
         UNION SELECT token FROM password_token
         UNION SELECT token FROM web_session WHERE by_link = 1)
    UNION ALL
    SELECT g.id, g.principal, c.name, g.created_at, g.expires_at FROM oauth_grant g
      JOIN oauth_client c ON c.id = g.client WHERE g.revoked_at IS NULL
    UNION ALL
    SELECT a.id, a.principal, r.name, a.created_at, a.ends_at FROM assignment a
      JOIN role r ON r.id = a.role
     WHERE a.ends_at IS NOT NULL AND a.ended_at IS NULL AND a.principal IS NOT NULL
    UNION ALL
    SELECT id, principal, replace(coalesce(pattern, role), 'package:', ''), granted_at, ends_at
      FROM grant_entry
     WHERE ends_at IS NOT NULL
"""


@dataclass(frozen=True)
class Ending:
    who: str  # the name of whoever loses it
    kind: str  # "agent" or "person"
    what: tuple[str, ...]  # names, the first to stop in front
    ends_at: str  # of the first


def _soon(began: str, ends_at: str, days: int | None, last: str | None, now: datetime) -> bool:
    end = datetime.fromisoformat(ends_at)
    if days is not None and ends_at != last:
        lasts = timedelta(days=days)
    else:
        lasts = end - datetime.fromisoformat(began)
    if lasts <= DAY + timedelta(minutes=1):
        return False
    return now < end <= now + (DAY if lasts < SHORT else WEEK)


def _rows(conn: sqlite3.Connection, now: datetime) -> Iterator[tuple[str, str, str, str]]:
    for name, kind, what, began, ends_at, days, last in conn.execute(
        "SELECT p.name, p.kind, x.label, x.created_at, x.expires_at, i.days, i.last"  # noqa: S608 (a constant)
        f" FROM ({_ALL}) x JOIN principal p ON p.id = x.principal"
        " LEFT JOIN idle i ON i.subject = x.id"
        " WHERE p.active = 1 AND p.removed_at IS NULL ORDER BY x.expires_at, x.id"
    ).fetchall():
        if not str(name).startswith(MACHINE) and _soon(str(began), str(ends_at), days, last, now):
            yield str(name), str(kind), str(what), str(ends_at)


def soon(store: Store, now: datetime) -> list[Ending]:
    """Per person or agent what stops soon, together in one notice."""
    found: dict[str, Ending] = {}
    with store.reading() as conn:
        for name, kind, what, ends_at in _rows(conn, now):
            had = found.get(name)
            names = dict.fromkeys((*(had.what if had else ()), what))
            found[name] = Ending(name, kind, tuple(names), had.ends_at if had else ends_at)
    return list(found.values())
