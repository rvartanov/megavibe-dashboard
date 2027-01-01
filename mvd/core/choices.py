"""What a connection of an AI was given to see besides MVD itself (ADR 0027 decisions 32 to 34).

A connection is a key, a secret address or the sign-in of an app; :attr:`Principal.token` is its
id. A choice names places, such as ``module:modulea`` or ``module:modulea/usage_read``. It only
makes narrower: what is chosen still takes the right, and what is not chosen is not there at all.
Nothing is chosen until a person does so, so something new is off for every connection there is.
A key that takes the place of another has the same choice.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from mvd.core.storage import Store, utc_now

MAX_PLACES = 50

TABLES = (
    """CREATE TABLE connection_choice (
        connection TEXT NOT NULL,
        place      TEXT NOT NULL,
        chosen_at  TEXT NOT NULL,
        PRIMARY KEY (connection, place)
    ) STRICT, WITHOUT ROWID""",
)


def of(store: Store, connection: str | None) -> frozenset[str]:
    """The places a connection was given; none for a caller without one."""
    if connection is None:
        return frozenset()
    with store.reading() as conn:
        rows = conn.execute(
            "SELECT place FROM connection_choice WHERE connection = ?", (connection,)
        ).fetchall()
    return frozenset(str(r[0]) for r in rows)


def chosen(places: frozenset[str], scope: str) -> bool:
    """Whether ``scope`` is one of these places or lies in one."""
    return any(scope == p or scope.startswith(p + "/") for p in places)


def put(conn: sqlite3.Connection, connection: str, places: Iterable[str]) -> None:
    """Exactly these from now on, at the next call already."""
    wanted = set(places)
    if len(wanted) > MAX_PLACES:
        raise ValueError(f"a connection has at most {MAX_PLACES} chosen places")
    conn.execute("DELETE FROM connection_choice WHERE connection = ?", (connection,))
    conn.executemany(
        "INSERT INTO connection_choice (connection, place, chosen_at) VALUES (?, ?, ?)",
        [(connection, place, utc_now()) for place in sorted(wanted)],
    )


def hand_on(conn: sqlite3.Connection, old: str, new: str) -> None:
    """``new`` takes the place of ``old``, which can work for a while longer."""
    conn.execute(
        "INSERT INTO connection_choice (connection, place, chosen_at)"
        " SELECT ?, place, chosen_at FROM connection_choice WHERE connection = ?",
        (new, old),
    )


def forget(conn: sqlite3.Connection, place: str) -> None:
    """``place`` and everything in it is gone: no connection has it any more."""
    conn.execute(
        "DELETE FROM connection_choice WHERE place = ? OR substr(place, 1, ?) = ?",
        (place, len(place) + 1, place + "/"),
    )
