"""The vault: secrets in their own encrypted SQLite file, in the Secrets Service format.

The file is byte-compatible with the Secrets Service (schema version 3), so a vault moves
into MVD without re-encryption and can move back during the rollback window
(``docs/migration/secrets-service.md``). Keep every label, associated-data layout and
row seal below exactly as the Secrets Service has them; the compatibility tests read a
vault the Secrets Service wrote.

- One 32-byte master key, delivered from outside (a systemd credential), never stored
  next to the file. Three keys are derived from it with HMAC-SHA256: the envelope key
  (AES-256-GCM), the index key (HMAC names) and the token-seal key.
- Folder and item names are stored as an HMAC index plus an encrypted name; values are
  AES-256-GCM blobs whose associated data binds them to their kind and place.
- Token rows are only read here, for the import into core (each row's seal is checked).
  Who may read or write which folder is decided by core permissions, never by this file.
- What people note with an item (ADR 0026) is MVD's own, in a table next to the items. The first
  one that is saved makes the file schema 4, which the Secrets Service and an older MVD refuse:
  they would drop it without a word when they move or replace an item. Until then the file stays
  as it was.
- Earlier values of an item are kept a while in a table next to it, schema 5 (:meth:`Vault.put`). A
  program that writes never makes that change to a file of schema 3; a person does.

Everything here is symmetric (AES-256-GCM, HMAC-SHA256, SHA-256): quantum-ready per
rule 3f.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import struct
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mvd.core.paths import ensure_private_dir
from mvd.core.settings import SECRET_FOLDER
from mvd.security.details import Facts, check, check_notes

log = logging.getLogger(__name__)

DB_NAME = "store.sqlite3"
VERSION = 3
DETAILED = 4  # with DETAILS_DDL
VERSIONED = 5  # and with VERSIONS_DDL
SCHEMAS = (VERSION, DETAILED, VERSIONED)
KEPT_VERSIONS = 5
VERSION_DAYS = 90  # after it was replaced
# A clock before this is wrong: this was written later (27-12-2026).
_LONG_AGO = 1_798_329_600
_FAR = 1 << 36  # a moment that still is a date
_AHEAD = 3600  # and what is dated further ahead than this was dated by a wrong clock
MARKER = b"simple-ai-secrets-manager:store:v2"
MAX_VALUE = 64 * 1024
# Where removed items wait (mvd.security.bin), under an id instead of a name. Inside the folder
# MVD keeps for itself, and left out of every list and search here.
BIN_FOLDER = "mvd/.bin"
SEARCH_LIMIT = 200
MAX_QUERY = 128
NEVER_EXPIRES = -1
_MAX_SCOPE_BLOB = 72_000
_MAX_SCOPE_FOLDERS = 128
_TOKEN_ID = re.compile(r"[a-f0-9]{32}", re.ASCII)
_ACCESS = ("read", "write", "read_write")
ACCESS_NAMES = {
    "read": "read",
    "write": "write",
    "read_write": "read_write",
    "read-write": "read_write",
}
MIN_TTL, MAX_TTL = 1, 720
AUDIT_CAP = 4096  # as in the Secrets Service

# The exact DDL of the Secrets Service, so a new vault matches an old one.
_KEY_TABLE_DDL = (
    "CREATE TABLE {name} (\n"
    "       id TEXT PRIMARY KEY NOT NULL, bearer_hash BLOB NOT NULL UNIQUE,\n"
    "       scope BLOB NOT NULL, label BLOB NOT NULL,\n"
    "       access TEXT NOT NULL CHECK(access IN ('read','write','read_write')),\n"
    "       created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,"
    " revoked_at INTEGER, auth BLOB NOT NULL)"
)
DDL = (
    "CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK(id=1), proof BLOB NOT NULL)",
    "CREATE TABLE folders (idx BLOB PRIMARY KEY NOT NULL, name BLOB NOT NULL)",
    """CREATE TABLE entries (
       folder_idx BLOB NOT NULL REFERENCES folders(idx),
       idx BLOB NOT NULL, name BLOB NOT NULL, value BLOB NOT NULL,
       PRIMARY KEY(folder_idx, idx))""",
    _KEY_TABLE_DDL.format(name="tokens"),
    _KEY_TABLE_DDL.format(name="admin_tokens"),
    _KEY_TABLE_DDL.format(name="acl_tokens"),
    "ALTER TABLE tokens ADD COLUMN issuer TEXT REFERENCES admin_tokens(id)",
    "CREATE INDEX tokens_issuer ON tokens(issuer)",
    "ALTER TABLE acl_tokens ADD COLUMN issuer TEXT REFERENCES admin_tokens(id)",
    "CREATE INDEX acl_tokens_issuer ON acl_tokens(issuer)",
    "CREATE TABLE audit (recorded_at INTEGER NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL)",
)
# MVD's own: what goes with an item goes when the item goes.
DETAILS_DDL = """CREATE TABLE details (
       folder_idx BLOB NOT NULL, idx BLOB NOT NULL, facts BLOB NOT NULL, notes BLOB,
       PRIMARY KEY(folder_idx, idx),
       FOREIGN KEY(folder_idx, idx) REFERENCES entries(folder_idx, idx) ON DELETE CASCADE)"""

# Earlier values, each bound to its id and to when it was replaced: nobody makes one last longer.
VERSIONS_DDL = """CREATE TABLE versions (
       nr INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, folder_idx BLOB NOT NULL, idx BLOB NOT NULL,
       replaced_at INTEGER NOT NULL, value BLOB NOT NULL,
       FOREIGN KEY(folder_idx, idx) REFERENCES entries(folder_idx, idx) ON DELETE CASCADE)"""


@dataclass(frozen=True)
class Earlier:
    """An earlier value, without the value."""

    id: str
    replaced_at: int

    @property
    def until(self) -> int:
        return self.replaced_at + VERSION_DAYS * 86400


class VaultError(Exception):
    """The vault cannot be opened or a stored row fails its check."""


class VaultNotFound(KeyError):
    """No such folder or item."""


class DuplicateEntry(ValueError):
    """``create_only`` and the item exists."""


class FolderInUse(ValueError):
    """The folder still holds items or folders."""


class TokenLifetimeError(ValueError):
    """A token issued for an admin token must live 1 to 720 hours."""


_VALUE = "SELECT value FROM entries WHERE folder_idx = ? AND idx = ?"
EARLIER = b"mvd-entry-version"


def _own(folder: str) -> bool:
    return folder == SECRET_FOLDER or folder.startswith(SECRET_FOLDER + "/")


def _oldest() -> int:
    return int(time.time()) - VERSION_DAYS * 86400


def version_id(raw: object) -> str:
    """The id as read with ``CAST(id AS BLOB)``: SQLite gives no text that is damaged. What is
    no id fails in :func:`version_scope`."""
    return raw.decode("ascii", "replace") if isinstance(raw, bytes) else ""


def version_scope(at: tuple[bytes, bytes], one: Earlier) -> bytes:
    # A damaged row can hold anything here: that is damage, never a crash.
    if not (
        isinstance(one.id, str)
        and _TOKEN_ID.fullmatch(one.id)
        and isinstance(one.replaced_at, int)
        and 0 <= one.replaced_at <= _FAR
    ):
        raise VaultError("an earlier value is not readable")
    return at[0] + at[1] + one.id.encode("ascii") + struct.pack(">q", one.replaced_at)


def _control(value: str) -> bool:
    return any(unicodedata.category(c).startswith("C") for c in value)


def check_name(value: object, *, segments: bool = False) -> str:
    """A folder or item name: 1 to 128 characters, trimmed, no control characters;
    with ``segments`` no empty, ``.`` or ``..`` part between slashes."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or value != value.strip()
        or _control(value)
    ):
        raise ValueError("invalid name")
    if segments and any(
        not part or part in (".", "..") or part != part.strip() for part in value.split("/")
    ):
        raise ValueError("invalid name segment")
    return value


def check_folder(value: object) -> str:
    name = check_name(value, segments=True)
    if "*" in name.split("/"):
        raise ValueError("the wildcard is reserved for an all-folders grant")
    return name


def fold(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def search_query(value: object) -> str:
    """A search term: 1 to 128 characters after trimming, no control characters;
    compared case-insensitively."""
    if not isinstance(value, str):
        raise ValueError("invalid search")  # the API answers 400 for any bad input
    value = value.strip()
    if not 1 <= len(value) <= MAX_QUERY or _control(value):
        raise ValueError("invalid search")
    return fold(value)


@dataclass(frozen=True)
class TokenRow:
    """One Secrets Service token, read back for the import into core.

    ``kind`` is ``agent`` (``folders`` and ``access``), ``policy`` (``default`` and
    ``rules``) or ``admin``. ``folders`` is ``None`` for every folder. Times are Unix
    seconds; ``expires_at`` is ``None`` for "never". ``digest`` is the SHA-256 of the
    bearer value, hex."""

    id: str
    kind: str
    digest: str
    label: str
    access: str
    folders: tuple[str, ...] | None
    default: str | None
    rules: tuple[tuple[str, str], ...]
    created_at: int
    expires_at: int | None
    revoked_at: int | None
    issuer: str | None


class Vault:
    """One vault file in a private directory, opened with its master key."""

    def __init__(
        self,
        directory: Path,
        master_key: bytes,
        *,
        create: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._derive(master_key)
        self.directory = ensure_private_dir(Path(directory))
        self.path = self.directory / DB_NAME
        self._clock = clock
        self._open_file(create)

    def _derive(self, master_key: bytes) -> None:
        if type(master_key) is not bytes or len(master_key) != 32:
            raise VaultError("the master key must be exactly 32 bytes")
        self._envelope = AESGCM(
            hmac.digest(master_key, b"secrets-service:v2:envelope-key", "sha256")
        )
        self._index = hmac.digest(master_key, b"secrets-service:v2:index-key", "sha256")
        self._seal = hmac.digest(master_key, b"secrets-service:v2:token-auth-key", "sha256")
        # MVD's own, not in the Secrets Service: item marks for the audit log.
        self._mark = hmac.digest(master_key, b"mvd:v1:item-mark-key", "sha256")

    # -- file and connection ------------------------------------------------

    def _open_file(self, create: bool) -> None:
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            if not create:
                raise VaultError("no vault file; create one explicitly") from None
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600)
            os.close(fd)
            st = os.lstat(self.path)
        self._check_file(st)
        with self._connection(write=True) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                tables = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
                if tables or not create:
                    raise VaultError("not a vault file; refusing to touch it")
                for ddl in DDL:
                    conn.execute(ddl)
                conn.execute(
                    "INSERT INTO settings (id, proof) VALUES (1, ?)",
                    (self._blob(b"key-proof", b"", MARKER),),
                )
                conn.execute(f"PRAGMA user_version={VERSION}")
            elif version not in SCHEMAS:
                raise VaultError(
                    f"vault schema {version} is not {VERSION} to {VERSIONED}: an old one is"
                    " upgraded with the Secrets Service first, a newer one needs a newer MVD"
                )
            else:
                row = conn.execute("SELECT proof FROM settings WHERE id = 1").fetchone()
                try:
                    proof = self._open(b"key-proof", b"", row[0]) if row else b""
                except VaultError:
                    proof = b""
                if proof != MARKER:
                    raise VaultError("the master key does not open this vault")

    def _check_file(self, st: os.stat_result) -> None:
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o600
            or st.st_nlink != 1
        ):
            raise VaultError("the vault file must be a private 0600 file of this user")

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self._check_file(os.lstat(self.path))
        conn = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA secure_delete=ON")  # an erased value leaves no trace in the file
            if write:
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if write:
                    conn.rollback()
                raise
            if write:
                conn.commit()
        finally:
            conn.close()

    # -- envelopes and indexes ---------------------------------------------

    def _blob(self, kind: bytes, scope: bytes, raw: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._envelope.encrypt(nonce, raw, MARKER + b":aad:" + kind + b":" + scope)

    def _open(self, kind: bytes, scope: bytes, blob: bytes) -> bytes:
        try:
            return self._envelope.decrypt(
                blob[:12], blob[12:], MARKER + b":aad:" + kind + b":" + scope
            )
        except (InvalidTag, ValueError, TypeError):
            raise VaultError("a stored value failed its integrity check") from None

    def _folder_index(self, name: str) -> bytes:
        return hmac.digest(self._index, b"folder:" + check_folder(name).encode("utf-8"), "sha256")

    def _entry_index(self, folder: bytes, name: str) -> bytes:
        return hmac.digest(
            self._index,
            b"entry:" + folder + check_name(name, segments=True).encode("utf-8"),
            "sha256",
        )

    def item_mark(self, folder: str, name: str) -> str:
        """A short keyed hash that stands for one item in the audit log and the read counts:
        the same item always has the same mark, and without the vault key it says nothing
        about the name, also not by trying names."""
        index = self._entry_index(self._folder_index(folder), name)
        return hmac.digest(self._mark, index, "sha256")[:8].hex()

    @staticmethod
    def _existing(conn: sqlite3.Connection, index: bytes) -> None:
        if conn.execute("SELECT 1 FROM folders WHERE idx = ?", (index,)).fetchone() is None:
            raise VaultNotFound("folder")

    # -- folders and items -------------------------------------------------

    def folders(self) -> list[str]:
        with self._connection() as conn:
            rows = conn.execute("SELECT idx, name FROM folders").fetchall()
        names = (self._open(b"folder-name", r[0], r[1]).decode("utf-8") for r in rows)
        return sorted(n for n in names if n != BIN_FOLDER)

    def create_folder(self, name: str) -> None:
        index = self._folder_index(name)
        with self._connection(write=True) as conn:
            try:
                conn.execute(
                    "INSERT INTO folders (idx, name) VALUES (?, ?)",
                    (index, self._blob(b"folder-name", index, name.encode("utf-8"))),
                )
            except sqlite3.IntegrityError:
                raise ValueError("the folder exists") from None

    def ensure_folder(self, name: str) -> None:
        """Make the folder when it is not there."""
        index = self._folder_index(name)
        with self._connection(write=True) as conn:
            conn.execute(
                "INSERT INTO folders (idx, name) VALUES (?, ?) ON CONFLICT(idx) DO NOTHING",
                (index, self._blob(b"folder-name", index, name.encode("utf-8"))),
            )

    def remove_folder(self, name: str) -> None:
        """Take an empty folder away; :class:`FolderInUse` when something is in it."""
        index = self._folder_index(name)
        with self._connection(write=True) as conn:
            self._existing(conn, index)
            rows = conn.execute("SELECT idx, name FROM folders").fetchall()
            inside = any(
                self._open(b"folder-name", r[0], r[1]).decode("utf-8").startswith(name + "/")
                for r in rows
            )
            held = conn.execute("SELECT 1 FROM entries WHERE folder_idx = ?", (index,)).fetchone()
            if inside or held is not None:
                raise FolderInUse("the folder is not empty")
            conn.execute("DELETE FROM folders WHERE idx = ?", (index,))

    def names(self, folder: str) -> list[str]:
        scope = self._folder_index(folder)
        with self._connection() as conn:
            self._existing(conn, scope)
            rows = conn.execute(
                "SELECT idx, name FROM entries WHERE folder_idx = ?", (scope,)
            ).fetchall()
        return sorted(self._open(b"entry-name", scope + r[0], r[1]).decode("utf-8") for r in rows)

    def put(
        self,
        folder: str,
        name: str,
        value: str,
        *,
        create_only: bool = False,
        by_person: bool = False,
    ) -> None:
        """Save a value; the one it replaces is kept a while. In a file that is still as the
        Secrets Service has it, only from the first value that a person replaces."""
        scope = self._folder_index(folder)
        index = self._entry_index(scope, name)
        if not isinstance(value, str) or len(value) > MAX_VALUE:
            raise ValueError("invalid or oversized value")
        try:
            raw = value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("the value must be valid UTF-8") from None
        if len(raw) > MAX_VALUE:
            raise ValueError("the value is over the byte limit")
        conflict = (
            "DO NOTHING" if create_only else "DO UPDATE SET name=excluded.name,value=excluded.value"
        )
        with self._connection(write=True) as conn:
            self._existing(conn, scope)
            before = conn.execute(_VALUE, (scope, index)).fetchone()
            result = conn.execute(
                "INSERT INTO entries (folder_idx, idx, name, value) VALUES (?, ?, ?, ?)"  # noqa: S608 (fixed text)
                f" ON CONFLICT(folder_idx, idx) {conflict}",
                (
                    scope,
                    index,
                    self._blob(b"entry-name", scope + index, name.encode("utf-8")),
                    self._blob(b"entry-value", scope + index, raw),
                ),
            )
            if not result.rowcount:
                raise DuplicateEntry("the item exists")
            # What MVD keeps for itself has no page to see an earlier value on.
            if before is not None and not _own(folder):
                self._keep(conn, (scope, index), before[0], raw, start=by_person)

    def remove(self, folder: str, name: str) -> bool:
        """Delete one item; False when it was not there."""
        scope = self._folder_index(folder)
        index = self._entry_index(scope, name)
        with self._connection(write=True) as conn:
            self._existing(conn, scope)
            gone = conn.execute(
                "DELETE FROM entries WHERE folder_idx = ? AND idx = ?", (scope, index)
            ).rowcount
        return bool(gone)

    def get(self, folder: str, name: str) -> str:
        scope = self._folder_index(folder)
        index = self._entry_index(scope, name)
        with self._connection() as conn:
            self._existing(conn, scope)
            row = conn.execute(_VALUE, (scope, index)).fetchone()
        if row is None:
            raise VaultNotFound("item")
        return self._open(b"entry-value", scope + index, row[0]).decode("utf-8")

    def move(self, source: tuple[str, str], target: tuple[str, str]) -> bool:
        """Put one item under another folder or name, encrypted for its new place, in one
        transaction: it is always in exactly one of the two. False when it was moved
        already, so this can be done again after a crash. A :class:`DuplicateEntry` when
        both are there: then nothing is touched."""
        old, new = self._folder_index(source[0]), self._folder_index(target[0])
        was, now = self._entry_index(old, source[1]), self._entry_index(new, target[1])
        with self._connection(write=True) as conn:
            row = conn.execute(_VALUE, (old, was)).fetchone()
            there = conn.execute(_VALUE, (new, now)).fetchone() is not None
            if row is None:
                if there:
                    return False
                raise VaultNotFound("item")
            if there:
                raise DuplicateEntry("the item exists")
            if conn.execute("SELECT 1 FROM folders WHERE idx = ?", (new,)).fetchone() is None:
                raise VaultError("the new folder is gone")
            raw = self._open(b"entry-value", old + was, row[0])
            conn.execute(
                "INSERT INTO entries (folder_idx, idx, name, value) VALUES (?, ?, ?, ?)",
                (
                    new,
                    now,
                    self._blob(b"entry-name", new + now, target[1].encode("utf-8")),
                    self._blob(b"entry-value", new + now, raw),
                ),
            )
            self._carry(conn, (old, was), (new, now))
            self._carry_versions(conn, (old, was), (new, now))
            conn.execute("DELETE FROM entries WHERE folder_idx = ? AND idx = ?", (old, was))
        return True

    def seal_place(self, mark: str, folder: str, name: str) -> bytes:
        """The address of an item, encrypted for MVD's own database, bound to ``mark``. So
        the list of old addresses holds no names in the clear, and nobody who can write to the
        database can point an old address somewhere else."""
        raw = json.dumps([folder, name], ensure_ascii=False).encode("utf-8")
        return self._blob(b"mvd-place", mark.encode("ascii"), raw)

    def open_place(self, mark: str, blob: bytes) -> tuple[str, str]:
        folder, name = json.loads(self._open(b"mvd-place", mark.encode("ascii"), blob))
        return str(folder), str(name)

    # -- what people note with an item (ADR 0026) ------------------------------

    @staticmethod
    def _detailed(conn: sqlite3.Connection) -> bool:
        return bool(conn.execute("PRAGMA user_version").fetchone()[0] >= DETAILED)

    def _facts(self, at: bytes, blob: bytes) -> Facts:
        try:
            return Facts.unpack(self._open(b"mvd-entry-facts", at, blob))
        except ValueError:
            raise VaultError("the details of an item are not readable") from None

    def _notes(self, at: bytes, blob: bytes | None) -> str:
        return "" if blob is None else self._open(b"mvd-entry-notes", at, blob).decode("utf-8")

    def _note(
        self, conn: sqlite3.Connection, folder: bytes, index: bytes, facts: Facts, notes: str | None
    ) -> None:
        """Save the details of an item. With None its notes stay as they are."""
        at = folder + index
        conn.execute(
            "INSERT INTO details (folder_idx, idx, facts, notes) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(folder_idx, idx) DO UPDATE SET facts=excluded.facts,"
            " notes=CASE WHEN ? THEN notes ELSE excluded.notes END",
            (
                folder,
                index,
                self._blob(b"mvd-entry-facts", at, facts.pack()),
                self._blob(b"mvd-entry-notes", at, notes.encode("utf-8")) if notes else None,
                notes is None,
            ),
        )

    def _carry(
        self, conn: sqlite3.Connection, source: tuple[bytes, bytes], target: tuple[bytes, bytes]
    ) -> None:
        """The details go along with a moved item. What is damaged stays behind: it cannot be
        read anywhere, and it must never keep a good value from arriving."""
        row = self._details_row(conn, *source)
        if row is None:
            return
        at, facts, notes = source[0] + source[1], Facts(), ""
        try:
            facts = self._facts(at, row[0])
        except VaultError:
            log.error("damaged details of a vault item were dropped at its move")
        try:
            notes = self._notes(at, row[1])
        except VaultError:
            log.error("damaged notes of a vault item were dropped at its move")
        self._note(conn, *target, facts, notes)

    def _details_row(self, conn: sqlite3.Connection, folder: bytes, index: bytes) -> Any:
        if not self._detailed(conn):
            return None
        return conn.execute(
            "SELECT facts, notes FROM details WHERE folder_idx = ? AND idx = ?", (folder, index)
        ).fetchone()

    def _noted(
        self, conn: sqlite3.Connection, folder: str, name: str
    ) -> tuple[bytes, bytes, tuple[bytes, bytes | None] | None]:
        """Where an item is, and what is stored of its details."""
        scope = self._folder_index(folder)
        index = self._entry_index(scope, name)
        self._existing(conn, scope)
        if (
            conn.execute(
                "SELECT 1 FROM entries WHERE folder_idx = ? AND idx = ?", (scope, index)
            ).fetchone()
            is None
        ):
            raise VaultNotFound("item")
        return scope, index, self._details_row(conn, scope, index)

    def details(self, folder: str, name: str) -> tuple[Facts, bool]:
        """What is noted with an item, and whether it has notes: those are read apart."""
        with self._connection() as conn:
            scope, index, row = self._noted(conn, folder, name)
        if row is None:
            return Facts(), False
        return self._facts(scope + index, row[0]), row[1] is not None

    def notes(self, folder: str, name: str) -> str:
        with self._connection() as conn:
            scope, index, row = self._noted(conn, folder, name)
        return "" if row is None else self._notes(scope + index, row[1])

    def describe(
        self, folder: str, name: str, changes: Mapping[str, str], notes: str | None = None
    ) -> None:
        """Change these fields of an item, and its notes unless they are None. The rest, and the
        value, stay as they are; over damaged fields it starts afresh."""
        wanted = check(changes)
        if notes is not None:
            check_notes(notes)
        with self._connection(write=True) as conn:
            scope, index, row = self._noted(conn, folder, name)
            if not self._detailed(conn):
                conn.execute(DETAILS_DDL)
                conn.execute(f"PRAGMA user_version={DETAILED}")
            facts = Facts()
            if row is not None:
                try:
                    facts = self._facts(scope + index, row[0])
                except VaultError:
                    log.error("damaged details of a vault item were replaced")
            self._note(conn, scope, index, facts.changed(wanted), notes)

    # -- earlier values (ADR 0026) ---------------------------------------------

    @staticmethod
    def _versioned(conn: sqlite3.Connection) -> bool:
        return bool(conn.execute("PRAGMA user_version").fetchone()[0] == VERSIONED)

    def _version(
        self, conn: sqlite3.Connection, at: tuple[bytes, bytes], one: Earlier, raw: bytes
    ) -> None:
        conn.execute(
            "INSERT INTO versions (id, folder_idx, idx, replaced_at, value) VALUES (?, ?, ?, ?, ?)",
            (one.id, *at, one.replaced_at, self._blob(EARLIER, version_scope(at, one), raw)),
        )

    def _keep(
        self,
        conn: sqlite3.Connection,
        at: tuple[bytes, bytes],
        blob: bytes,
        new: bytes,
        *,
        start: bool,
    ) -> None:
        """Keep the value that ``new`` replaces, and at most :data:`KEPT_VERSIONS` of them."""
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == VERSION and not start:
            return
        try:
            old = self._open(b"entry-value", at[0] + at[1], blob)
        except VaultError:
            log.error("a damaged value of a vault item was replaced, not kept")
            return
        if hmac.compare_digest(old, new):
            return
        if version == VERSION:
            conn.execute(DETAILS_DDL)
        if version != VERSIONED:
            conn.execute(VERSIONS_DDL)
            conn.execute(f"PRAGMA user_version={VERSIONED}")
        # A clock that is behind never dates one before those that are there already.
        now = max(int(time.time()), _LONG_AGO)
        newest = conn.execute(
            "SELECT MAX(replaced_at) FROM versions WHERE folder_idx = ? AND idx = ?"
            " AND typeof(replaced_at) = 'integer' AND replaced_at <= ?",
            (*at, now + _AHEAD),
        ).fetchone()[0]
        self._version(conn, at, Earlier(secrets.token_hex(16), max(now, newest or 0)), old)
        # In the order they came, whatever the clock said.
        conn.execute(
            "DELETE FROM versions WHERE folder_idx = ? AND idx = ? AND nr NOT IN ("
            " SELECT nr FROM versions WHERE folder_idx = ? AND idx = ? ORDER BY nr DESC LIMIT ?)",
            (*at, *at, KEPT_VERSIONS),
        )

    def _carry_versions(
        self, conn: sqlite3.Connection, source: tuple[bytes, bytes], target: tuple[bytes, bytes]
    ) -> None:
        if not self._versioned(conn):
            return
        for nr, item, replaced_at, blob in conn.execute(
            "SELECT nr, CAST(id AS BLOB), replaced_at, value FROM versions"
            " WHERE folder_idx = ? AND idx = ? ORDER BY nr",
            source,
        ).fetchall():
            one = Earlier(version_id(item), replaced_at)
            conn.execute("DELETE FROM versions WHERE nr = ?", (nr,))
            try:
                raw = self._open(EARLIER, version_scope(source, one), blob)
            except VaultError:
                log.error("a damaged earlier value of a vault item was dropped at its move")
                continue
            self._version(conn, target, one, raw)

    def versions(self, folder: str, name: str) -> list[Earlier]:
        """The earlier values of an item that are still kept, the last replaced first."""
        with self._connection() as conn:
            scope, index, _ = self._noted(conn, folder, name)
            rows = (
                conn.execute(
                    "SELECT CAST(id AS BLOB), replaced_at FROM versions"
                    " WHERE folder_idx = ? AND idx = ? AND typeof(replaced_at) = 'integer'"
                    " AND replaced_at BETWEEN ? AND ?"
                    " ORDER BY nr DESC",
                    (scope, index, _oldest() + 1, _FAR),
                ).fetchall()
                if self._versioned(conn)
                else []
            )
        found = [Earlier(version_id(item), moment) for item, moment in rows]
        return [one for one in found if _TOKEN_ID.fullmatch(one.id)]

    def _earlier(self, conn: sqlite3.Connection, at: tuple[bytes, bytes], item: str) -> bytes:
        row = (
            conn.execute(
                "SELECT replaced_at, value FROM versions"
                " WHERE id = ? AND folder_idx = ? AND idx = ? AND replaced_at > ?",
                (item, *at, _oldest()),
            ).fetchone()
            if self._versioned(conn)
            else None
        )
        if row is None:
            raise VaultNotFound("version")
        return self._open(EARLIER, version_scope(at, Earlier(item, row[0])), row[1])

    def version(self, folder: str, name: str, item: str) -> str:
        with self._connection() as conn:
            scope, index, _ = self._noted(conn, folder, name)
            return self._earlier(conn, (scope, index), item).decode("utf-8")

    def bring_back(self, folder: str, name: str, item: str) -> None:
        """Make an earlier value the value again. The one it replaces is kept in turn."""
        with self._connection(write=True) as conn:
            scope, index, _ = self._noted(conn, folder, name)
            at = (scope, index)
            raw = self._earlier(conn, at, item)
            before = conn.execute(_VALUE, at).fetchone()
            conn.execute("DELETE FROM versions WHERE id = ?", (item,))
            conn.execute(
                "UPDATE entries SET value = ? WHERE folder_idx = ? AND idx = ?",
                (self._blob(b"entry-value", scope + index, raw), *at),
            )
            self._keep(conn, at, before[0], raw, start=True)

    def erase_version(self, folder: str, name: str, item: str) -> None:
        """Erase one earlier value now. The value itself is not one of them and stays."""
        with self._connection(write=True) as conn:
            scope, index, _ = self._noted(conn, folder, name)
            gone = (
                conn.execute(
                    "DELETE FROM versions WHERE id = ? AND folder_idx = ? AND idx = ?",
                    (item, scope, index),
                ).rowcount
                if self._versioned(conn)
                else 0
            )
        if not gone:
            raise VaultNotFound("version")

    def erase_versions(self, folder: str, name: str, until: int) -> tuple[int, int]:
        """Erase the earlier values that were replaced at ``until`` or before; how many went and
        how many stay."""
        with self._connection(write=True) as conn:
            scope, index, _ = self._noted(conn, folder, name)
            if not self._versioned(conn):
                return 0, 0
            gone = conn.execute(
                "DELETE FROM versions WHERE folder_idx = ? AND idx = ?"
                " AND (typeof(replaced_at) != 'integer' OR replaced_at <= ?)",
                (scope, index, until),
            ).rowcount
            left = conn.execute(
                "SELECT COUNT(*) FROM versions WHERE folder_idx = ? AND idx = ?", (scope, index)
            ).fetchone()[0]
        return gone, left

    def forget_versions(self) -> int:
        """Erase the earlier values that are past their time, or whose time is damaged; how many.
        One that a wrong clock dated in the future counts from now on."""
        with self._connection() as conn:
            if not self._versioned(conn):
                return 0
        with self._connection(write=True) as conn:
            gone = conn.execute(
                "DELETE FROM versions WHERE typeof(replaced_at) != 'integer' OR replaced_at <= ?",
                (_oldest(),),
            ).rowcount
            now = int(time.time())
            if now < _LONG_AGO:
                return gone
            for nr, scope, index, item, replaced_at, blob in conn.execute(
                "SELECT nr, folder_idx, idx, CAST(id AS BLOB), replaced_at, value FROM versions"
                " WHERE replaced_at > ?",
                (now + _AHEAD,),
            ).fetchall():
                item = version_id(item)
                at, one = (scope, index), Earlier(item, now)
                try:
                    raw = self._open(EARLIER, version_scope(at, Earlier(item, replaced_at)), blob)
                except VaultError:
                    gone += conn.execute("DELETE FROM versions WHERE nr = ?", (nr,)).rowcount
                    continue
                conn.execute(
                    "UPDATE versions SET replaced_at = ?, value = ? WHERE nr = ?",
                    (now, self._blob(EARLIER, version_scope(at, one), raw), nr),
                )
            return gone

    def search(
        self,
        query: str,
        *,
        readable: Callable[[str], bool] | None = None,
        item_readable: Callable[[str, str], bool] | None = None,
        items: bool = True,
        details: bool = False,
        limit: int = SEARCH_LIMIT,
    ) -> tuple[list[str], list[tuple[str, str]], bool]:
        """Case-insensitive substring search over folder and item names, never values.

        ``readable`` limits the folders that count (``None``: all) and ``item_readable``
        the items in them. Without ``items``
        only folder names match. An item matches on its name, or on ``folder/name``
        when the query holds a slash; with ``details`` also on its user name, address and what it
        is for, never on its notes. Returns ``(folders, items, truncated)``."""
        needle = search_query(query)
        with self._connection() as conn:
            visible = []
            for idx, blob in conn.execute("SELECT idx, name FROM folders").fetchall():
                name = self._open(b"folder-name", idx, blob).decode("utf-8")
                if name != BIN_FOLDER and (readable is None or readable(name)):
                    visible.append((idx, name))
            found_items: list[tuple[str, str]] = []
            if items:
                noted = self._searchable(conn) if details else {}
                for idx, folder in visible:
                    rows = conn.execute(
                        "SELECT idx, name FROM entries WHERE folder_idx = ?", (idx,)
                    ).fetchall()
                    for r in rows:
                        item = self._open(b"entry-name", idx + r[0], r[1]).decode("utf-8")
                        path = f"{folder}/{item}" if "/" in needle else item
                        hit = needle in fold(path) or needle in noted.get((idx, r[0]), "")
                        if hit and (item_readable is None or item_readable(folder, item)):
                            found_items.append((folder, item))
        folders = sorted(name for _, name in visible if needle in fold(name))
        found_items.sort(key=lambda pair: (pair[0].casefold(), pair[1].casefold(), pair))
        more = len(folders) > limit or len(found_items) > limit
        return folders[:limit], found_items[:limit], more

    def _searchable(self, conn: sqlite3.Connection) -> dict[tuple[bytes, bytes], str]:
        """Per item what is noted with it, folded, a line per field."""
        if not self._detailed(conn):
            return {}
        found = {}
        for folder, index, blob in conn.execute("SELECT folder_idx, idx, facts FROM details"):
            try:
                facts = self._facts(folder + index, blob)
            except VaultError:
                # Everybody searches: one damaged row must not stop that.
                log.warning("damaged details of a vault item are left out of a search")
                continue
            found[folder, index] = fold("\n".join((facts.user, facts.address, facts.about)))
        return found

    def all_details(self) -> dict[tuple[str, str], Facts]:
        """What is noted, for every item that has something noted. Damaged details are left out."""
        found: dict[tuple[str, str], Facts] = {}
        with self._connection() as conn:
            if not self._detailed(conn):
                return found
            rows = conn.execute(
                "SELECT d.folder_idx, d.idx, d.facts, f.name, e.name FROM details d"
                " JOIN folders f ON f.idx = d.folder_idx"
                " JOIN entries e ON e.folder_idx = d.folder_idx AND e.idx = d.idx"
            ).fetchall()
        for scope, index, blob, folder, name in rows:
            try:
                facts = self._facts(scope + index, blob)
                place = (
                    self._open(b"folder-name", scope, folder).decode("utf-8"),
                    self._open(b"entry-name", scope + index, name).decode("utf-8"),
                )
            except VaultError:
                log.warning("damaged details of a vault item are left out of a list")
                continue
            found[place] = facts
        return found

    def alike(self, items: Iterable[tuple[str, str]]) -> list[list[tuple[str, str]]]:
        """The groups of these items that hold one value. The hashes they are compared by take a
        key that is made here and forgotten; an empty or damaged value is like nothing."""
        key = secrets.token_bytes(32)
        found: dict[bytes, list[tuple[str, str]]] = {}
        for item, raw in self.values(items):
            found.setdefault(hmac.digest(key, raw, "sha256"), []).append(item)
        return [group for group in found.values() if len(group) > 1]

    def values(self, items: Iterable[tuple[str, str]]) -> Iterator[tuple[tuple[str, str], bytes]]:
        """The value of each of these items, for a check on all of them; an empty or damaged one
        is left out."""
        with self._connection() as conn:
            for folder, name in items:
                scope = self._folder_index(folder)
                index = self._entry_index(scope, name)
                row = conn.execute(_VALUE, (scope, index)).fetchone()
                try:
                    raw = b"" if row is None else self._open(b"entry-value", scope + index, row[0])
                except VaultError:
                    log.warning("a damaged value of a vault item is left out of a check")
                    continue
                if raw:
                    yield (folder, name), raw

    # -- token rows (read for the import) ------------------------------------

    def _token_seal(
        self,
        row: Mapping[str, Any] | sqlite3.Row,
        *,
        table: str,
        revoked: int | None,
    ) -> bytes:
        scope = row["scope"]
        packed = struct.pack(
            "!Iqq?q",
            len(scope),
            row["created_at"],
            row["expires_at"],
            revoked is not None,
            revoked or 0,
        )
        domain = {"admin_tokens": b":admin-token:", "acl_tokens": b":acl-token:"}.get(
            table, b":token:"
        )
        issuer = None if table == "admin_tokens" else row["issuer"]
        if issuer is not None:
            domain += b"issuer:" + str(issuer).encode("ascii") + b":"
        return hmac.digest(
            self._seal,
            MARKER
            + domain
            + str(row["id"]).encode("ascii")
            + row["bearer_hash"]
            + packed
            + scope
            + str(row["access"]).encode("ascii"),
            "sha256",
        )

    def _sealed(self, row: sqlite3.Row, table: str) -> bool:
        try:
            if (
                not _TOKEN_ID.fullmatch(str(row["id"]))
                or not isinstance(row["bearer_hash"], bytes)
                or len(row["bearer_hash"]) != 32
                or not isinstance(row["scope"], bytes)
                or not 28 <= len(row["scope"]) <= _MAX_SCOPE_BLOB
                or row["access"] not in _ACCESS
            ):
                return False
            expected = self._token_seal(row, table=table, revoked=row["revoked_at"])
            return hmac.compare_digest(expected, row["auth"])
        except (TypeError, ValueError, struct.error, UnicodeEncodeError):
            return False

    def _scope_of(self, row: sqlite3.Row, table: str) -> object:
        raw = self._open(b"token-scope", str(row["id"]).encode("ascii"), row["scope"])
        try:
            value = json.loads(raw)
        except ValueError:
            raise VaultError("a token scope is not readable") from None
        canonical = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if canonical != raw:
            raise VaultError("a token scope is not in canonical form")
        return value

    def token_rows(self) -> list[TokenRow]:
        """Every token row, after checking its seal and scope. One bad row stops the
        read: the import must never run on a vault that was tampered with."""
        found: list[TokenRow] = []
        with self._connection() as conn:
            conn.row_factory = sqlite3.Row
            for table in ("admin_tokens", "tokens", "acl_tokens"):
                rows = conn.execute(f"SELECT * FROM {table} ORDER BY created_at, id").fetchall()  # noqa: S608 (fixed table names)
                for row in rows:
                    if not self._sealed(row, table):
                        raise VaultError(f"token {row['id']} fails its seal")
                    found.append(self._token_row(row, table))
        return found

    def _token_row(self, row: sqlite3.Row, table: str) -> TokenRow:
        scope = self._scope_of(row, table)
        label = self._open(b"token-label", str(row["id"]).encode("ascii"), row["label"]).decode(
            "utf-8"
        )
        folders: tuple[str, ...] | None = None
        default: str | None = None
        rules: tuple[tuple[str, str], ...] = ()
        if table == "acl_tokens":
            if not isinstance(scope, dict) or set(scope) != {"default", "folders"}:
                raise VaultError(f"token {row['id']} has an invalid policy")
            default = scope["default"]
            raw_rules = scope["folders"]
            if (
                default not in (None, *_ACCESS)
                or not isinstance(raw_rules, dict)
                or not 1 <= len(raw_rules) <= _MAX_SCOPE_FOLDERS
            ):
                raise VaultError(f"token {row['id']} has an invalid policy")
            for folder, access in raw_rules.items():
                check_folder(folder)
                if access not in (*_ACCESS, "none") or (access == "none" and default is None):
                    raise VaultError(f"token {row['id']} has an invalid policy")
            rules = tuple(sorted(raw_rules.items()))
            kind = "policy"
        elif table == "admin_tokens":
            if scope != "*":
                raise VaultError(f"token {row['id']} has an invalid admin scope")
            kind = "admin"
        else:
            if scope != "*":
                if not isinstance(scope, list) or not 1 <= len(scope) <= _MAX_SCOPE_FOLDERS:
                    raise VaultError(f"token {row['id']} has an invalid scope")
                folders = tuple(check_folder(f) for f in scope)
            kind = "agent"
        expires = int(row["expires_at"])
        return TokenRow(
            id=str(row["id"]),
            kind=kind,
            digest=bytes(row["bearer_hash"]).hex(),
            label=label,
            access=str(row["access"]),
            folders=folders,
            default=default,
            rules=rules,
            created_at=int(row["created_at"]),
            expires_at=None if expires == NEVER_EXPIRES else expires,
            revoked_at=None if row["revoked_at"] is None else int(row["revoked_at"]),
            issuer=None if table == "admin_tokens" else row["issuer"],
        )

    # -- token changes (the old API's token management and the rollback write-back) --

    def _live_admin(self, conn: sqlite3.Connection, admin_id: str, now: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM admin_tokens WHERE id = ?", (admin_id,)).fetchone()
        if (
            row is None
            or not self._sealed(row, "admin_tokens")
            or row["revoked_at"] is not None
            or (row["expires_at"] != NEVER_EXPIRES and row["expires_at"] <= now)
        ):
            raise PermissionError("the issuing admin token is not live")
        found: sqlite3.Row = row
        return found

    def issue_token(
        self,
        scope: object,
        label: object,
        access: object,
        ttl_hours: object,
        *,
        issuer: str,
        policy: bool = False,
        token_id: str | None = None,
    ) -> tuple[TokenRow, str]:
        """Issue an agent token (``scope`` is ``"*"`` or a list of folders) or, with
        ``policy``, a policy token (``scope`` is ``{"default": .., "folders": {..}}``),
        written into the Secrets Service tables with a valid seal, exactly as the Secrets
        Service issued one for an admin token (``issuer``, its id): the same checks in the
        same order, a lifetime of 1 to 720 hours, never past the issuer's own expiry.
        Returns the row and the bearer value, which is shown once and never stored."""
        stored: object
        if policy:
            stored = self._policy(scope)
            access = "read"
        else:
            stored = self._agent_scope(scope)
        check_name(label)
        if not isinstance(access, str) or access not in ACCESS_NAMES:
            raise ValueError("invalid token access")
        if type(ttl_hours) is not int or not MIN_TTL <= ttl_hours <= MAX_TTL:
            raise TokenLifetimeError("a token lives 1 to 720 hours")
        access = ACCESS_NAMES[access]
        token_id = token_id or secrets.token_hex(16)
        if not _TOKEN_ID.fullmatch(token_id):
            raise ValueError("invalid token id")
        bearer = "sas_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(bearer.encode("ascii")).digest()
        key = token_id.encode("ascii")
        encoded = json.dumps(
            stored, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        sealed_scope = self._blob(b"token-scope", key, encoded)
        table = "acl_tokens" if policy else "tokens"
        with self._connection(write=True) as conn:
            conn.row_factory = sqlite3.Row
            now = int(self._clock())
            expires = now + ttl_hours * 3600
            parent = self._live_admin(conn, issuer, now)
            if parent["expires_at"] != NEVER_EXPIRES:
                expires = min(expires, int(parent["expires_at"]))
            if stored != "*":
                names: list[str] = list(stored["folders"] if isinstance(stored, dict) else stored)  # type: ignore[arg-type]
                for name in names:
                    self._existing(conn, self._folder_index(name))
            row = {
                "id": token_id,
                "bearer_hash": digest,
                "scope": sealed_scope,
                "access": access,
                "created_at": now,
                "expires_at": expires,
                "issuer": issuer,
            }
            conn.execute(
                f"INSERT INTO {table} (id, bearer_hash, scope, label, access, created_at,"  # noqa: S608 (fixed table names)
                " expires_at, auth, issuer) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token_id,
                    digest,
                    sealed_scope,
                    self._blob(b"token-label", key, str(label).encode("utf-8")),
                    access,
                    now,
                    expires,
                    self._token_seal(row, table=table, revoked=None),
                    issuer,
                ),
            )
            created = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (token_id,)).fetchone()  # noqa: S608 (fixed table names)
            self._audit(conn, "grant.issue", "manager")
            issued = self._token_row(created, table)
        return issued, bearer

    def find_token(self, token_id: object) -> TokenRow:
        """An agent or policy token by id; ``ValueError`` for a bad id, ``VaultNotFound``
        when no such row exists (admin tokens are not looked up, as for a revoke)."""
        if not isinstance(token_id, str) or not _TOKEN_ID.fullmatch(token_id):
            raise ValueError("invalid token id")
        with self._connection() as conn:
            conn.row_factory = sqlite3.Row
            for table in ("tokens", "acl_tokens"):
                row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (token_id,)).fetchone()  # noqa: S608 (fixed table names)
                if row is not None:
                    if not self._sealed(row, table):
                        raise VaultError(f"token {token_id} fails its seal")
                    return self._token_row(row, table)
        raise VaultNotFound("token")

    def revoke_token(self, token_id: object, *, admin: bool = False) -> TokenRow:
        """Revoke an agent or policy token in the Secrets Service tables, with a fresh
        seal, as an admin token did there. Revoking a revoked token changes nothing.
        ``admin``: an admin token as well, which the old API never did."""
        if not isinstance(token_id, str) or not _TOKEN_ID.fullmatch(token_id):
            raise ValueError("invalid token id")
        with self._connection(write=True) as conn:
            conn.row_factory = sqlite3.Row
            now = int(self._clock())
            for table in ("tokens", "acl_tokens", *(("admin_tokens",) if admin else ())):
                row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (token_id,)).fetchone()  # noqa: S608 (fixed table names)
                if row is None:
                    continue
                if not self._sealed(row, table):
                    raise VaultError(f"token {token_id} fails its seal")
                if row["revoked_at"] is None:
                    conn.execute(
                        f"UPDATE {table} SET revoked_at = ?, auth = ? WHERE id = ?",  # noqa: S608 (fixed table names)
                        (now, self._token_seal(row, table=table, revoked=now), token_id),
                    )
                self._audit(conn, "grant.revoke", "manager")
                done = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (token_id,)).fetchone()  # noqa: S608 (fixed table names)
                return self._token_row(done, table)
        raise VaultNotFound("token")

    def discard_token(self, token_id: str) -> None:
        """Take back a token row that was just issued, when the rest of the issue failed
        and its bearer value was never handed out."""
        with self._connection(write=True) as conn:
            for table in ("tokens", "acl_tokens"):
                conn.execute(f"DELETE FROM {table} WHERE id = ?", (token_id,))  # noqa: S608 (fixed table names)

    def agent_tokens(self) -> list[dict[str, object]]:
        """The agent and policy tokens in the shape of the Secrets Service's token list."""
        result: list[dict[str, object]] = []
        for row in self.token_rows():
            if row.kind == "admin":
                continue
            if row.kind == "policy":
                folders = [name for name, _ in row.rules]
                all_folders = row.default is not None
            else:
                folders = [] if row.folders is None else list(row.folders)
                all_folders = row.folders is None
            data: dict[str, object] = {
                "id": row.id,
                "kind": "agent",
                "folder": "*" if all_folders else ", ".join(folders),
                "folders": folders,
                "all_folders": all_folders,
                "label": row.label,
                "access": "per_folder" if row.kind == "policy" else row.access,
                "created_at": row.created_at,
                "expires_at": row.expires_at,
                "never_expires": row.expires_at is None,
                "revoked_at": row.revoked_at,
                "revoked": row.revoked_at is not None,
            }
            if row.kind == "policy":
                data.update(permissions=dict(row.rules), default_access=row.default)
            result.append(data)
        return sorted(result, key=lambda r: (-int(str(r["created_at"])), str(r["id"])))

    @staticmethod
    def _agent_scope(value: object) -> object:
        if isinstance(value, str):
            if value == "*":
                return "*"
            value = [value]
        if not isinstance(value, list) or not 1 <= len(value) <= _MAX_SCOPE_FOLDERS:
            raise ValueError("select one or more exact folders, or every folder explicitly")
        return sorted({check_folder(name) for name in value})

    @staticmethod
    def _policy(value: object) -> dict[str, object]:
        if not isinstance(value, dict) or set(value) != {"default", "folders"}:
            raise ValueError("invalid policy")
        permissions, default = value["folders"], value["default"]
        if (
            not isinstance(permissions, dict)
            or not 1 <= len(permissions) <= _MAX_SCOPE_FOLDERS
            or default not in (None, *_ACCESS)
        ):
            raise ValueError("invalid folder permissions")
        rules: dict[str, str] = {}
        for folder, access in permissions.items():
            name = check_folder(folder)
            if not isinstance(access, str) or access not in (*_ACCESS, "none"):
                raise ValueError("invalid folder permission")
            if access == "none" and default is None:
                raise ValueError("a deny rule needs a default")
            rules[name] = access
        return {"default": default, "folders": rules}

    def _audit(self, conn: sqlite3.Connection, action: str, actor: str) -> None:
        """The Secrets Service's own capped audit row (time, action, actor), so its log
        stays whole during the rollback window."""
        conn.execute("INSERT INTO audit VALUES (?, ?, ?)", (int(self._clock()), action, actor))
        conn.execute(
            "DELETE FROM audit WHERE rowid <= (SELECT rowid FROM audit"
            " ORDER BY rowid DESC LIMIT 1 OFFSET ?)",
            (AUDIT_CAP,),
        )


def bearer_digest(token: str) -> str:
    """The SHA-256 of a bearer value, hex, as core stores token digests."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()
