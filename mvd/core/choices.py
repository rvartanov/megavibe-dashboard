"""What a connection of an AI was given to see (ADR 0027 decisions 32 to 34).

A connection is a key, a secret address or the sign-in of an app; :attr:`Principal.token` is its
id. A choice names places. It only makes narrower: what is chosen still takes the right, and what
is not chosen is not there at all. A key that takes the place of another has the same choice.

Two choices stand side by side, and each is made by whoever may:

- modules (``module:modulea``, ``module:modulea/usage_read``). None is there until a person
  chooses it, so a new one is off for every connection there is.
- MVD's own parts (``part:tasks``, one tool as ``part:tasks/task_get``), and the services and
  roles it may get a proof for (``service:servicea``, ``role:rolea``). A connection without this
  choice has all its rights give, as before. With it (:data:`OWN` is stored along, so a choice of
  nothing is one too) it is **narrowed**: :attr:`Principal.chosen` is set wherever it signs in,
  every check of a right asks it (:func:`admits`), and it works only over MCP.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable

from mvd.core.storage import Store, utc_now

MAX_PLACES = 50  # of modules
MAX_OWN = 200  # of MVD's own
MODULE = "module:"
OWN = "mvd"
USE = "core.service.use"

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


def modules_of(store: Store, connection: str | None) -> frozenset[str]:
    """The modules, or parts of them, a connection was given."""
    return frozenset(p for p in of(store, connection) if p.startswith(MODULE))


def own_of(store: Store, connection: str | None) -> frozenset[str] | None:
    """What it was given of MVD's own; None when nobody chose, so it has everything."""
    own = frozenset(p for p in of(store, connection) if not p.startswith(MODULE))
    return own - {OWN} if own else None


def narrowed(conn: sqlite3.Connection, connection: str) -> frozenset[str] | None:
    """Every place of a connection whose reach in MVD itself was chosen; None for another."""
    places = frozenset(
        str(r[0])
        for r in conn.execute(
            "SELECT place FROM connection_choice WHERE connection = ?", (connection,)
        )
    )
    return places if any(not p.startswith(MODULE) for p in places) else None


def whole(places: frozenset[str], action: str) -> bool:
    """Whether the whole part of MVD that ``action`` belongs to is chosen."""
    return f"part:{action.partition('.')[0]}" in places


def admits(
    places: frozenset[str],
    action: str,
    scope: str | None,
    *,
    changing: Collection[str] | None = None,
) -> bool:
    """Whether a narrowed connection may ask for ``action`` there at all. Whether one tool of a
    part is chosen is for the MCP server, which knows the tool; this keeps the tools that are
    chosen from reaching into another part. ``changing``, for an action that changes something:
    the tools that do; one that only reads does not open it for a tool of another part (a file
    on a task, say). A module has its own check at every call."""
    if action == USE:
        return scope is not None and scope in places
    return _touches(places, action, changing)


def names(places: frozenset[str], action: str, *, changing: Collection[str] | None = None) -> bool:
    """:func:`admits` on some object."""
    if action == USE:
        return any(p.startswith(("service:", "role:")) for p in places)
    return _touches(places, action, changing)


def _touches(places: frozenset[str], action: str, changing: Collection[str] | None) -> bool:
    part = action.partition(".")[0]
    if part == "modules":
        return any(p.startswith(MODULE) for p in places)
    return f"part:{part}" in places or any(
        p.startswith(f"part:{part}/") and (changing is None or p in changing) for p in places
    )


def common(one: frozenset[str] | None, other: frozenset[str] | None) -> frozenset[str] | None:
    """What lies in both choices."""
    if one is None or other is None:
        return other if one is None else one
    return frozenset({p for p in one if chosen(other, p)} | {p for p in other if chosen(one, p)})


def put_modules(conn: sqlite3.Connection, connection: str, places: Iterable[str]) -> None:
    """Exactly these modules from now on, at the next call already."""
    wanted = set(places)
    if len(wanted) > MAX_PLACES:
        raise ValueError(f"a connection has at most {MAX_PLACES} chosen places")
    if not all(p.startswith(MODULE) for p in wanted):
        raise ValueError("only modules are chosen here")
    conn.execute(
        "DELETE FROM connection_choice WHERE connection = ? AND substr(place, 1, ?) = ?",
        (connection, len(MODULE), MODULE),
    )
    _add(conn, connection, wanted)


def put_own(conn: sqlite3.Connection, connection: str, places: Iterable[str] | None) -> None:
    """Exactly these parts of MVD itself from now on; None: everything again."""
    wanted = set() if places is None else {*places, OWN}
    if len(wanted) > MAX_OWN + 1:
        raise ValueError(f"a connection has at most {MAX_OWN} chosen places")
    if any(p.startswith(MODULE) for p in wanted):
        raise ValueError("a module is not chosen here")
    conn.execute(
        "DELETE FROM connection_choice WHERE connection = ? AND substr(place, 1, ?) <> ?",
        (connection, len(MODULE), MODULE),
    )
    _add(conn, connection, wanted)


def _add(conn: sqlite3.Connection, connection: str, wanted: set[str]) -> None:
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
