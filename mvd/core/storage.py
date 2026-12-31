"""The storage layer: one SQLite database per owning process.

A :class:`Store` opens one database file with write-ahead logging, strict file
modes, a busy timeout and short explicit transactions. Each part that keeps
tables in the store (the owner's own tables, the audit chain, the operation
journal) brings a :class:`Schema`: a name and an ordered list of migrations.
Migrations run in order and exactly once, and are recorded in the table
``mvd_schema``. A database whose schema is newer than the code is refused.

The store-side half of the backup protocol lives here as well:
:meth:`Store.snapshot` waits for the open transaction to finish, records a
marker row and takes an online copy with the SQLite backup API.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mvd.core.paths import ensure_private_dir, ensure_private_file

BUSY_TIMEOUT_MS = 5000


class StorageError(Exception):
    """Base class for storage failures."""


class SchemaTooNewError(StorageError):
    """The database was written by a newer MVD; this code must not open it."""


class SchemaMismatchError(StorageError):
    """A recorded migration differs from the migration the code holds."""


class InTheWayError(StorageError):
    """The database holds something that a migration would lose; nothing was changed."""


class SnapshotError(StorageError):
    """A snapshot could not be taken."""


@dataclass(frozen=True)
class Migration:
    """One schema step. ``statements`` run in one transaction, in order."""

    version: int
    name: str
    statements: tuple[str, ...]
    # What must not be there: ``(table, condition)``. With a row like that nothing is migrated,
    # in no schema (:class:`InTheWayError`), and ``way_out`` says what to do.
    without: tuple[tuple[str, str], ...] = ()
    way_out: str = ""


@dataclass(frozen=True)
class Schema:
    """The tables one part keeps in a store, as an ordered list of migrations."""

    name: str
    migrations: tuple[Migration, ...]

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").isalnum():
            raise ValueError(f"bad schema name {self.name!r}")
        for expected, migration in enumerate(self.migrations, start=1):
            if migration.version != expected:
                raise ValueError(
                    f"schema {self.name}: migration versions must run 1, 2, 3, ...; "
                    f"found {migration.version} at position {expected}"
                )

    @property
    def version(self) -> int:
        return len(self.migrations)


@dataclass(frozen=True)
class SnapshotInfo:
    """What a snapshot produced: the marker, the copy and its digest."""

    marker: str
    path: Path
    taken_at: str
    schemas: dict[str, int]
    sha256: str


_SYSTEM_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS mvd_schema (
        schema_name TEXT NOT NULL,
        version INTEGER NOT NULL,
        migration_name TEXT NOT NULL,
        applied_at TEXT NOT NULL,
        PRIMARY KEY (schema_name, version)
    ) STRICT""",
    """CREATE TABLE IF NOT EXISTS mvd_snapshot_marker (
        marker TEXT PRIMARY KEY,
        taken_at TEXT NOT NULL,
        completed_at TEXT
    ) STRICT""",
)


def utc_now() -> str:
    """The current time in UTC as ISO 8601 with microseconds."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _enable_wal(conn: sqlite3.Connection) -> str:
    """Switch to write-ahead logging, retrying while another opener holds the lock.

    Changing the journal mode can fail with "database is locked" without
    waiting on the busy handler when several processes open a new file at once.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            return str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0])
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _fold(value: object) -> str:
    return "" if value is None else str(value).casefold()


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        path,
        timeout=BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,  # autocommit; transactions are explicit
        check_same_thread=False,  # guarded by the store's lock
    )
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    mode = _enable_wal(conn)
    if str(mode).lower() != "wal":
        conn.close()
        raise StorageError(f"could not enable write-ahead logging on {path}")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    # SQLite's own LIKE and lower() know the capitals of ASCII only; search folds every letter.
    conn.create_function("mvd_fold", 1, _fold, deterministic=True)
    return conn


def recorded_versions(conn: sqlite3.Connection) -> dict[str, int]:
    """The highest applied version per schema, or an empty dict for a new file."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mvd_schema'"
    ).fetchone()
    if not exists:
        return {}
    rows = conn.execute("SELECT schema_name, MAX(version) FROM mvd_schema GROUP BY schema_name")
    return {str(name): int(version) for name, version in rows}


def check_not_newer(conn: sqlite3.Connection, schemas: Sequence[Schema]) -> None:
    """Refuse a database in which any known schema is newer than the code."""
    found = recorded_versions(conn)
    for schema in schemas:
        if found.get(schema.name, 0) > schema.version:
            raise SchemaTooNewError(
                f"schema {schema.name} is at version {found[schema.name]}, "
                f"this code knows up to {schema.version}"
            )


def _check_way(conn: sqlite3.Connection, migrations: Sequence[Migration]) -> None:
    """Raise when something is there that one of these migrations would lose. A table or column
    that an older database does not have yet holds nothing."""
    found: dict[str, dict[str, int]] = {}
    for migration in migrations:
        for table, condition in migration.without:
            try:
                (count,) = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {condition}"  # noqa: S608 (from the code)
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if not str(exc).startswith(("no such table", "no such column")):
                    raise
                continue
            if count:
                found.setdefault(migration.way_out, {})[table] = int(count)
    if found:
        raise InTheWayError(
            " ".join(
                way_out.format(found=", ".join(f"{t}: {n}" for t, n in rows.items()))
                for way_out, rows in found.items()
            )
        )


class Store:
    """One SQLite database, owned by one process, with its schemas migrated."""

    def __init__(self, path: Path, schemas: Sequence[Schema]) -> None:
        names = [s.name for s in schemas]
        if len(set(names)) != len(names):
            raise ValueError("schema names must be unique within a store")
        self.path = Path(path)
        self.schemas = tuple(schemas)
        ensure_private_dir(self.path.parent)
        ensure_private_file(self.path)
        self._lock = threading.RLock()
        self._joinable = 0
        self._opened = secrets.token_bytes(16)
        self._quiet = 0
        self._conn = _connect(self.path)
        try:
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    # -- life cycle -------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- transactions -----------------------------------------------------

    @contextmanager
    def atomic(self) -> Iterator[sqlite3.Connection]:
        """One write transaction that the transactions and reads inside it join.

        Used by :meth:`Core.perform` so an action and its audit entry commit
        together or not at all. Only the thread that opened it can join it.
        """
        with self._lock:
            if self._conn.in_transaction:
                raise StorageError("transactions do not nest")
            self._conn.execute("BEGIN IMMEDIATE")
            self._joinable += 1
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                self._joinable -= 1

    @contextmanager
    def unit(self) -> Iterator[sqlite3.Connection]:
        """One write transaction for a check and the change it guards.

        Joins a surrounding :meth:`atomic` (``Core.perform``), otherwise opens
        one, so the reads and writes inside see and commit one state.
        """
        with self._lock:
            if self._joinable:
                yield self._conn
                return
        with self.atomic() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A short write transaction (BEGIN IMMEDIATE), committed on success."""
        with self._lock:
            if self._joinable:
                yield self._conn  # part of the surrounding atomic()
                return
            if self._conn.in_transaction:
                raise StorageError("transactions do not nest")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    @contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        """A read transaction that sees one consistent state."""
        with self._lock:
            if self._joinable:
                yield self._conn
                return
            if self._conn.in_transaction:
                raise StorageError("transactions do not nest")
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            finally:
                self._conn.execute("COMMIT")

    @contextmanager
    def quiet(self) -> Iterator[sqlite3.Connection]:
        """:meth:`transaction` for what every call or round writes down (that somebody was
        seen, that a job ran): :meth:`change_mark` stays the same for it."""
        with self._lock, self.transaction() as conn:
            before = conn.total_changes
            try:
                yield conn
            finally:
                self._quiet += conn.total_changes - before

    def change_mark(self) -> str:
        """A mark that differs after any change in the database, by this process or another
        one, except what :meth:`quiet` writes here. The same mark: nothing changed. It is a
        digest, so it does not tell how much changed either."""
        with self._lock:
            (others,) = self._conn.execute("PRAGMA data_version").fetchone()
            changes = self._conn.total_changes - self._quiet
        state = f"{others}.{changes}".encode()
        return hmac.new(self._opened, state, hashlib.sha256).hexdigest()[:16]

    # -- schema -----------------------------------------------------------

    def versions(self) -> dict[str, int]:
        with self._lock:
            return recorded_versions(self._conn)

    def _migrate(self) -> None:
        with self.transaction() as conn:
            for statement in _SYSTEM_STATEMENTS:
                conn.execute(statement)
            check_not_newer(conn, self.schemas)
            # Before the first step of any schema: after a refusal the version that wrote the
            # database still opens it.
            applied = recorded_versions(conn)
            _check_way(
                conn, [m for s in self.schemas for m in s.migrations[applied.get(s.name, 0) :]]
            )
        for schema in self.schemas:
            for migration in schema.migrations:
                self._apply(schema, migration)

    def _apply(self, schema: Schema, migration: Migration) -> None:
        # The check runs inside the write transaction, so two processes that
        # open the same file at once cannot both apply the same step.
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT migration_name FROM mvd_schema WHERE schema_name = ? AND version = ?",
                (schema.name, migration.version),
            ).fetchone()
            if row is not None:
                if row[0] != migration.name:
                    raise SchemaMismatchError(
                        f"schema {schema.name} version {migration.version} was applied as "
                        f"{row[0]!r}, the code calls it {migration.name!r}"
                    )
                return
            _check_way(conn, [migration])
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO mvd_schema (schema_name, version, migration_name, applied_at) "
                "VALUES (?, ?, ?, ?)",
                (schema.name, migration.version, migration.name, utc_now()),
            )

    # -- backup: the store-side half --------------------------------------

    def snapshot(self, marker: str, destination: Path) -> SnapshotInfo:
        """Record ``marker`` and take an online copy of the store at that point.

        The store's lock is held throughout, so an open transaction finishes
        first and no write slips in between the marker and the copy. The copy
        is written with mode 0600 into a private directory and contains the
        marker row itself.

        A marker whose copy did not complete may be used again: a failed
        snapshot removes its partial copy and can be retried with the same
        marker. A marker with a completed copy is refused.
        """
        if not marker or len(marker) > 200 or not marker.isprintable():
            raise SnapshotError("a marker is a short printable text")
        destination = Path(destination)
        ensure_private_dir(destination.parent)
        ensure_private_file(destination)
        if destination.stat().st_size:
            raise SnapshotError(f"{destination} already holds data")
        with self._lock:
            taken_at = utc_now()
            with self.transaction() as conn:
                row = conn.execute(
                    "SELECT completed_at FROM mvd_snapshot_marker WHERE marker = ?", (marker,)
                ).fetchone()
                if row is not None and row[0] is not None:
                    raise SnapshotError(f"marker {marker!r} was used before")
                conn.execute(
                    "INSERT INTO mvd_snapshot_marker (marker, taken_at) VALUES (?, ?) "
                    "ON CONFLICT (marker) DO UPDATE SET taken_at = excluded.taken_at",
                    (marker, taken_at),
                )
            try:
                self._copy_to(destination)
            except BaseException:
                for leftover in (destination, *destination.parent.glob(destination.name + "-*")):
                    leftover.unlink(missing_ok=True)
                raise
            with self.transaction() as conn:
                conn.execute(
                    "UPDATE mvd_snapshot_marker SET completed_at = ? WHERE marker = ?",
                    (utc_now(), marker),
                )
            schemas = recorded_versions(self._conn)
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        return SnapshotInfo(marker, destination, taken_at, schemas, digest)

    def _copy_to(self, destination: Path) -> None:
        """The online copy with the SQLite backup API; the lock is held."""
        target = sqlite3.connect(destination)
        try:
            self._conn.backup(target)
        finally:
            target.close()


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open an existing database for reading only, without creating or migrating."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA query_only = ON")
    return conn
