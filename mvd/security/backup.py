"""Check that a copy of the vault opens with a key and that every item decrypts.

The copy is opened read only (:func:`mvd.core.backup.open_copy`). Every folder name, item
name and value is decrypted in memory and dropped again, and every token row's seal is
checked. Only counts leave this module, never a name or a value.
"""

from __future__ import annotations

import hmac
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mvd.core.backup import CopyError, open_copy
from mvd.security.service import read_key
from mvd.security.vault import (
    DDL,
    DETAILED,
    DETAILS_DDL,
    EARLIER,
    MARKER,
    SCHEMAS,
    VERSIONED,
    VERSIONS_DDL,
    Earlier,
    Vault,
    VaultError,
    version_id,
    version_scope,
)


@dataclass(frozen=True)
class VaultReport:
    """How many of each a copy holds, and how many of all of them fail their check."""

    folders: int
    items: int
    tokens: int
    damaged: int


class _Copy(Vault):
    """The vault's own decryption over one open read-only connection."""

    def __init__(self, conn: sqlite3.Connection, key: bytes) -> None:
        self._derive(key)
        self._conn = conn

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write:
            raise VaultError("a copy is never changed")
        yield self._conn

    def check(self) -> VaultReport:
        conn = self._conn
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in SCHEMAS:
            raise CopyError("not_vault")
        if _expected(version) - _columns(conn):
            raise CopyError("schema")
        proof = conn.execute("SELECT proof FROM settings WHERE id = 1").fetchone()
        try:
            opened = proof is not None and self._open(b"key-proof", b"", proof[0]) == MARKER
        except VaultError:
            opened = False
        if not opened:
            raise CopyError("wrong_key")

        damaged = 0
        folders = conn.execute("SELECT idx, name FROM folders").fetchall()
        for idx, name in folders:
            damaged += not _passes(partial(self._folder, idx, name))
        if not folders:
            raise CopyError("empty")  # every vault in use has a folder: not a real copy
        items = 0
        for row in conn.execute("SELECT folder_idx, idx, name, value FROM entries"):
            items += 1
            damaged += not _passes(partial(self._item, *row))
        if version >= DETAILED:
            for row in conn.execute("SELECT folder_idx, idx, facts, notes FROM details"):
                damaged += not _passes(partial(self._described, *row))
        if version == VERSIONED:
            for row in conn.execute(
                "SELECT folder_idx, idx, CAST(id AS BLOB), replaced_at, value FROM versions"
            ):
                damaged += not _passes(partial(self._kept, *row))
        tokens = 0
        for table in ("admin_tokens", "tokens", "acl_tokens"):
            cursor = conn.cursor()
            cursor.row_factory = sqlite3.Row
            for token in cursor.execute(f"SELECT * FROM {table}"):  # noqa: S608 (fixed table names)
                tokens += 1
                damaged += not _passes(partial(self._token, token, table))
        return VaultReport(len(folders), items, tokens, damaged)

    def _folder(self, idx: bytes, name: bytes) -> bool:
        plain = self._open(b"folder-name", idx, name).decode("utf-8")
        return hmac.compare_digest(self._folder_index(plain), idx)

    def _item(self, folder: bytes, idx: bytes, name: bytes, value: bytes) -> bool:
        plain = self._open(b"entry-name", folder + idx, name).decode("utf-8")
        self._open(b"entry-value", folder + idx, value).decode("utf-8")
        return hmac.compare_digest(self._entry_index(folder, plain), idx)

    def _described(self, folder: bytes, idx: bytes, facts: bytes, notes: bytes | None) -> bool:
        self._facts(folder + idx, facts)
        self._notes(folder + idx, notes)
        return True

    def _kept(
        self, folder: bytes, idx: bytes, item: object, replaced_at: int, value: bytes
    ) -> bool:
        one = Earlier(version_id(item), replaced_at)
        self._open(EARLIER, version_scope((folder, idx), one), value).decode("utf-8")
        return True

    def _token(self, row: sqlite3.Row, table: str) -> bool:
        if not self._sealed(row, table):
            return False
        self._token_row(row, table)
        return True


def _columns(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return {
        (str(table), str(column))
        for table, column in conn.execute(
            "SELECT t.name, c.name FROM sqlite_schema t, pragma_table_info(t.name) c"
            " WHERE t.type = 'table'"
        )
    }


def _expected(version: int) -> set[tuple[str, str]]:
    """The tables and columns of a new vault. Column types and indexes are left out: a vault
    that the Secrets Service upgraded over the years may differ there and still be good."""
    with closing(sqlite3.connect(":memory:")) as conn:
        for statement in (*DDL, *(DETAILS_DDL, VERSIONS_DDL)[: SCHEMAS.index(version)]):
            conn.execute(statement)
        return _columns(conn)


def _passes(check: Callable[[], bool]) -> bool:
    try:
        return check()
    except (VaultError, ValueError, TypeError):
        return False


def verify_vault(path: Path, key_file: Path, credentials_directory: str | None) -> VaultReport:
    """Check a copy of the vault file with the key in ``key_file`` (the same rules as for
    the server's key file). Raises :class:`CopyError` when it does not open at all."""
    try:
        key = read_key(key_file, credentials_directory)
    except VaultError:
        raise CopyError("key_file") from None
    with open_copy(path) as conn:
        return _Copy(conn, key).check()
