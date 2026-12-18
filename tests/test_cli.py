"""The mvd command: --version and audit verify, in both languages."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mvd import __version__, cli
from mvd.core import audit
from mvd.core.audit import AuditChain
from mvd.core.storage import Store

EN = {"MVD_LANG": "en"}
NL = {"MVD_LANG": "nl"}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state" / "gateway.db"
    with Store(path, [audit.SCHEMA]) as store:
        chain = AuditChain(store)
        for n in range(3):
            chain.append("person:demo", "thing.label.set", f"thing:example-host-{n}", "ok")
    return path


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"], EN)
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"mvd {__version__}"


def test_language_from_env() -> None:
    assert cli.language_from_env({"LANG": "nl_NL.UTF-8"}) == "nl"
    assert cli.language_from_env({"MVD_LANG": "en", "LANG": "nl_NL.UTF-8"}) == "en"
    assert cli.language_from_env({}) == "en"


def test_audit_verify_an_intact_chain(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["audit", "verify", str(db)], EN) == cli.EXIT_OK
    assert "intact: 3 entries" in capsys.readouterr().out
    assert cli.main(["audit", "verify", str(db)], NL) == cli.EXIT_OK
    assert "heel: 3 regels" in capsys.readouterr().out


def test_audit_verify_finds_a_cut_tail_with_a_checkpoint(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with Store(db, [audit.SCHEMA]) as store:
        head = AuditChain(store).head()
    checkpoint = tmp_path / "checkpoint.json"
    checkpoint.write_text(json.dumps(head.to_json()), encoding="utf-8")
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = 3")
    conn.commit()
    conn.close()
    assert cli.main(["audit", "verify", str(db)], EN) == cli.EXIT_OK
    capsys.readouterr()
    code = cli.main(["audit", "verify", str(db), "--checkpoint", str(checkpoint)], NL)
    assert code == cli.EXIT_PROBLEMS
    out = capsys.readouterr().out
    assert "weggeknipt" in out
    assert "niet heel" in out


def test_audit_verify_does_not_create_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.db"
    assert cli.main(["audit", "verify", str(missing)], EN) == cli.EXIT_UNREADABLE
    assert not missing.exists()
    assert "Cannot read" in capsys.readouterr().err


def test_audit_verify_refuses_a_bad_checkpoint(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"count": "three"}', encoding="utf-8")
    code = cli.main(["audit", "verify", str(db), "--checkpoint", str(bad)], EN)
    assert code == cli.EXIT_UNREADABLE
    assert "checkpoint" in capsys.readouterr().err


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([], EN) == cli.EXIT_UNREADABLE
    assert "usage: mvd" in capsys.readouterr().out


def test_init_creates_one_admin_and_prints_a_working_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core

    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], EN) == 0
    token = capsys.readouterr().out.strip().splitlines()[-1]
    assert cli.main(["init", "--data", str(data), "--admin", "admin-b"], EN) == 1
    core = build_core(data)
    try:
        who = core.identities.authenticate(token)
        assert who is not None
        assert who.name == "admin-a"
        assert core.permissions.allowed(who, "core.grant.manage")
    finally:
        core.store.close()


def test_gateway_option_errors_are_translated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        "serve",
        "--data",
        str(tmp_path / "data"),
        "--vault-compat-host",
        "vault.example.test:8473",
    ]
    assert cli.main(args, NL) == cli.EXIT_UNREADABLE
    assert "ze vragen --vault-compat" in capsys.readouterr().err
    both = [*args, "--vault-compat", "127.0.0.1:18471"]
    assert cli.main(both, NL) == cli.EXIT_UNREADABLE
    assert "allebei" in capsys.readouterr().err
    assert cli.main(both, EN) == cli.EXIT_UNREADABLE
    assert "give both" in capsys.readouterr().err
