"""Where a vault item is, who sees it, and moving it (ADR 0012).

An item has a scope of its own (:func:`mvd.security.actions.item_scope`), so every check on
an item is on that scope: a grant on its folder covers it, and a grant can be for one item.

A move keeps who reaches the item (:mod:`mvd.core.moves`) and leaves the old address behind
as an **alias**: whoever asks for the old address gets the item at its new place, checked
there. An alias counts who still uses it, and goes only when somebody removes it. The
addresses in MVD's database are encrypted with the vault's key; rows are found by the keyed
mark of an item.

The vault and MVD's database are two files, so a move cannot commit in one step. First the
rights, the old address and the note that the item is on its way (``moving``) are committed;
then the item itself goes, in one transaction of the vault. Until that is done nobody reads or
writes it at either address, and whoever asks for it next finishes the move (:meth:`settle`).
So a move that is cut off anywhere never leaves a second copy, and never gives the item to
somebody the move keeps out.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.moves import Carried, carry, forget, left
from mvd.core.storage import Migration, utc_now
from mvd.security.actions import FOLDER_READ, ITEM_ACTIONS, folder_scope, item_scope
from mvd.security.bin import Bin, BinError
from mvd.security.reads import Reads
from mvd.security.vault import DuplicateEntry, FolderInUse, Vault, VaultError, VaultNotFound

log = logging.getLogger(__name__)

T = TypeVar("T")

LOOKS = 10  # how often a request looks again when items keep moving

MIGRATION = Migration(
    3,
    "old addresses of moved vault items",
    (
        # ``mark`` stands for the old address and ``now`` for the item it means. ``old`` and
        # ``place`` are the addresses themselves, encrypted (Vault.seal_place). ``moving``: the
        # item is not at its new place yet.
        """CREATE TABLE vault_alias (
            mark     TEXT PRIMARY KEY,
            old      BLOB NOT NULL,
            now      TEXT NOT NULL,
            place    BLOB NOT NULL,
            moved_at TEXT NOT NULL,
            moved_by TEXT NOT NULL,
            moving   INTEGER NOT NULL DEFAULT 0 CHECK (moving IN (0, 1))
        ) STRICT""",
        "CREATE INDEX vault_alias_now ON vault_alias (now)",
        # Who still used the old address, how often and when last.
        """CREATE TABLE vault_alias_use (
            mark      TEXT NOT NULL REFERENCES vault_alias(mark),
            principal TEXT NOT NULL REFERENCES principal(id),
            uses      INTEGER NOT NULL,
            last_at   TEXT NOT NULL,
            PRIMARY KEY (mark, principal)
        ) STRICT""",
        # How many moves were decided: whoever checked a right before the last one looks again.
        """CREATE TABLE vault_moves (
            one     INTEGER PRIMARY KEY CHECK (one = 1),
            decided INTEGER NOT NULL
        ) STRICT""",
        "INSERT INTO vault_moves (one, decided) VALUES (1, 0)",
    ),
)


@dataclass(frozen=True)
class Place:
    folder: str
    name: str
    mark: str
    # The mark of the old address it was asked by, when that is not where it is.
    alias: str | None = None
    # How many moves there had been when it was looked up.
    seen: int = 0

    @property
    def scope(self) -> str:
        return item_scope(self.folder, self.mark)

    @property
    def address(self) -> tuple[str, str]:
        return self.folder, self.name


class Moved(Exception):
    """An item moved between the check and the step: look again, at the rights too."""


class InBin(VaultNotFound):
    """The item was removed and is in the bin. Raised after the right to it was checked."""

    def __init__(self, who: Principal, place: Place) -> None:
        super().__init__("item")
        self.who = who
        self.place = place


class MoveError(ValueError):
    """A move that cannot be done; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Places:
    def __init__(self, core: Core, vault: Vault) -> None:
        self._core = core
        self.vault = vault
        self.bin = Bin(core, vault)

    # -- finding -----------------------------------------------------------

    def _here(self, folder: str, name: str) -> Place:
        return Place(folder, name, self.vault.item_mark(folder, name))

    def find(self, folder: str, name: str) -> Place:
        """Where the item asked for as ``folder``/``name`` is now. It says nothing about
        whether there is one, or whether it can be used now (:meth:`arrive`)."""
        asked = self._here(folder, name)
        self.settle()
        with self._core.store.reading() as conn:
            seen = self._decided(conn)
            row = conn.execute(
                "SELECT now, place FROM vault_alias WHERE mark = ?", (asked.mark,)
            ).fetchone()
        if row is None:
            return replace(asked, seen=seen)
        now = self._here(*self.vault.open_place(f"now:{asked.mark}", row[1]))
        if now.mark != row[0]:
            raise VaultError("an old address does not match its item")
        return replace(now, alias=asked.mark, seen=seen)

    @staticmethod
    def _decided(conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT decided FROM vault_moves").fetchone()[0])

    @staticmethod
    def _shut(conn: sqlite3.Connection, mark: str) -> bool:
        """Whether a move from or to this address, or a way back from the bin, is not done yet."""
        return Bin.state(conn, mark) == "back" or (
            conn.execute(
                "SELECT 1 FROM vault_alias WHERE moving = 1 AND (mark = ? OR now = ?)",
                (mark, mark),
            ).fetchone()
            is not None
        )

    def at(
        self,
        folder: str,
        name: str,
        step: Callable[[Place], T],
        refused: type[Exception],
        *,
        needs: bool = True,
    ) -> T:
        """Run ``step`` with the place of the item. The step checks the right on that place and
        then calls :meth:`arrive` inside its transaction. When a move was decided in between,
        everything starts again: the item can be elsewhere, or have come here with an exception
        for this caller. That goes for a refusal too (``refused``, a 403 when it has a status).
        ``needs``: the step uses the value, so asking for a removed item is noted."""
        for _ in range(LOOKS):
            place = self.find(folder, name)
            try:
                return step(place)
            except Moved:
                continue
            except InBin as exc:
                if needs:
                    self.bin.asked(exc.who, exc.place.mark)
                raise
            except refused as exc:
                if getattr(exc, "status_code", 403) != 403:
                    raise
                with self._core.store.reading() as conn:
                    if self._decided(conn) == place.seen:
                        raise
        raise VaultError("the item is on its way to another place")

    def arrive(self, who: Principal, place: Place) -> None:
        """Inside the transaction that reads or writes the item: no move was decided since the
        look-up, so place and right still hold, and an old address was used."""
        with self._core.store.unit() as conn:
            if self._decided(conn) != place.seen:
                raise Moved
            state = self.bin.state(conn, place.mark)
            if state is not None and state != "back":
                raise InBin(who, place)
            if self._shut(conn, place.mark):  # the look-up could not finish the move
                raise VaultError("the item is on its way to another place")
            if (
                place.alias is not None
                and conn.execute(
                    "SELECT 1 FROM vault_alias WHERE mark = ?", (place.alias,)
                ).fetchone()
                is None
            ):
                raise Moved  # the old address was just let go
            if place.alias is not None:
                conn.execute(
                    "INSERT INTO vault_alias_use (mark, principal, uses, last_at)"
                    " VALUES (?, ?, 1, ?) ON CONFLICT (mark, principal)"
                    " DO UPDATE SET uses = uses + 1, last_at = excluded.last_at",
                    (place.alias, who.id, utc_now()),
                )

    # -- seeing ------------------------------------------------------------

    def sees(self, who: Principal, folder: str, name: str, action: str = FOLDER_READ) -> bool:
        """Whether ``who`` may do ``action`` with this item, by its folder or by itself."""
        scope = item_scope(folder, self.vault.item_mark(folder, name))
        return self._core.permissions.allowed(who, action, scope)

    def items(self, who: Principal, folder: str) -> list[str]:
        """The item names in a folder that ``who`` may see; none for an unknown folder."""
        try:
            names = self.vault.names(folder)
        except VaultNotFound:
            return []
        may = self._core.permissions.answers(who)  # its rights once, not once per item
        scopes = ((n, item_scope(folder, self.vault.item_mark(folder, n))) for n in names)
        return [n for n, scope in scopes if may(FOLDER_READ, scope).mode is not None]

    def sees_folder(self, who: Principal, folder: str) -> bool:
        """A folder shows to whoever may see its names, or one item in it."""
        return self._core.permissions.allowed(who, FOLDER_READ, folder_scope(folder)) or bool(
            self.items(who, folder)
        )

    # -- moving ------------------------------------------------------------

    def move(
        self,
        source: Place,
        target: Place,
        *,
        by: Principal,
        keep_out: bool = False,
        accept: Collection[str] = (),
    ) -> Carried:
        """Decide a move, inside the caller's transaction. Once that is committed,
        :meth:`settle` moves the item itself."""
        vault = self.vault
        if source.mark == target.mark:
            raise MoveError("same_place", "the item is there already")
        if target.folder not in vault.folders():
            raise MoveError("no_such_folder", "there is no such folder: make it first")
        with self._core.store.unit() as conn:
            if self._shut(conn, source.mark) or self._shut(conn, target.mark):
                raise MoveError("still_moving", "an earlier move there is not done yet")
            if Bin.state(conn, source.mark) or source.name not in vault.names(source.folder):
                raise VaultNotFound("item")
            if Bin.state(conn, target.mark):
                raise MoveError("in_bin", "an item with that name is in the bin")
            used = conn.execute(
                "SELECT now FROM vault_alias WHERE mark = ?", (target.mark,)
            ).fetchone()
            if used is not None and used[0] != source.mark:
                raise MoveError(
                    "old_address", "that is the old address of another item, still in use"
                )
            if target.name in vault.names(target.folder):
                raise DuplicateEntry("the item exists")
            done = carry(
                self._core.permissions,
                source.scope,
                target.scope,
                ITEM_ACTIONS,
                by=by.actor,
                keep_out=keep_out,
                accept=accept,
            )
            # Back to where it came from: that address is no longer an old one.
            conn.execute("DELETE FROM vault_alias_use WHERE mark = ?", (target.mark,))
            conn.execute("DELETE FROM vault_alias WHERE mark = ?", (target.mark,))
            older = conn.execute(
                "SELECT mark FROM vault_alias WHERE now = ?", (source.mark,)
            ).fetchall()
            for (mark,) in older:
                conn.execute(
                    "UPDATE vault_alias SET now = ?, place = ? WHERE mark = ?",
                    (target.mark, vault.seal_place(f"now:{mark}", *target.address), mark),
                )
            conn.execute(
                "INSERT INTO vault_alias (mark, old, now, place, moved_at, moved_by, moving)"
                " VALUES (?, ?, ?, ?, ?, ?, 1)",
                (
                    source.mark,
                    vault.seal_place(f"old:{source.mark}", *source.address),
                    target.mark,
                    vault.seal_place(f"now:{source.mark}", *target.address),
                    utc_now(),
                    by.actor,
                ),
            )
            conn.execute("UPDATE vault_moves SET decided = decided + 1")
            Reads(self._core).renamed(source.mark, target.mark)
        return done

    def moves(self) -> tuple[int, set[str]]:
        """How many moves were decided, and the marks at both ends of those not done yet."""
        with self._core.store.reading() as conn:
            rows = conn.execute("SELECT mark, now FROM vault_alias WHERE moving = 1").fetchall()
            return self._decided(conn), {str(mark) for row in rows for mark in row}

    def arrived(self, place: Place) -> bool:
        """Whether the item is really there: False while its move is not done."""
        with self._core.store.reading() as conn:
            return not self._shut(conn, place.mark)

    def settle(self) -> None:
        """Finish the moves that were decided but whose item is still at its old address.
        What cannot be done now stays noted, and its item stays shut."""
        with self._core.store.reading() as conn:
            marks = conn.execute("SELECT mark FROM vault_alias WHERE moving = 1").fetchall()
        for (mark,) in marks:
            try:
                self._finish(mark)
            except (VaultError, DuplicateEntry, OSError, sqlite3.Error) as exc:
                log.warning(
                    "a moved vault item is not at its new place yet (%s): %s",
                    mark,
                    type(exc).__name__,
                )
        self.bin.settle()

    def _finish(self, mark: str) -> None:
        with self._core.store.unit() as conn:
            row = conn.execute(
                "SELECT old, place FROM vault_alias WHERE mark = ? AND moving = 1", (mark,)
            ).fetchone()
            if row is None:
                return
            old = self.vault.open_place(f"old:{mark}", row[0])
            new = self.vault.open_place(f"now:{mark}", row[1])
            try:
                self.vault.move(old, new)
            except VaultNotFound:
                log.warning("a vault item was gone before its move was done (%s)", mark)
            conn.execute("UPDATE vault_alias SET moving = 0 WHERE mark = ?", (mark,))
            left(self._core.permissions, item_scope(old[0], mark))

    # -- removing ----------------------------------------------------------

    def remove(self, who: Principal, place: Place) -> str:
        """Put an item in the bin, inside the caller's transaction and after :meth:`arrive`;
        :meth:`settle` takes the value there. Returns its id in the bin."""
        if place.alias is not None:
            raise BinError("by_old_address", "that is an old address: remove it where it is now")
        return self.bin.put_in(place.folder, place.name, who)

    def remove_folder(self, folder: str) -> None:
        """Take an empty folder away, inside the caller's transaction, so that no move to it
        can be decided at the same time."""
        with self._core.store.unit() as conn:
            if conn.execute("SELECT 1 FROM vault_alias WHERE moving = 1").fetchone():
                raise BinError("still_moving", "a move in the vault is not done yet")
            try:
                self.vault.remove_folder(folder)
            except FolderInUse as exc:
                raise BinError("folder_not_empty", str(exc)) from None

    # -- old addresses -------------------------------------------------------

    def aliases(self) -> list[dict[str, Any]]:
        """Every old address with where the item is now and who still used it."""
        with self._core.store.reading() as conn:
            rows = conn.execute(
                "SELECT mark, old, place, moved_at FROM vault_alias ORDER BY moved_at, mark"
            ).fetchall()
            uses = conn.execute(
                "SELECT mark, principal, uses, last_at FROM vault_alias_use"
                " ORDER BY last_at DESC, principal"
            ).fetchall()
        found = []
        for mark, old, place, moved_at in rows:
            was = self.vault.open_place(f"old:{mark}", old)
            now = self.vault.open_place(f"now:{mark}", place)
            found.append(
                {
                    "id": mark,
                    "folder": was[0],
                    "name": was[1],
                    "now": {"folder": now[0], "name": now[1]},
                    "moved_at": moved_at,
                    "used": [
                        {"principal": p, "uses": n, "last_at": at}
                        for m, p, n, at in uses
                        if m == mark
                    ],
                }
            )
        return found

    def remove_alias(self, mark: str, scope: str) -> None:
        """End an old address; ``scope`` is the one the item had there. Nothing of the item
        stays behind on it, so whatever is put there later starts afresh."""
        with self._core.store.unit() as conn:
            if self._shut(conn, mark):
                raise VaultError("the item is on its way to another place")
            forget(self._core.permissions, scope)
            conn.execute("DELETE FROM vault_alias_use WHERE mark = ?", (mark,))
            if not conn.execute("DELETE FROM vault_alias WHERE mark = ?", (mark,)).rowcount:
                raise VaultNotFound("alias")
