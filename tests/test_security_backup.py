"""``mvd backup verify --vault``: a copy opens with its key and every item decrypts
(synthetic vault only)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from mvd import cli
from mvd.security.vault import Vault

EN = {"MVD_LANG": "en"}
FIXTURE = Path(__file__).parent / "fixtures" / "security"
META = json.loads((FIXTURE / "ss-vault-v3.json").read_text())
KEY = bytes.fromhex(META["master_key_hex"])


def _private(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    path.chmod(0o600)
    return path


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    return _private(tmp_path / "vault.key", KEY)


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    directory = tmp_path / "copy"
    directory.mkdir()
    return Path(shutil.copyfile(FIXTURE / "ss-vault-v3.sqlite3", directory / "store.sqlite3"))


def _verify(copy: Path, key: Path) -> int:
    return cli.main(["backup", "verify", "--vault", str(copy), "--key-file", str(key)], EN)


def _change(path: Path, statement: str) -> None:
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        assert conn.execute(statement).rowcount == 1
    finally:
        conn.close()


def test_a_good_copy_gives_counts_only(
    copy: Path, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = copy.read_bytes()
    assert _verify(copy, key_file) == 0
    said = capsys.readouterr()
    assert f"4 folders, 4 items, {len(META['tokens'])} token rows" in said.out
    for secret in ("demo", "infra", "private", "diary", "synthetic"):
        assert secret not in said.out + said.err
    assert copy.read_bytes() == before
    assert [p.name for p in copy.parent.iterdir()] == ["store.sqlite3"]


def test_a_wrong_or_loose_key(
    copy: Path, key_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _verify(copy, _private(tmp_path / "other.key", bytes(32))) == 1
    assert "key does not open" in capsys.readouterr().err
    assert _verify(copy, _private(tmp_path / "short.key", b"short")) == 1
    assert "key file cannot be used" in capsys.readouterr().err
    key_file.chmod(0o644)
    assert _verify(copy, key_file) == 1
    assert "key file cannot be used" in capsys.readouterr().err


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE entries SET value = zeroblob(40) WHERE rowid = 2",
        "UPDATE entries SET value = 'text' WHERE rowid = 2",
        "UPDATE entries SET name = zeroblob(40) WHERE rowid = 2",
        "UPDATE folders SET name = zeroblob(40) WHERE rowid = 2",
        # A whole, valid value in another item's place.
        "UPDATE entries SET value = (SELECT value FROM entries WHERE rowid = 1) WHERE rowid = 2",
        "UPDATE admin_tokens SET expires_at = expires_at + 1"
        " WHERE rowid = (SELECT MIN(rowid) FROM admin_tokens)",
    ],
)
def test_one_damaged_row_fails_the_copy(
    copy: Path, key_file: Path, statement: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _change(copy, statement)
    assert _verify(copy, key_file) == 1
    said = capsys.readouterr()
    assert "damaged: 1 of its 4 folders, 4 items" in said.err
    assert said.out == ""


def test_an_extra_table_or_column_is_no_fault(copy: Path, key_file: Path) -> None:
    conn = sqlite3.connect(copy)
    conn.execute("CREATE TABLE extra (id INTEGER)")
    conn.execute("ALTER TABLE tokens ADD COLUMN extra TEXT")
    conn.close()
    assert _verify(copy, key_file) == 0


def test_a_missing_column_fails_the_copy(
    copy: Path, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = sqlite3.connect(copy)
    conn.execute("DROP INDEX tokens_issuer")
    conn.execute("ALTER TABLE tokens DROP COLUMN issuer")
    conn.close()
    assert _verify(copy, key_file) == 1
    assert "tables do not match" in capsys.readouterr().err


def test_a_copy_taken_during_writes_is_good(tmp_path: Path, key_file: Path) -> None:
    vault = Vault(tmp_path / "live", KEY, create=True)
    vault.create_folder("demo")
    stop, started = threading.Event(), threading.Event()

    def write() -> None:
        n = 0
        while not stop.is_set():
            vault.put("demo", f"item-{n % 50}", "synthetic" * (n % 400))
            n += 1
            started.set()

    writer = threading.Thread(target=write)
    writer.start()
    target = tmp_path / "copy.sqlite3"
    try:
        assert started.wait(10)
        source, copy = sqlite3.connect(vault.path, timeout=30), sqlite3.connect(target)
        source.backup(copy)
        copy.close()
        source.close()
    finally:
        stop.set()
        writer.join()
    assert _verify(target, key_file) == 0


def test_an_empty_vault_is_no_backup(
    tmp_path: Path, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _verify(Vault(tmp_path / "new", KEY, create=True).path, key_file) == 1
    assert "it is empty" in capsys.readouterr().err


def test_not_a_vault_and_missing_options(
    copy: Path, key_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other.db"
    with sqlite3.connect(other) as conn:
        conn.execute("CREATE TABLE x (a)")
    conn.close()
    assert _verify(other, key_file) == 1
    assert "not a vault" in capsys.readouterr().err
    assert cli.main(["backup", "verify", "--vault", str(copy)], EN) == 2
    assert "go together" in capsys.readouterr().err
    assert cli.main(["backup", "verify"], EN) == 2
    # One bad part fails the whole check, also when the other is good.
    both = ["backup", "verify", "--database", str(other), "--vault", str(copy)]
    assert cli.main([*both, "--key-file", str(key_file)], EN) == 1
    assert "vault copy is good" in capsys.readouterr().out
