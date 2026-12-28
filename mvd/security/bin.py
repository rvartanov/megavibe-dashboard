"""The bin of the vault: a removed item waits there, and comes back or is erased (#328).

A removed item leaves its address: the vault keeps it in a hidden folder
(:data:`mvd.security.vault.BIN_FOLDER`) under a random id, so no road to a value leads there.
MVD's database keeps where it was, encrypted with the vault's key. The rights on the item stay
as they were on its old scope, so whoever could see its name still sees it in the bin, and a
restore gives it back with the access it had. Nothing else can come at that address meanwhile:
it would fall under those rights. Erasing ends the rights, the old addresses and the value.

As with a move (:mod:`mvd.security.places`) the vault and the database are two files. The step
is decided in the database first (``state``) and then done in the vault; whoever comes next
finishes a step that was cut off (:meth:`Bin.settle`).
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.moves import forget
from mvd.core.storage import Migration, utc_now
from mvd.security.actions import SECRET_ERASE, SECRET_REMOVE, item_scope
from mvd.security.reads import Reads
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import BIN_FOLDER, DuplicateEntry, Vault, VaultError, VaultNotFound

log = logging.getLogger(__name__)

BIN_DAYS = "security.vault.bin_days"
DEFAULT_BIN_DAYS = 30
ASKED = "security.vault.removed_asked"
SETTLED = "security.vault.removed_settled"
TELL_AGAIN = timedelta(hours=24)  # the same caller asking for the same item

MIGRATION = Migration(
    4,
    "the bin of the vault",
    (
        # ``mark`` stands for the address the item had, ``place`` is that address, encrypted
        # (Vault.seal_place). ``state``: on its way in, in the bin, on its way back, or being
        # erased.
        """CREATE TABLE vault_bin (
            id         TEXT PRIMARY KEY,
            mark       TEXT NOT NULL UNIQUE,
            place      BLOB NOT NULL,
            state      TEXT NOT NULL CHECK (state IN ('going', 'in', 'back', 'erasing')),
            removed_at TEXT NOT NULL,
            removed_by TEXT NOT NULL
        ) STRICT""",
        # Who still asked for it since.
        """CREATE TABLE vault_bin_ask (
            id        TEXT NOT NULL REFERENCES vault_bin(id),
            principal TEXT NOT NULL REFERENCES principal(id),
            asks      INTEGER NOT NULL,
            last_at   TEXT NOT NULL,
            told_at   TEXT NOT NULL,
            PRIMARY KEY (id, principal)
        ) STRICT""",
    ),
)


class BinError(ValueError):
    """A step that cannot be done; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Binned:
    id: str
    folder: str
    name: str
    mark: str
    removed_at: str
    removed_by: str

    @property
    def scope(self) -> str:
        return item_scope(self.folder, self.mark)


class Bin:
    def __init__(self, core: Core, vault: Vault) -> None:
        self._core = core
        self._vault = vault

    # -- looking -----------------------------------------------------------

    @staticmethod
    def state(conn: sqlite3.Connection, mark: str) -> str | None:
        """How the item that was at this address stands in the bin; None when it is not."""
        row = conn.execute("SELECT state FROM vault_bin WHERE mark = ?", (mark,)).fetchone()
        return None if row is None else str(row[0])

    def known(self, mark: str) -> bool:
        with self._core.store.reading() as conn:
            return self.state(conn, mark) is not None

    def _one(self, row: Any) -> Binned:
        item, mark, place, removed_at, removed_by = row
        folder, name = self._vault.open_place(f"bin:{item}", place)
        if self._vault.item_mark(folder, name) != mark:
            raise VaultError("an item in the bin does not match its address")
        return Binned(item, folder, name, mark, removed_at, removed_by)

    def all(self) -> list[Binned]:
        """What is in the bin, the last removed first."""
        with self._core.store.reading() as conn:
            rows = conn.execute(
                "SELECT id, mark, place, removed_at, removed_by FROM vault_bin"
                " WHERE state IN ('going', 'in') ORDER BY removed_at DESC, id"
            ).fetchall()
        return [self._one(r) for r in rows]

    def get(self, item: str) -> Binned:
        with self._core.store.reading() as conn:
            row = conn.execute(
                "SELECT id, mark, place, removed_at, removed_by FROM vault_bin"
                " WHERE id = ? AND state IN ('going', 'in')",
                (item,),
            ).fetchone()
        if row is None:
            raise VaultNotFound("item")
        return self._one(row)

    def asks(self) -> dict[str, list[dict[str, Any]]]:
        """Per item in the bin who still asked for it, the last one first."""
        found: dict[str, list[dict[str, Any]]] = {}
        with self._core.store.reading() as conn:
            for item, principal, asks, last_at in conn.execute(
                "SELECT id, principal, asks, last_at FROM vault_bin_ask"
                " ORDER BY last_at DESC, principal"
            ):
                found.setdefault(item, []).append(
                    {"principal": principal, "asks": asks, "last_at": last_at}
                )
        return found

    def days(self) -> int:
        value = self._core.settings.value(BIN_DAYS)
        return value if isinstance(value, int) else DEFAULT_BIN_DAYS

    def erase_at(self, one: Binned) -> datetime:
        return datetime.fromisoformat(one.removed_at) + timedelta(days=self.days())

    # -- the steps ---------------------------------------------------------
    # Each decides inside the caller's transaction; :meth:`settle` does the rest after it.

    def put_in(self, folder: str, name: str, by: Principal) -> str:
        """Remove an item: the caller made sure that nothing moves there."""
        if name not in self._vault.names(folder):
            raise VaultNotFound("item")
        item = secrets.token_hex(12)
        with self._core.store.unit() as conn:
            conn.execute(
                "INSERT INTO vault_bin (id, mark, place, state, removed_at, removed_by)"
                " VALUES (?, ?, ?, 'going', ?, ?)",
                (
                    item,
                    self._vault.item_mark(folder, name),
                    self._vault.seal_place(f"bin:{item}", folder, name),
                    utc_now(),
                    by.id,
                ),
            )
            self._decide(conn)
        return item

    def give_back(self, item: str) -> None:
        self._turn(item, "back")

    def erase(self, item: str) -> None:
        self._turn(item, "erasing")

    def _turn(self, item: str, state: str) -> None:
        with self._core.store.unit() as conn:
            # An item still on its way in is not in the hidden folder yet.
            if not conn.execute(
                "UPDATE vault_bin SET state = ? WHERE id = ? AND state = 'in'", (state, item)
            ).rowcount:
                raise VaultNotFound("item")
            self._decide(conn)

    @staticmethod
    def _decide(conn: sqlite3.Connection) -> None:
        """Whoever checked a right before this looks again (Places.arrive)."""
        conn.execute("UPDATE vault_moves SET decided = decided + 1")

    def settle(self) -> None:
        """Do in the vault what was decided, and tell who waited for it. What cannot be done
        now stays noted, and until then nobody reads or writes the item."""
        with self._core.store.reading() as conn:
            items = conn.execute("SELECT id FROM vault_bin WHERE state != 'in'").fetchall()
        for (item,) in items:
            try:
                done = self._finish(item)
            except (VaultError, VaultNotFound, DuplicateEntry, OSError, sqlite3.Error) as exc:
                log.warning(
                    "a step for the bin of the vault is not done yet (%s): %s",
                    item,
                    type(exc).__name__,
                )
            else:
                if done is not None:
                    self._answered(*done)

    def _finish(self, item: str) -> tuple[str, list[str]] | None:
        """One step. When the item left the bin: how, and who had asked for it."""
        with self._core.store.unit() as conn:
            row = conn.execute(
                "SELECT id, mark, place, removed_at, removed_by, state FROM vault_bin"
                " WHERE id = ? AND state != 'in'",
                (item,),
            ).fetchone()
            if row is None:
                return None
            one, state = self._one(row[:5]), row[5]
            here, there = (one.folder, one.name), (BIN_FOLDER, item)
            how = "erased"
            try:
                if state == "going":
                    self._vault.ensure_folder(BIN_FOLDER)
                    self._vault.move(here, there)
                    conn.execute("UPDATE vault_bin SET state = 'in' WHERE id = ?", (item,))
                    return None
                if state == "back":
                    self._vault.ensure_folder(one.folder)  # it may have been removed since
                    self._vault.move(there, here)
                    how = "restored"
            except VaultNotFound:
                # In neither place: the vault file is from another moment than the database.
                log.error("the value of a removed vault item is gone (%s)", item)
                target = f"{one.scope} bin={item} value is gone"
                self._core.audit.append("system:mvd", SECRET_REMOVE, target, "failed")
            if how == "erased":
                # At its address too, for a vault file from before the removal: nothing else
                # can be there while this row stands.
                for place in (there, here):
                    with suppress(VaultNotFound):
                        self._vault.remove(*place)
                self._forget(conn, one)
            askers = self._askers(conn, item)
            conn.execute("DELETE FROM vault_bin_ask WHERE id = ?", (item,))
            conn.execute("DELETE FROM vault_bin WHERE id = ?", (item,))
            self._decide(conn)
            return how, askers

    def _forget(self, conn: sqlite3.Connection, one: Binned) -> None:
        """Nothing of an erased item stays on its address or on its old ones, so whatever is
        put there later starts afresh. That it was read still counts, as of something gone."""
        Reads(self._core).renamed(one.mark, f"gone:{secrets.token_hex(8)}")
        forget(self._core.permissions, one.scope)
        for mark, old in conn.execute(
            "SELECT mark, old FROM vault_alias WHERE now = ?", (one.mark,)
        ).fetchall():
            folder, _ = self._vault.open_place(f"old:{mark}", old)
            forget(self._core.permissions, item_scope(folder, mark))
            conn.execute("DELETE FROM vault_alias_use WHERE mark = ?", (mark,))
            conn.execute("DELETE FROM vault_alias WHERE mark = ?", (mark,))

    # -- somebody still needs it ---------------------------------------------

    def asked(self, who: Principal, mark: str) -> None:
        """Somebody with the right to it asked for a removed item: note it, and say so once a
        day per caller and item, so a mistake shows at once. Outside the refused request's
        transaction; a fault here never changes the answer."""
        try:
            with self._core.store.unit() as conn:
                row = conn.execute(
                    "SELECT id, mark, place, removed_at, removed_by FROM vault_bin WHERE mark = ?",
                    (mark,),
                ).fetchone()
                if row is None:
                    return
                one, now = self._one(row), utc_now()
                told = conn.execute(
                    "SELECT told_at FROM vault_bin_ask WHERE id = ? AND principal = ?",
                    (one.id, who.id),
                ).fetchone()
                # A person who looked sees it on the page; a program would go on failing.
                tell = who.kind is not Kind.PERSON and (
                    told is None
                    or datetime.fromisoformat(now) - datetime.fromisoformat(told[0]) >= TELL_AGAIN
                )
                conn.execute(
                    "INSERT INTO vault_bin_ask (id, principal, asks, last_at, told_at)"
                    " VALUES (?, ?, 1, ?, ?) ON CONFLICT (id, principal) DO UPDATE SET"
                    " asks = asks + 1, last_at = excluded.last_at,"
                    " told_at = CASE WHEN ? THEN excluded.told_at ELSE told_at END",
                    (one.id, who.id, now, now, tell),
                )
                if tell:
                    self._core.events.publish(
                        ASKED,
                        who.actor,
                        {"principal": f"{who.kind.value}:{who.name}", "folder": one.folder},
                    )
        except Exception:
            log.exception("could not note that a removed vault item was asked for")

    @staticmethod
    def _askers(conn: sqlite3.Connection, item: str) -> list[str]:
        """Who asked for this item and for no other that is still in the bin."""
        rows = conn.execute(
            "SELECT principal FROM vault_bin_ask WHERE id = ? AND principal NOT IN"
            " (SELECT principal FROM vault_bin_ask WHERE id != ?)",
            (item, item),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def _answered(self, how: str, askers: list[str]) -> None:
        for key in askers:
            found = self._core.identities.get(key)
            if found is not None:
                data = {"principal": f"{found.kind.value}:{found.name}", "how": how}
                self._core.events.publish(SETTLED, "system:mvd", data)

    def at_its_address(self, one: Binned) -> bool:
        try:
            return one.name in self._vault.names(one.folder)
        except VaultNotFound:
            return False

    def strays(self) -> int:
        """Values in the hidden folder that nothing here knows: the vault file and the database
        are from different moments."""
        try:
            held = set(self._vault.names(BIN_FOLDER))
        except VaultNotFound:
            return 0
        with self._core.store.reading() as conn:
            held -= {str(r[0]) for r in conn.execute("SELECT id FROM vault_bin")}
        # Looked at twice: one can have been erased in between.
        return len(held & set(self._vault.names(BIN_FOLDER))) if held else 0


def tidy(core: Core, settings: Settings | None = None) -> int:
    """The round of the server, hourly: what is in the bin longer than the set number of days
    is erased, and so are earlier values past their time. Returns how many
    items."""
    try:
        vault = Service(settings).vault()
    except NotConfigured:
        return 0
    held = Bin(core, vault)
    held.settle()
    gone = 0
    for one in held.all():
        if held.erase_at(one) > datetime.now(UTC):
            continue
        if held.at_its_address(one):
            # The vault file is from another moment than the database: a person decides.
            log.warning("a removed vault item is at its old address, not erased (%s)", one.id)
            continue
        with suppress(VaultNotFound):  # restored or erased just now
            with core.store.atomic():
                held.erase(one.id)
                target = f"{one.scope} bin={one.id} after {held.days()} days"
                core.audit.append("system:mvd", SECRET_ERASE, target, "ok")
            gone += 1
    if gone:
        held.settle()
    try:
        if old := vault.forget_versions():
            target = f"{old} earlier values past their time"
            core.audit.append("system:mvd", SECRET_ERASE, target, "ok")
    except (VaultError, OSError, sqlite3.Error) as exc:
        log.warning("earlier values are not erased now: %s", type(exc).__name__)
    try:
        if strays := held.strays():
            log.warning("%d removed vault items are not known in the database", strays)
    except VaultError as exc:
        log.warning("the bin of the vault cannot be compared: %s", type(exc).__name__)
    return gone
