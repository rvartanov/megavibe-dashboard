"""The tables of the drop boxes (ADR 0020 section F). Who may do what is checked in
:mod:`mvd.files`; the files themselves are core's, with ``delivery`` as their host kind."""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from mvd.core.identity import GROUPS_LEFT, Principal
from mvd.core.storage import Migration, Schema, Store, utc_now

BOX_NAME = re.compile(r"[a-z0-9_-]{1,40}")
MAX_BOXES = 50
MAX_TITLE, MAX_ABOUT, MAX_NOTE = 100, 500, 1000
MAX_RECEIVERS = 20
SHOWN = 200  # deliveries in one answer, those that still hold files first

SCHEMA = Schema(
    "files",
    (
        Migration(
            1,
            "drop boxes",
            (
                """CREATE TABLE dropbox (
                    name       TEXT PRIMARY KEY,
                    title      TEXT NOT NULL,
                    about      TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL REFERENCES principal(id),
                    closed_at  TEXT
                ) STRICT""",
                # Who is told of a delivery. It gives no right: reading is a grant.
                """CREATE TABLE dropbox_receiver (
                    box  TEXT NOT NULL REFERENCES dropbox(name),
                    kind TEXT NOT NULL CHECK (kind IN ('principal', 'role', 'group')),
                    ref  TEXT NOT NULL,
                    PRIMARY KEY (box, kind, ref)
                ) STRICT, WITHOUT ROWID""",
                """CREATE TABLE dropbox_delivery (
                    id         TEXT PRIMARY KEY,
                    box        TEXT NOT NULL REFERENCES dropbox(name),
                    sender     TEXT NOT NULL REFERENCES principal(id),
                    note       TEXT NOT NULL,
                    files      INTEGER NOT NULL CHECK (files > 0),
                    size       INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    fetched_at TEXT,
                    emptied_at TEXT
                ) STRICT""",
                "CREATE INDEX dropbox_delivery_by_box ON dropbox_delivery (box, created_at)",
                """CREATE TABLE dropbox_fetch (
                    delivery TEXT NOT NULL REFERENCES dropbox_delivery(id),
                    file     TEXT NOT NULL,
                    at       TEXT NOT NULL,
                    PRIMARY KEY (delivery, file)
                ) STRICT, WITHOUT ROWID""",
            ),
        ),
        Migration(
            2,
            "no receivers that are a group",
            (
                """CREATE TABLE dropbox_receiver_new (
                    box  TEXT NOT NULL REFERENCES dropbox(name),
                    kind TEXT NOT NULL CHECK (kind IN ('principal', 'role')),
                    ref  TEXT NOT NULL,
                    PRIMARY KEY (box, kind, ref)
                ) STRICT, WITHOUT ROWID""",
                "INSERT INTO dropbox_receiver_new SELECT box, kind, ref FROM dropbox_receiver",
                "DROP TABLE dropbox_receiver",
                "ALTER TABLE dropbox_receiver_new RENAME TO dropbox_receiver",
            ),
            without=(("dropbox_receiver", "kind = 'group'"),),
            way_out=GROUPS_LEFT,
        ),
    ),
)


class BoxError(ValueError):
    """The request does not fit."""


class BoxNotFound(LookupError):
    """No such box, or none the caller may know of."""


class BoxConflict(Exception):
    """The box is closed, or the name is taken."""


@dataclass(frozen=True)
class Box:
    name: str
    title: str
    about: str
    closed: bool

    @property
    def scope(self) -> str:
        return f"dropbox:{self.name}"


@dataclass(frozen=True)
class Delivery:
    id: str
    box: str
    sender: str
    note: str
    files: int
    size: int
    created_at: str
    fetched_at: str | None
    emptied_at: str | None

    def receipt(self) -> dict[str, Any]:
        """All that a sender sees of it."""
        return {
            "id": self.id,
            "created_at": self.created_at,
            "files": self.files,
            "size": self.size,
            "fetched_at": self.fetched_at,
        }


def clean(value: object, what: str, limit: int, *, empty: bool = False) -> str:
    text = value.strip() if isinstance(value, str) else None
    if text is None or len(text) > limit or (not text and not empty):
        raise BoxError(f"{what} is a text of at most {limit} characters")
    return text


def check_name(value: object) -> str:
    if not isinstance(value, str) or not BOX_NAME.fullmatch(value):
        raise BoxError("a box name is 1 to 40 lower-case letters, digits, - or _")
    return value


_BOX = "SELECT name, title, about, closed_at IS NOT NULL FROM dropbox"
_DELIVERY = (
    "SELECT id, box, sender, note, files, size, created_at, fetched_at, emptied_at"
    " FROM dropbox_delivery"
)


def _box(row: Sequence[Any]) -> Box:
    return Box(str(row[0]), str(row[1]), str(row[2]), bool(row[3]))


class Boxes:
    def __init__(self, store: Store) -> None:
        self._store = store

    # -- boxes ------------------------------------------------------------

    def all(self) -> list[Box]:
        with self._store.reading() as conn:
            return [_box(r) for r in conn.execute(_BOX + " ORDER BY title, name").fetchall()]

    def get(self, name: object) -> Box:
        with self._store.reading() as conn:
            row = conn.execute(_BOX + " WHERE name = ?", (str(name),)).fetchone()
        if row is None:
            raise BoxNotFound("no such drop box")
        return _box(row)

    def add(
        self,
        who: Principal,
        name: str,
        title: str,
        about: str,
        receivers: Iterable[tuple[str, str]],
    ) -> Box:
        with self._store.unit() as conn:
            (count,) = conn.execute("SELECT COUNT(*) FROM dropbox").fetchone()
            if count >= MAX_BOXES:
                raise BoxError(f"there are at most {MAX_BOXES} drop boxes")
            try:
                conn.execute(
                    "INSERT INTO dropbox (name, title, about, created_at, created_by)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (name, title, about, utc_now(), who.id),
                )
            except sqlite3.IntegrityError:
                raise BoxConflict("there is a drop box with this name") from None
            self._receivers(conn, name, receivers)
            return self.get(name)

    def change(
        self,
        name: str,
        *,
        title: str | None = None,
        about: str | None = None,
        closed: bool | None = None,
        receivers: Iterable[tuple[str, str]] | None = None,
    ) -> Box:
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE dropbox SET title = COALESCE(?, title), about = COALESCE(?, about)"
                " WHERE name = ?",
                (title, about, name),
            )
            if closed is not None:
                conn.execute(
                    "UPDATE dropbox SET closed_at = ? WHERE name = ?",
                    (utc_now() if closed else None, name),
                )
            if receivers is not None:
                conn.execute("DELETE FROM dropbox_receiver WHERE box = ?", (name,))
                self._receivers(conn, name, receivers)
            return self.get(name)

    @staticmethod
    def _receivers(
        conn: sqlite3.Connection, name: str, receivers: Iterable[tuple[str, str]]
    ) -> None:
        conn.executemany(
            "INSERT INTO dropbox_receiver (box, kind, ref) VALUES (?, ?, ?)",
            [(name, kind, ref) for kind, ref in receivers],
        )

    def receivers(self, name: str) -> list[tuple[str, str]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kind, ref FROM dropbox_receiver WHERE box = ? ORDER BY kind, ref", (name,)
            ).fetchall()
        return [(str(r[0]), str(r[1])) for r in rows]

    # -- deliveries -------------------------------------------------------

    def deliver(self, who: Principal, box: Box, note: str, files: int) -> str:
        """A new delivery, still without its size: the files are attached to its id next."""
        delivery_id = "dl_" + secrets.token_hex(12)
        with self._store.unit() as conn:
            if self.get(box.name).closed:
                raise BoxConflict("this drop box is closed")
            conn.execute(
                "INSERT INTO dropbox_delivery (id, box, sender, note, files, size, created_at)"
                " VALUES (?, ?, ?, ?, ?, 0, ?)",
                (delivery_id, box.name, who.id, note, files, utc_now()),
            )
        return delivery_id

    def weigh(self, delivery_id: str, size: int) -> Delivery:
        with self._store.unit() as conn:
            conn.execute("UPDATE dropbox_delivery SET size = ? WHERE id = ?", (size, delivery_id))
            return self.delivery(delivery_id)

    def delivery(self, delivery_id: str) -> Delivery:
        with self._store.reading() as conn:
            row = conn.execute(_DELIVERY + " WHERE id = ?", (delivery_id,)).fetchone()
        if row is None:
            raise BoxNotFound("no such delivery")
        return Delivery(*row)

    def deliveries(self, box: str, sender: str | None = None) -> list[Delivery]:
        """The newest first, but those that still hold files before the emptied ones."""
        with self._store.reading() as conn:
            rows = conn.execute(
                _DELIVERY + " WHERE box = ? AND (? IS NULL OR sender = ?)"
                " ORDER BY emptied_at IS NOT NULL, created_at DESC, rowid DESC LIMIT ?",
                (box, sender, sender, SHOWN),
            ).fetchall()
        return [Delivery(*r) for r in rows]

    def holding(self) -> list[Delivery]:
        """Every delivery that was not emptied, the oldest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                _DELIVERY + " WHERE emptied_at IS NULL ORDER BY created_at"
            ).fetchall()
        return [Delivery(*r) for r in rows]

    def fetched(self, delivery_id: str, file_id: str | None, there: set[str]) -> None:
        """Note that a file was fetched. The delivery counts as fetched once every file that
        is still ``there`` was."""
        now = utc_now()
        with self._store.unit() as conn:
            if file_id is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO dropbox_fetch (delivery, file, at) VALUES (?, ?, ?)",
                    (delivery_id, file_id, now),
                )
            rows = conn.execute(
                "SELECT file FROM dropbox_fetch WHERE delivery = ?", (delivery_id,)
            ).fetchall()
            if there <= {str(r[0]) for r in rows}:
                conn.execute(
                    "UPDATE dropbox_delivery SET fetched_at = ?"
                    " WHERE id = ? AND fetched_at IS NULL",
                    (now, delivery_id),
                )

    def empty(self, delivery_id: str) -> None:
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE dropbox_delivery SET emptied_at = ?, note = '' WHERE id = ?",
                (utc_now(), delivery_id),
            )
