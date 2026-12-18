"""The vault reads and writes the Secrets Service format (synthetic fixture only)."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from mvd.security.vault import (
    DuplicateEntry,
    Vault,
    VaultError,
    VaultNotFound,
    bearer_digest,
)

FIXTURE = Path(__file__).parent / "fixtures" / "security"
META = json.loads((FIXTURE / "ss-vault-v3.json").read_text())
KEY = bytes.fromhex(META["master_key_hex"])


@pytest.fixture
def ss_dir(tmp_path: Path) -> Path:
    """A private copy of the vault the Secrets Service wrote."""
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    target = directory / "store.sqlite3"
    shutil.copyfile(FIXTURE / "ss-vault-v3.sqlite3", target)
    os.chmod(target, 0o600)
    return directory


def test_reads_what_the_secrets_service_wrote(ss_dir: Path) -> None:
    vault = Vault(ss_dir, KEY)
    assert vault.folders() == ["demo", "demo/child", "infra", "private"]
    assert vault.names("demo") == ["example-service"]
    assert vault.get("demo", "example-service") == "synthetic-value-1"
    assert vault.get("demo/child", "nested") == "synthetic-value-2"
    assert vault.get("infra", "backup/password") == "synthetic-value-3"
    assert vault.get("private", "diary") == "synthetic-value-4 ✓"


def test_writes_stay_in_the_same_format(ss_dir: Path) -> None:
    vault = Vault(ss_dir, KEY)
    vault.put("demo", "example-service", "changed")
    vault.create_folder("new")
    vault.put("new", "item", "fresh", create_only=True)
    with pytest.raises(DuplicateEntry):
        vault.put("new", "item", "again", create_only=True)
    with pytest.raises(ValueError, match="exists"):
        vault.create_folder("new")
    again = Vault(ss_dir, KEY)
    assert again.get("demo", "example-service") == "changed"
    assert again.get("new", "item") == "fresh"
    with sqlite3.connect(ss_dir / "store.sqlite3") as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_a_wrong_key_or_a_strange_file_is_refused(ss_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(VaultError, match="does not open"):
        Vault(ss_dir, bytes(32))
    with pytest.raises(VaultError, match="32 bytes"):
        Vault(ss_dir, b"short")
    os.chmod(ss_dir / "store.sqlite3", 0o644)
    with pytest.raises(VaultError, match="private"):
        Vault(ss_dir, KEY)
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    with pytest.raises(VaultError, match="no vault file"):
        Vault(other, KEY)
    foreign = other / "store.sqlite3"
    with sqlite3.connect(foreign) as conn:
        conn.execute("CREATE TABLE x (a)")
    os.chmod(foreign, 0o600)
    with pytest.raises(VaultError, match="not a vault"):
        Vault(other, KEY, create=True)


def test_a_new_vault_has_the_secrets_service_schema(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "v", KEY, create=True)
    vault.create_folder("a")
    vault.put("a", "b", "c")
    assert Vault(tmp_path / "v", KEY).get("a", "b") == "c"
    with sqlite3.connect(tmp_path / "v" / "store.sqlite3") as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_schema")}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert {"settings", "folders", "entries", "tokens", "admin_tokens", "acl_tokens"} <= tables
    assert {"audit", "tokens_issuer", "acl_tokens_issuer"} <= tables
    assert version == 3
    assert (tmp_path / "v").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "v" / "store.sqlite3").stat().st_mode & 0o777 == 0o600


def test_bad_names_and_missing_things(ss_dir: Path) -> None:
    vault = Vault(ss_dir, KEY)
    for bad in ("", " x", "a//b", "a/../b", "*", "a/*", "x" * 129, "bad\x00"):
        with pytest.raises(ValueError, match=r"invalid|wildcard"):
            vault.create_folder(bad)
    with pytest.raises(VaultNotFound):
        vault.get("nope", "x")
    with pytest.raises(VaultNotFound):
        vault.get("demo", "nope")
    with pytest.raises(VaultNotFound):
        vault.put("nope", "x", "y")
    with pytest.raises(ValueError, match="oversized"):
        vault.put("demo", "big", "x" * (64 * 1024 + 1))


def test_a_tampered_value_fails_its_check(ss_dir: Path) -> None:
    with sqlite3.connect(ss_dir / "store.sqlite3") as conn:
        a, b = conn.execute("SELECT rowid, value FROM entries LIMIT 2").fetchall()
        conn.execute("UPDATE entries SET value = ? WHERE rowid = ?", (b[1], a[0]))
    vault = Vault(ss_dir, KEY)
    pairs = [(f, n) for f in vault.folders() for n in vault.names(f)]
    failures = 0
    for folder, name in pairs:
        try:
            vault.get(folder, name)
        except VaultError:
            failures += 1
    assert failures >= 1


def test_search_names_never_values(ss_dir: Path) -> None:
    vault = Vault(ss_dir, KEY)
    folders, items, more = vault.search("DEMO")
    assert folders == ["demo", "demo/child"]
    assert items == []
    assert not more
    assert vault.search("backup")[1] == [("infra", "backup/password")]
    assert vault.search("demo/child/nes")[1] == [("demo/child", "nested")]
    assert vault.search("synthetic") == ([], [], False)
    assert vault.search("i", readable=lambda f: f == "infra")[0] == ["infra"]
    assert vault.search("diary", items=False)[1] == []
    with pytest.raises(ValueError, match="invalid search"):
        vault.search("   ")


def test_token_rows_keep_reach_life_and_issuer(ss_dir: Path) -> None:
    rows = {r.id: r for r in Vault(ss_dir, KEY).token_rows()}
    t = {k: v["id"] for k, v in META["tokens"].items()}
    assert len(rows) == len(t)
    read = rows[t["read_demo"]]
    assert (read.kind, read.folders, read.access, read.expires_at) == (
        "agent",
        ("demo",),
        "read",
        None,
    )
    assert read.digest == bearer_digest(META["tokens"]["read_demo"]["token"])
    assert read.label == "read demo"
    assert rows[t["rw_all"]].folders is None
    assert rows[t["rw_all"]].expires_at == 1_800_000_000 + 24 * 3600
    assert rows[t["write_infra"]].folders == ("demo", "infra")
    policy = rows[t["policy"]]
    assert (policy.kind, policy.default, policy.rules) == (
        "policy",
        "read",
        (("infra", "read_write"), ("private", "none")),
    )
    assert rows[t["policy_nodefault"]].default is None
    assert rows[t["admin"]].kind == "admin"
    child = rows[t["child"]]
    assert child.issuer == t["admin"]
    assert rows[t["revoked"]].revoked_at == META["clock"]
    assert rows[t["admin2"]].revoked_at is not None
    assert rows[t["child2"]].revoked_at is not None
    assert rows[t["child2"]].issuer == t["admin2"]


def test_a_tampered_token_row_stops_the_read(ss_dir: Path) -> None:
    token = META["tokens"]["read_demo"]["id"]
    with sqlite3.connect(ss_dir / "store.sqlite3") as conn:
        conn.execute("UPDATE tokens SET expires_at = 1 WHERE id = ?", (token,))
    with pytest.raises(VaultError, match="seal"):
        Vault(ss_dir, KEY).token_rows()


def test_widening_a_scope_breaks_its_seal(ss_dir: Path) -> None:
    t = META["tokens"]
    with sqlite3.connect(ss_dir / "store.sqlite3") as conn:
        wide = conn.execute("SELECT scope FROM tokens WHERE id = ?", (t["rw_all"]["id"],))
        conn.execute(
            "UPDATE tokens SET scope = ? WHERE id = ?", (wide.fetchone()[0], t["read_demo"]["id"])
        )
    with pytest.raises(VaultError):
        Vault(ss_dir, KEY).token_rows()
