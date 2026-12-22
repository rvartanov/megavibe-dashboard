"""Check that a copy of a database can really be used, without changing anything.

A backup is only worth something when it opens. :func:`open_copy` opens a finished copy
for reading only (no lock, no side file, nothing written) and refuses one that is not a
whole, closed copy. :func:`verify_database` checks a copy of MVD's own database: the file,
the schema of every part and the audit chain. The result is counts, never contents.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from mvd.core import audit
from mvd.core.storage import (
    Schema,
    SchemaMismatchError,
    SchemaTooNewError,
    check_not_newer,
    recorded_versions,
)

SIDE_FILES = ("-wal", "-journal")


class CopyError(Exception):
    """The copy cannot be used; ``code`` names the reason for the catalogues
    (``cli.backup.problem.<code>``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DatabaseReport:
    """What a good copy of MVD's database holds. ``behind`` counts the parts whose schema
    the next start of this version would still upgrade."""

    schemas: int
    behind: int
    tables: int
    rows: int
    audit: audit.VerifyResult


def _state(path: Path) -> tuple[int, int, int, int]:
    try:
        with path.open("rb") as handle:
            st = os.fstat(handle.fileno())
    except FileNotFoundError:
        raise CopyError("missing") from None
    except OSError:
        raise CopyError("unreadable") from None
    if not stat.S_ISREG(st.st_mode):
        raise CopyError("unreadable")
    for suffix in SIDE_FILES:
        side = path.with_name(path.name + suffix)
        try:
            if side.stat().st_size:
                # Writes that are not in the file itself: a live database, or a plain
                # file copy of one. Reading only the file would check an older state.
                raise CopyError("not_closed")
        except FileNotFoundError:
            continue
        except OSError:
            raise CopyError("unreadable") from None
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


@contextmanager
def open_copy(path: Path) -> Iterator[sqlite3.Connection]:
    """A finished copy, opened read only, after SQLite's own check of the whole file.

    ``immutable`` keeps SQLite from locking or from making side files next to the copy, so
    it also works on read-only media. The price is that the file must not change: that is
    checked before and after. Every failure of SQLite inside the block is a ``damaged``
    copy."""
    path = Path(path)
    before = _state(path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        if [r[0] for r in conn.execute("PRAGMA integrity_check(1)")] != ["ok"]:
            raise CopyError("damaged")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise CopyError("damaged")
        yield conn
    except sqlite3.Error:
        raise CopyError("changed" if _state(path) != before else "damaged") from None
    finally:
        if conn is not None:
            conn.close()
    if _state(path) != before:
        raise CopyError("changed")


def _objects(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """The tables, their columns with type and constraints, the indexes and the triggers."""
    found = {
        (str(kind), str(name))
        for kind, name in conn.execute(
            "SELECT type, name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
        )
    }
    columns = conn.execute(
        'SELECT t.name, c.name, c.type, c."notnull", c.pk'
        " FROM sqlite_schema t, pragma_table_xinfo(t.name) c"
        " WHERE t.type = 'table' AND t.name NOT LIKE 'sqlite_%'"
    )
    return found | {("column", ".".join(map(str, column))) for column in columns}


def _expected(schemas: Sequence[Schema], versions: dict[str, int]) -> set[tuple[str, str]]:
    """The tables, columns, indexes and triggers the recorded migrations make, from an empty
    database in memory."""
    with closing(sqlite3.connect(":memory:")) as conn:
        for schema in schemas:
            for migration in schema.migrations[: versions.get(schema.name, 0)]:
                for statement in migration.statements:
                    conn.execute(statement)
        return _objects(conn)


def _check_schemas(conn: sqlite3.Connection, schemas: Sequence[Schema]) -> dict[str, int]:
    versions = recorded_versions(conn)
    if not versions.get(audit.SCHEMA.name):
        raise CopyError("not_mvd")
    try:
        check_not_newer(conn, schemas)
        for schema in schemas:
            recorded = conn.execute(
                "SELECT version, migration_name FROM mvd_schema WHERE schema_name = ?"
                " ORDER BY version",
                (schema.name,),
            ).fetchall()
            known = [(m.version, m.name) for m in schema.migrations[: len(recorded)]]
            if [(int(v), str(n)) for v, n in recorded] != known:
                raise SchemaMismatchError(schema.name)
    except SchemaTooNewError:
        raise CopyError("newer") from None
    except SchemaMismatchError:
        raise CopyError("schema") from None
    if _expected(schemas, versions) - _objects(conn):
        raise CopyError("schema")
    return versions


def verify_database(path: Path, schemas: Sequence[Schema]) -> DatabaseReport:
    """Check a copy of MVD's database. Raises :class:`CopyError` when it cannot be used;
    a broken audit chain is in the report (``audit.ok``)."""
    with open_copy(path) as conn:
        versions = _check_schemas(conn, schemas)
        tables = sorted(name for kind, name in _objects(conn) if kind == "table")
        rows = 0
        for name in tables:
            quoted = name.replace('"', '""')
            rows += int(conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0])  # noqa: S608 (a quoted table name)
        chain = audit.verify_entries(audit.read_entries(conn))
        people = "principal" in tables and conn.execute("SELECT 1 FROM principal").fetchone()
        if not chain.count or not people:
            # ``mvd init`` makes the first administrator and audit entry: a copy without
            # them missed the writes that were still next to the file.
            raise CopyError("empty")
    return DatabaseReport(
        schemas=len(versions),
        behind=sum(versions.get(s.name, 0) < s.version for s in schemas),
        tables=len(tables),
        rows=rows,
        audit=chain,
    )
