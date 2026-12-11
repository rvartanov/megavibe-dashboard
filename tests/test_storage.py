"""The storage layer: modes, WAL, migrations, the downgrade guard and the snapshot marker."""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest

from mvd.core.paths import InsecurePathError
from mvd.core.storage import (
    Migration,
    Schema,
    SchemaMismatchError,
    SchemaTooNewError,
    SnapshotError,
    Store,
)

ITEMS_V1 = Migration(1, "create items", ("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)",))
ITEMS_V2 = Migration(2, "add size", ("ALTER TABLE items ADD COLUMN size INTEGER",))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_new_store_is_private_and_uses_wal(tmp_path: Path) -> None:
    path = tmp_path / "state" / "demo.db"
    with Store(path, [Schema("demo", (ITEMS_V1,))]) as store:
        with store.transaction() as conn:
            conn.execute("INSERT INTO items (name) VALUES ('example-host')")
        with store.reading() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0
        assert _mode(path.parent) == 0o700
        assert _mode(path) == 0o600
        for side in (path.with_name("demo.db-wal"), path.with_name("demo.db-shm")):
            if side.exists():
                assert _mode(side) & 0o077 == 0


def test_modes_hold_under_a_loose_umask(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        with Store(tmp_path / "loose" / "demo.db", [Schema("demo", (ITEMS_V1,))]):
            pass
    finally:
        os.umask(old)
    assert _mode(tmp_path / "loose") == 0o700
    assert _mode(tmp_path / "loose" / "demo.db") == 0o600


def test_a_loose_directory_or_file_is_refused(tmp_path: Path) -> None:
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    loose.chmod(0o755)
    with pytest.raises(InsecurePathError):
        Store(loose / "demo.db", [])
    tight = tmp_path / "tight"
    tight.mkdir(mode=0o700)
    (tight / "demo.db").touch(mode=0o644)
    (tight / "demo.db").chmod(0o644)
    with pytest.raises(InsecurePathError):
        Store(tight / "demo.db", [])


def test_a_symlinked_database_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.db"
    real.touch(mode=0o600)
    (tmp_path / "link.db").symlink_to(real)
    with pytest.raises((InsecurePathError, OSError)):
        Store(tmp_path / "link.db", [])


def test_migrations_run_in_order_and_exactly_once(tmp_path: Path) -> None:
    path = tmp_path / "demo.db"
    with Store(path, [Schema("demo", (ITEMS_V1,))]) as store:
        assert store.versions()["demo"] == 1
    with Store(path, [Schema("demo", (ITEMS_V1, ITEMS_V2))]) as store:
        assert store.versions()["demo"] == 2
        with store.reading() as conn:
            rows = conn.execute(
                "SELECT version, migration_name FROM mvd_schema WHERE schema_name = 'demo' "
                "ORDER BY version"
            ).fetchall()
            columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    assert rows == [(1, "create items"), (2, "add size")]
    assert columns == ["id", "name", "size"]
    # Opening again applies nothing: ALTER TABLE would fail on a second run.
    with Store(path, [Schema("demo", (ITEMS_V1, ITEMS_V2))]) as store:
        assert store.versions()["demo"] == 2


def test_a_failing_migration_leaves_no_trace(tmp_path: Path) -> None:
    path = tmp_path / "demo.db"
    broken = Migration(2, "broken", ("CREATE TABLE t (x)", "THIS IS NOT SQL"))
    with pytest.raises(sqlite3.Error):
        Store(path, [Schema("demo", (ITEMS_V1, broken))])
    with Store(path, [Schema("demo", (ITEMS_V1,))]) as store:
        assert store.versions()["demo"] == 1
        with store.reading() as conn:
            assert (
                conn.execute("SELECT name FROM sqlite_master WHERE name = 't'").fetchone() is None
            )


def test_schemas_are_versioned_separately(tmp_path: Path) -> None:
    other = Schema("other", (Migration(1, "create things", ("CREATE TABLE things (id)",)),))
    with Store(tmp_path / "demo.db", [Schema("demo", (ITEMS_V1, ITEMS_V2)), other]) as store:
        assert store.versions() == {"demo": 2, "other": 1}


def test_a_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "demo.db"
    Store(path, [Schema("demo", (ITEMS_V1, ITEMS_V2))]).close()
    with pytest.raises(SchemaTooNewError):
        Store(path, [Schema("demo", (ITEMS_V1,))])


def test_a_renamed_migration_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "demo.db"
    Store(path, [Schema("demo", (ITEMS_V1,))]).close()
    renamed = Migration(1, "something else", ITEMS_V1.statements)
    with pytest.raises(SchemaMismatchError):
        Store(path, [Schema("demo", (renamed,))])


def test_migration_versions_must_be_contiguous() -> None:
    with pytest.raises(ValueError, match="1, 2, 3"):
        Schema("demo", (ITEMS_V2,))


def test_a_failed_transaction_rolls_back(tmp_path: Path) -> None:
    with Store(tmp_path / "demo.db", [Schema("demo", (ITEMS_V1,))]) as store:

        def insert_then_fail() -> None:
            with store.transaction() as conn:
                conn.execute("INSERT INTO items (name) VALUES ('demo')")
                raise RuntimeError("stop")

        with pytest.raises(RuntimeError):
            insert_then_fail()
        with store.reading() as conn:
            assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_snapshot_records_a_marker_and_copies_the_store(tmp_path: Path) -> None:
    with Store(tmp_path / "live" / "demo.db", [Schema("demo", (ITEMS_V1,))]) as store:
        with store.transaction() as conn:
            conn.execute("INSERT INTO items (name) VALUES ('example-host')")
        info = store.snapshot("backup-0001", tmp_path / "bundle" / "demo.db")
        with store.transaction() as conn:
            conn.execute("INSERT INTO items (name) VALUES ('after the marker')")
        with pytest.raises(SnapshotError):
            store.snapshot("backup-0001", tmp_path / "bundle" / "again.db")
    assert info.schemas == {"demo": 1}
    assert len(info.sha256) == 64
    assert _mode(info.path) == 0o600
    assert _mode(info.path.parent) == 0o700
    copy = sqlite3.connect(info.path)
    try:
        assert copy.execute("SELECT name FROM items").fetchall() == [("example-host",)]
        assert copy.execute("SELECT marker FROM mvd_snapshot_marker").fetchall() == [
            ("backup-0001",)
        ]
    finally:
        copy.close()


def test_snapshot_refuses_an_existing_copy(tmp_path: Path) -> None:
    target = tmp_path / "bundle" / "demo.db"
    target.parent.mkdir(mode=0o700)
    target.write_bytes(b"not empty")
    target.chmod(0o600)
    with Store(tmp_path / "demo.db", []) as store, pytest.raises(SnapshotError):
        store.snapshot("m1", target)


def test_a_failed_snapshot_can_be_retried_with_the_same_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "bundle" / "demo.db"
    with Store(tmp_path / "demo.db", [Schema("demo", (ITEMS_V1,))]) as store:
        real_copy = store._copy_to

        def failing_copy(destination: Path) -> None:
            destination.write_bytes(b"partial")
            raise OSError("disk full")

        monkeypatch.setattr(store, "_copy_to", failing_copy)
        with pytest.raises(OSError, match="disk full"):
            store.snapshot("backup-0002", target)
        assert not target.exists(), "a partial copy is removed"

        monkeypatch.setattr(store, "_copy_to", real_copy)
        info = store.snapshot("backup-0002", target)
        assert info.path == target
        with pytest.raises(SnapshotError, match="used before"):
            store.snapshot("backup-0002", tmp_path / "bundle" / "again.db")
        with store.reading() as conn:
            rows = conn.execute(
                "SELECT marker, completed_at IS NOT NULL FROM mvd_snapshot_marker"
            ).fetchall()
    assert rows == [("backup-0002", 1)]
    copy = sqlite3.connect(target)
    try:
        assert copy.execute("SELECT marker FROM mvd_snapshot_marker").fetchall() == [
            ("backup-0002",)
        ]
    finally:
        copy.close()


def test_concurrent_openers_migrate_a_store_exactly_once(tmp_path: Path) -> None:
    path = tmp_path / "state" / "demo.db"
    schemas = [Schema("demo", (ITEMS_V1, ITEMS_V2))]
    openers = 8
    barrier = threading.Barrier(openers)
    errors: list[BaseException] = []

    def open_store() -> None:
        try:
            barrier.wait(5.0)
            Store(path, schemas).close()
        except Exception as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(openers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30.0)
    assert errors == []
    with Store(path, schemas) as store, store.reading() as conn:
        rows = conn.execute(
            "SELECT version FROM mvd_schema WHERE schema_name = 'demo' ORDER BY version"
        ).fetchall()
        columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    assert rows == [(1,), (2,)]
    assert columns == ["id", "name", "size"]
