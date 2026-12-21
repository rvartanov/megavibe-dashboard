"""``mvd operator``: services, roles and agents set up on the machine, audited."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from mvd import cli

EN = {"MVD_LANG": "en"}
HUB = "https://hub.example.test/_mvd/callback"


@pytest.fixture
def data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    path = tmp_path / "data"
    assert cli.main(["init", "--data", str(path), "--admin", "admin-a"], EN) == 0
    capsys.readouterr()
    return path


def op(data: Path, *args: str, admin: str = "admin-a") -> int:
    return cli.main(["operator", args[0], "--data", str(data), "--admin", admin, *args[1:]], EN)


def private(path: Path) -> str:
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    return path.read_text().strip()


def test_hub_setup_end_to_end(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core

    secret_file = tmp_path / "hub-secret"
    token_file = tmp_path / "one-token"
    assert op(data, "service", "--name", "hub", "--redirect-uri", HUB, "--secret-file",
              str(secret_file)) == 0  # fmt: skip
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip
    out = capsys.readouterr().out
    secret, token = private(secret_file), private(token_file)
    # Never on the screen.
    assert secret not in out
    assert token not in out
    core = build_core(data)
    try:
        service = core.oidc.service("hub")
        assert service is not None
        assert service.redirect_uris == (HUB,)
        assert core.oidc.authenticate_client(service.client_id, secret) is not None
        who = core.identities.authenticate(token)
        assert who is not None
        assert who.name == "one"
        assert who.assignment is not None
        assert core.permissions.allowed(who, "core.service.use", "service:hub")
        assert not core.permissions.allowed(who, "core.service.use", "service:other")
        mine = [e for e in core.audit.recent(50) if "via=cli" in e.target]
        assert sorted(e.action for e in mine) == [
            "core.grant.manage",
            "core.role.manage",
            "core.role.manage",
            "core.service.manage",
        ]
        assert sum("connect name=one" in e.target for e in mine) == 1
        admin = core.identities.by_name("admin-a")
        assert admin is not None
        assert all(e.actor == admin.actor for e in mine)
        assert all(e.outcome == "ok" for e in mine)
    finally:
        core.store.close()


def test_runs_again_without_changing_anything(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_file = tmp_path / "s"
    args = ("service", "--name", "hub", "--redirect-uri", HUB, "--secret-file", str(secret_file))
    assert op(data, *args) == 0
    first = secret_file.read_text()
    assert op(data, *args) == 0  # exists with the same addresses
    assert secret_file.read_text() == first
    assert "exists" in capsys.readouterr().out
    other = ("service", "--name", "hub", "--redirect-uri", "https://x.example.test/cb",
             "--secret-file", str(tmp_path / "t"))  # fmt: skip
    assert op(data, *other) == 1
    assert not (tmp_path / "t").exists()

    grant = ("role", "--name", "one", "--grant", "core.service.use@service:hub")
    assert op(data, *grant) == 0
    assert "1 grant" in capsys.readouterr().out
    assert op(data, *grant) == 0
    assert "0 grant" in capsys.readouterr().out
    assert op(data, *grant, "--grant", "core.service.read") == 0
    assert "1 grant" in capsys.readouterr().out


def test_connect_refuses_an_existing_agent_and_an_existing_file(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    taken = tmp_path / "taken"
    taken.write_text("keep")
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file", str(taken)) == 1
    assert taken.read_text() == "keep"
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip
    again = tmp_path / "again"
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file", str(again)) == 1
    assert not again.exists()
    assert op(data, "connect", "--role", "nope", "--agent", "two", "--token-file", str(again)) == 1
    assert not again.exists()
    err = capsys.readouterr().err
    assert "exists" in err
    assert "no role" in err


def test_only_what_the_person_could_do_in_the_browser(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core
    from mvd.core.identity import Kind

    core = build_core(data)
    try:
        admin = core.identities.by_name("admin-a")
        assert admin is not None
        core.identities.add("person-b", Kind.PERSON)
        core.identities.add("agent-c", Kind.AGENT)
    finally:
        core.store.close()
    secret_file = tmp_path / "s"
    service = ("service", "--name", "hub", "--redirect-uri", HUB, "--secret-file", str(secret_file))
    # A person without rights: refused, audited, no file left behind.
    assert op(data, *service, admin="person-b") == 1
    assert not secret_file.exists()
    assert "not allowed" in capsys.readouterr().err
    # An agent or an unknown name never runs these steps.
    assert op(data, *service, admin="agent-c") == 1
    assert op(data, *service, admin="nobody") == 1
    core = build_core(data)
    try:
        assert core.oidc.service("hub") is None
        denied = [e for e in core.audit.recent(50) if e.outcome == "denied"]
        assert [e.action for e in denied] == ["core.service.manage"]
    finally:
        core.store.close()


def test_a_grant_the_person_does_not_hold_is_refused(
    data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert op(data, "role", "--name", "one", "--grant", "no.such.action") == 1
    assert op(data, "role", "--name", "two", "--grant", "core.service.use@") == 1
    assert "Not a grant" in capsys.readouterr().err


def test_secret_file_rules(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ("service", "--name", "hub", "--redirect-uri", HUB)
    assert op(data, *base) == 1
    assert "--secret-file" in capsys.readouterr().err
    assert op(data, *base, "--no-secret", "--secret-file", str(tmp_path / "s")) == 1
    assert not (tmp_path / "s").exists()
    assert op(data, *base, "--no-secret") == 0


def test_bad_days(data: Path, tmp_path: Path) -> None:
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    args = ("connect", "--role", "one", "--agent", "one", "--token-file", str(tmp_path / "t"))
    assert op(data, *args, "--days", "0") == 1
    assert not (tmp_path / "t").exists()


def test_a_failed_write_keeps_nothing(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import errno
    import os

    from mvd.app import build_core

    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0

    def full(fd: int, data: bytes) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "write", full)
    token_file, secret_file = tmp_path / "tok", tmp_path / "sec"
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 1  # fmt: skip
    assert op(data, "service", "--name", "hub", "--redirect-uri", HUB, "--secret-file",
              str(secret_file)) == 1  # fmt: skip
    assert "undone" in capsys.readouterr().err
    assert not token_file.exists()
    assert not secret_file.exists()
    monkeypatch.undo()
    core = build_core(data)
    try:
        assert core.identities.by_name("one") is None
        assert core.oidc.service("hub") is None
        failed = [e for e in core.audit.recent(50) if e.outcome == "failed"]
        assert sorted(e.action for e in failed) == ["core.role.manage", "core.service.manage"]
    finally:
        core.store.close()
    # Nothing in the way of doing it again.
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip


def test_short_writes_are_completed_and_no_progress_fails(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os

    from mvd.app import build_core

    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, b: real(fd, bytes(b[:3])))
    secret_file = tmp_path / "sec"
    assert op(data, "service", "--name", "hub", "--redirect-uri", HUB, "--secret-file",
              str(secret_file)) == 0  # fmt: skip
    secret = private(secret_file)
    core = build_core(data)
    try:
        service = core.oidc.service("hub")
        assert service is not None
        assert core.oidc.authenticate_client(service.client_id, secret) is not None
    finally:
        core.store.close()

    monkeypatch.setattr(os, "write", lambda fd, b: 0)
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 1  # fmt: skip
    assert not token_file.exists()
    assert "undone" in capsys.readouterr().err


def test_a_failed_commit_after_the_write_removes_the_file(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.core.audit import AuditChain

    real = AuditChain.append

    def broken(self: AuditChain, actor: str, action: str, target: str, outcome: str) -> object:
        if outcome == "ok" and "connect name=one" in target:
            raise OSError(28, "No space left on device")
        return real(self, actor, action, target, outcome)

    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    monkeypatch.setattr(AuditChain, "append", broken)
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 1  # fmt: skip
    assert not token_file.exists()
    monkeypatch.undo()
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip


def test_renew_writes_a_new_token_and_ends_the_old_one(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core

    first, second = tmp_path / "one-token", tmp_path / "one-token-2"
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(first)) == 0  # fmt: skip
    assert op(data, "renew", "--role", "one", "--agent", "one", "--token-file",
              str(second), "--grace-hours", "0") == 0  # fmt: skip
    out = capsys.readouterr().out
    old, new = private(first), private(second)
    assert new not in out
    core = build_core(data)
    try:
        assert core.identities.authenticate(old) is None
        who = core.identities.authenticate(new)
        assert who is not None
        assert who.name == "one"
        assert who.assignment is not None  # same assignment, so the role's grants
        renewals = [e for e in core.audit.entries() if "renew principal=" in str(e)]
        assert renewals
        assert all(new not in str(e) for e in core.audit.entries())
    finally:
        core.store.close()


def test_renew_refuses_an_agent_that_does_not_fill_the_role(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert op(data, "role", "--name", "one") == 0
    target = tmp_path / "token"
    assert op(data, "renew", "--role", "one", "--agent", "nobody", "--token-file",
              str(target)) == 1  # fmt: skip
    assert "does not fill" in capsys.readouterr().err
    assert not target.exists()


def test_renew_issues_a_fresh_token_when_only_a_grace_period_token_is_left(
    data: Path, tmp_path: Path
) -> None:
    from mvd.app import build_core

    first, second, third = (tmp_path / n for n in ("t1", "t2", "t3"))
    assert op(data, "role", "--name", "one", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "one", "--agent", "one", "--token-file",
              str(first)) == 0  # fmt: skip
    assert op(data, "renew", "--role", "one", "--agent", "one", "--token-file",
              str(second)) == 0  # fmt: skip
    core = build_core(data)
    try:
        who = core.identities.authenticate(private(second))
        assert who is not None
        tid = next(str(t["id"]) for t in reversed(core.identities.tokens(who.id)))
        core.identities.revoke_token(tid)
    finally:
        core.store.close()
    assert op(data, "renew", "--role", "one", "--agent", "one", "--token-file",
              str(third)) == 0  # fmt: skip
    core = build_core(data)
    try:
        assert core.identities.authenticate(private(third)) is not None
    finally:
        core.store.close()
