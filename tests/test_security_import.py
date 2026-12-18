"""The import of Secrets Service tokens: each becomes a principal with the same reach."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mvd.app import DOMAINS, build_core
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.security import actions
from mvd.security.actions import folder_scope
from mvd.security.importer import ImportError_, policy_grants, run_import
from mvd.security.vault import Vault

FIXTURES = Path(__file__).parent / "fixtures" / "security"
KEY = bytes(range(32))
TOKENS = json.loads((FIXTURES / "ss-vault-v3.json").read_text())["tokens"]
FOLDERS = ("demo", "demo/child", "infra", "private", "other")


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURES / "ss-vault-v3.sqlite3", directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return Vault(directory, KEY)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", domains=DOMAINS)
    yield built
    built.store.close()


def imported(core: Core, name: str) -> Principal:
    """The principal the fixture token ``name`` became."""
    found = core.identities.by_name("vault-" + TOKENS[name]["id"][:8])
    assert found is not None
    return found


def rights(core: Core, name: str) -> dict[str, set[str]]:
    """What the imported token named ``name`` in the fixture may do, per folder; its
    secret must authenticate (use tokens that never expire)."""
    who = core.identities.authenticate(TOKENS[name]["token"])
    assert who is not None
    assert who == imported(core, name)
    out: dict[str, set[str]] = {}
    for folder in FOLDERS:
        got = set()
        if core.permissions.allowed(who, actions.SECRET_READ, folder_scope(folder)):
            got.add("read")
        if core.permissions.allowed(who, actions.SECRET_WRITE, folder_scope(folder)):
            got.add("write")
        out[folder] = got
    return out


def test_a_dry_run_counts_and_writes_nothing(core: Core, vault: Vault) -> None:
    report = run_import(core, vault)
    assert not report.applied
    assert report.tokens == {"admin": 2, "agent": 5, "policy": 3}
    assert report.grants > 0
    assert core.identities.by_name("vault") is None
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM vault_token").fetchone()[0] == 0
    # Counts only: nothing that names a token, a label or a folder.
    text = json.dumps(report.to_json())
    assert all(t["id"][:8] not in text for t in TOKENS.values())


def test_tokens_keep_their_reach(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    none: set[str] = set()
    read, both = {"read"}, {"read", "write"}
    assert rights(core, "read_demo") == {
        "demo": read,
        "demo/child": read,
        "infra": none,
        "private": none,
        "other": none,
    }
    # A policy: default read, infra read and write, private nothing (also future folders).
    assert rights(core, "policy") == {
        "demo": read,
        "demo/child": read,
        "infra": both,
        "private": none,
        "other": read,
    }


def test_writers_make_subfolders_and_only_admins_make_top_folders(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    # These two tokens expire in the fixture: look them up by name, not by their secret.
    everywhere = imported(core, "rw_all")
    infra = imported(core, "write_infra")
    admin = imported(core, "admin")
    create = actions.FOLDER_CREATE
    # Folder creation is checked on the parent: None is a new top-level folder.
    assert core.permissions.allowed(everywhere, create, folder_scope("demo"))
    assert core.permissions.allowed(everywhere, create, folder_scope("private"))
    assert not core.permissions.allowed(everywhere, create, None)
    assert core.permissions.allowed(infra, create, folder_scope("infra"))
    assert not core.permissions.allowed(infra, create, folder_scope("private"))
    assert not core.permissions.allowed(infra, create, None)
    assert core.permissions.allowed(admin, create, None)


def test_admin_tokens_manage_but_never_see_values(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    admin = core.identities.authenticate(TOKENS["admin"]["token"])
    assert admin is not None
    assert core.permissions.allowed(admin, actions.TOKEN_MANAGE, None)
    assert core.permissions.allowed(admin, actions.FOLDER_CREATE, folder_scope("demo"))
    assert not core.permissions.allowed(admin, actions.SECRET_READ, folder_scope("demo"))
    assert rights(core, "admin") == {f: set() for f in FOLDERS}


def test_revoked_tokens_stay_revoked_and_expiry_is_kept(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    for name in ("revoked", "admin2", "child2"):
        assert core.identities.authenticate(TOKENS[name]["token"]) is None
    rows = {r.id: r for r in vault.token_rows()}
    with core.store.reading() as conn:
        stored = dict(
            conn.execute(
                "SELECT v.ss_id, t.expires_at FROM vault_token v JOIN token t ON t.id = v.token"
            ).fetchall()
        )
    assert len(stored) == len(rows)
    for ss_id, expires in stored.items():
        want = rows[ss_id].expires_at
        if want is None:
            assert expires is None
        else:
            assert datetime.fromisoformat(expires) == datetime.fromtimestamp(want, UTC)


def test_issuers_and_kinds_are_kept(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    with core.store.reading() as conn:
        kinds = dict(conn.execute("SELECT ss_id, kind FROM vault_token").fetchall())
        issuer = conn.execute(
            "SELECT issuer FROM vault_token WHERE ss_id = ?", (TOKENS["child"]["id"],)
        ).fetchone()[0]
    assert kinds[TOKENS["admin"]["id"]] == "admin"
    assert kinds[TOKENS["policy"]["id"]] == "policy"
    assert issuer == TOKENS["admin"]["id"]


def test_the_import_runs_once_and_is_audited(core: Core, vault: Vault) -> None:
    run_import(core, vault, apply=True)
    with pytest.raises(ImportError_, match="once"):
        run_import(core, vault, apply=True)
    entries = [e for e in core.audit.entries() if e.action == actions.TOKEN_MANAGE]
    assert len(entries) == 1
    assert "vault import" in entries[0].target


def test_a_name_in_use_stops_the_import_before_any_write(core: Core, vault: Vault) -> None:
    from mvd.core.identity import Kind

    core.identities.add("vault-" + TOKENS["policy"]["id"][:8], Kind.AGENT)
    with pytest.raises(ImportError_, match="in use"):
        run_import(core, vault, apply=True)
    assert core.identities.by_name("vault") is None


def test_an_existing_vault_name_is_never_reused(core: Core, vault: Vault) -> None:
    from mvd.core.identity import Kind

    someone = core.identities.add("vault", Kind.PERSON)
    with pytest.raises(ImportError_, match="vault"):
        run_import(core, vault, apply=True)
    assert core.permissions.grants(someone) == []
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM vault_token").fetchone()[0] == 0


def test_a_policy_core_cannot_hold_is_refused_in_the_dry_run(
    core: Core, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.security import importer

    rules = tuple((f"f{i}", "none") for i in range(51))
    real = importer.plan_for

    def wide(row: object, tops: tuple[str, ...] = ()) -> importer.TokenPlan:
        plan = real(row, tops)  # type: ignore[arg-type]
        if plan.row.kind == "policy":
            plan.grants = importer.policy_grants("read", rules, tops)
        return plan

    monkeypatch.setattr(importer, "plan_for", wide)
    with pytest.raises(ImportError_, match="more than 50"):
        run_import(core, vault)
    assert core.identities.by_name("vault") is None


def test_a_tampered_row_stops_the_import(core: Core, vault: Vault) -> None:
    with sqlite3.connect(vault.path) as conn:
        conn.execute("UPDATE tokens SET access = 'read_write' WHERE access = 'read'")
    with pytest.raises(Exception, match=r"(?i)seal|integrity"):
        run_import(core, vault, apply=True)
    assert core.identities.by_name("vault") is None


def test_policy_grants_mirror_the_most_specific_rule() -> None:
    plans = policy_grants("read", (("a", "none"), ("a/b", "read"), ("c", "read_write")))
    reads = {(g.scope, g.excluded) for g in plans if g.pattern == actions.SECRET_READ}
    writes = {(g.scope, g.excluded) for g in plans if g.pattern == actions.SECRET_WRITE}
    assert reads == {
        (None, (folder_scope("a"),)),
        (folder_scope("a/b"), ()),
        (folder_scope("c"), ()),
    }
    assert writes == {(folder_scope("c"), ())}
    # Writing everywhere: subfolders of each top folder, not new top folders.
    creates = {
        (g.scope, g.excluded)
        for g in policy_grants("read_write", (("a/b", "read"),), ("a", "c"))
        if g.pattern == actions.FOLDER_CREATE
    }
    assert creates == {(folder_scope("a"), (folder_scope("a/b"),)), (folder_scope("c"), ())}
    assert policy_grants(None, ()) == []
    # A denial below a rule that keeps the right is left out of every covering grant.
    nested = policy_grants("read", (("a", "read"), ("a/b", "none"), ("a/b/c", "read")))
    for grant in nested:
        if grant.pattern == actions.SECRET_READ and grant.scope in (None, folder_scope("a")):
            assert grant.excluded == (folder_scope("a/b"),)
    assert any(g.scope == folder_scope("a/b/c") and not g.excluded for g in nested)


def test_the_command_is_a_dry_run_unless_asked(
    tmp_path: Path, vault: Vault, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.cli import EXIT_OK, EXIT_UNREADABLE, main

    data = tmp_path / "cli-data"
    key = tmp_path / "key"
    key.write_bytes(KEY)
    os.chmod(key, 0o600)
    env = {"MVD_LANG": "en"}
    assert main(["security", "import", "--data", str(data)], env) == EXIT_UNREADABLE
    os.environ["MVD_VAULT_DIR"] = str(vault.directory)
    os.environ["MVD_VAULT_KEY_FILE"] = str(key)
    try:
        assert main(["security", "import", "--data", str(data)], env) == EXIT_OK
        assert "Dry run: 10 tokens" in capsys.readouterr().out
        assert main(["security", "import", "--data", str(data), "--apply"], env) == EXIT_OK
        assert "Imported 10 tokens" in capsys.readouterr().out
        assert main(["security", "import", "--data", str(data), "--apply"], env) == 1
    finally:
        del os.environ["MVD_VAULT_DIR"], os.environ["MVD_VAULT_KEY_FILE"]


def _reference(default: str | None, rules: dict[str, str], folder: str) -> str | None:
    """The Secrets Service answer: the most specific covering rule, else the default."""
    best = None
    for name in rules:
        if (folder == name or folder.startswith(name + "/")) and (
            best is None or len(name) > len(best)
        ):
            best = name
    return default if best is None else rules[best]


@pytest.mark.parametrize(
    ("default", "rules"),
    [
        ("read", {"a": "read", "a/b": "none", "a/b/c": "read"}),
        ("read_write", {"a": "read", "a/b": "none", "c": "write"}),
        (None, {"a": "read_write", "a/b": "read", "a/b/c": "none", "a/b/c/d": "write"}),
        ("none", {"a": "read", "a/b": "read_write"}),
        ("write", {"a/b": "none", "a": "read_write"}),
    ],
)
def test_policies_answer_like_the_secrets_service(
    core: Core, default: str | None, rules: dict[str, str]
) -> None:
    from mvd.core.identity import Kind

    who = core.identities.add("policy-check", Kind.AGENT)
    boss = core.identities.add("policy-boss", Kind.PERSON)
    for grant in policy_grants(default, tuple(rules.items()), ("a", "c", "z")):
        core.permissions.grant(
            who,
            by=boss,
            pattern=grant.pattern,
            scope=grant.scope,
            excluded=grant.excluded,
            bootstrap=True,
        )
    folders = ("a", "a/b", "a/b/c", "a/b/c/d", "a/b/c/d/e", "a/x", "c", "c/y", "z")
    for folder in folders:
        want = _reference(default, rules, folder) or "none"
        scope = folder_scope(folder)
        assert core.permissions.allowed(who, actions.SECRET_READ, scope) == (
            want in ("read", "read_write")
        ), folder
        assert core.permissions.allowed(who, actions.SECRET_WRITE, scope) == (
            want in ("write", "read_write")
        ), folder
