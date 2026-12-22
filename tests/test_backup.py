"""``mvd backup verify``: a copy that can be used, and every way it cannot."""

from __future__ import annotations

import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from mvd import cli
from mvd.app import DATABASE, build_core
from mvd.core.backup import CopyError, open_copy

EN = {"MVD_LANG": "en"}


@pytest.fixture
def data(tmp_path: Path) -> Path:
    directory = tmp_path / "data"
    assert cli.main(["init", "--data", str(directory), "--admin", "admin-a"], EN) == 0
    return directory


def _copy(data: Path, target: Path) -> Path:
    source = sqlite3.connect(data / DATABASE)
    copy = sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    return target


@pytest.fixture
def copy(data: Path, tmp_path: Path) -> Path:
    directory = tmp_path / "copy"
    directory.mkdir()
    return _copy(data, directory / "mvd.db")


def _verify(path: Path) -> int:
    return cli.main(["backup", "verify", "--database", str(path)], EN)


def _change(path: Path, *statements: str) -> None:
    """Change the copy and leave one closed file, as a backup would."""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        for statement in statements:
            conn.execute(statement)
    finally:
        conn.close()


def test_a_good_copy_gives_counts_and_writes_nothing(
    copy: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = copy.read_bytes()
    capsys.readouterr()
    assert _verify(copy) == 0
    out = capsys.readouterr().out
    assert "The database copy is good" in out
    assert "upgrade" not in out
    assert "admin-a" not in out
    assert copy.read_bytes() == before
    assert [p.name for p in copy.parent.iterdir()] == ["mvd.db"]


def test_a_copy_taken_during_writes_is_good(data: Path, tmp_path: Path) -> None:
    core = build_core(data)
    stop = threading.Event()
    started = threading.Event()

    def write() -> None:
        while not stop.is_set():
            core.audit.append("person:demo", "thing.label.set", "thing:example-host", "ok")
            started.set()

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert started.wait(10)
        core.store.snapshot("during-writes", tmp_path / "private" / "mvd.db")
    finally:
        stop.set()
        writer.join()
        core.store.close()
    assert _verify(tmp_path / "private" / "mvd.db") == 0


def test_a_live_database_is_refused(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    core = build_core(data)
    try:
        core.audit.append("person:demo", "thing.label.set", "thing:example-host", "ok")
        assert _verify(data / DATABASE) == 1
    finally:
        core.store.close()
    assert "live database" in capsys.readouterr().err


def test_a_file_that_changes_while_it_is_read_is_refused(copy: Path) -> None:
    with pytest.raises(CopyError, match="changed"), open_copy(copy):
        _change(copy, "CREATE TABLE extra (id INTEGER)")


def test_missing_foreign_and_damaged_files(
    copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _verify(tmp_path / "none.db") == 1
    assert "no such file" in capsys.readouterr().err
    assert not (tmp_path / "none.db").exists()
    assert _verify(tmp_path) == 1
    assert "cannot be read" in capsys.readouterr().err

    text = tmp_path / "text.db"
    text.write_text("not a database at all " * 100)
    assert _verify(text) == 1
    assert "damaged" in capsys.readouterr().err

    foreign = tmp_path / "foreign.db"
    _change(foreign, "CREATE TABLE x (a)")
    assert _verify(foreign) == 1
    assert "not an MVD database" in capsys.readouterr().err

    cut = tmp_path / "cut.db"
    shutil.copyfile(copy, cut)
    with cut.open("r+b") as handle:
        handle.truncate(copy.stat().st_size // 2)
    assert _verify(cut) == 1
    assert "damaged" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            "INSERT INTO mvd_schema VALUES ('audit', 999, 'later', '2026-01-01T00:00:00+00:00')",
            "newer MVD",
        ),
        ("UPDATE mvd_schema SET migration_name = 'x' WHERE schema_name = 'audit'", "do not match"),
        ("DROP TABLE vault_token", "do not match"),
        ("ALTER TABLE vault_token DROP COLUMN created_at", "do not match"),
        ("ALTER TABLE vault_token RENAME COLUMN kind TO sort", "do not match"),
        ("DROP TRIGGER audit_log_no_update", "do not match"),
    ],
)
def test_a_schema_that_does_not_fit(
    copy: Path, statement: str, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _change(copy, statement)
    assert _verify(copy) == 1
    assert message in capsys.readouterr().err


def test_a_broken_audit_chain(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conn = sqlite3.connect(copy)
    trigger = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE name = 'audit_log_no_update'"
    ).fetchone()[0]
    conn.close()
    _change(
        copy,
        "DROP TRIGGER audit_log_no_update",
        "UPDATE audit_log SET outcome = 'changed' WHERE seq = 1",
        trigger,
    )
    assert _verify(copy) == 1
    assert "audit chain is not intact" in capsys.readouterr().err


def test_a_copy_without_any_audit_entry(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conn = sqlite3.connect(copy)
    trigger = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE name = 'audit_log_no_delete'"
    ).fetchone()[0]
    conn.close()
    _change(copy, "DROP TRIGGER audit_log_no_delete", "DELETE FROM audit_log", trigger)
    assert _verify(copy) == 1
    assert "it is empty" in capsys.readouterr().err


def test_an_older_copy_is_good_and_says_so(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _change(copy, "DROP TABLE vault_token", "DELETE FROM mvd_schema WHERE schema_name = 'security'")
    assert _verify(copy) == 0
    assert "upgrade 1 parts" in capsys.readouterr().out
