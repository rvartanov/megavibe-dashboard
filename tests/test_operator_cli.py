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
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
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

    grant = ("role", "--name", "reader", "--grant", "core.service.use@service:hub")
    assert op(data, *grant) == 0
    assert "1 grant" in capsys.readouterr().out
    assert op(data, *grant) == 0
    assert "0 grant" in capsys.readouterr().out
    assert op(data, *grant, "--grant", "core.service.read") == 0
    assert "1 grant" in capsys.readouterr().out


def test_connect_refuses_an_existing_agent_and_an_existing_file(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    taken = tmp_path / "taken"
    taken.write_text("keep")
    assert (
        op(data, "connect", "--role", "reader", "--agent", "one", "--token-file", str(taken)) == 1
    )
    assert taken.read_text() == "keep"
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip
    again = tmp_path / "again"
    assert (
        op(data, "connect", "--role", "reader", "--agent", "one", "--token-file", str(again)) == 1
    )
    assert not again.exists()
    assert op(data, "connect", "--role", "nope", "--agent", "two", "--token-file", str(again)) == 1
    # A name that only a role has: refused further on, and as clearly.
    assert (
        op(data, "connect", "--role", "reader", "--agent", "reader", "--token-file", str(again))
        == 1
    )
    assert not again.exists()
    err = capsys.readouterr().err
    assert "exists" in err
    assert "one-2 is free" in err
    assert "reader-2 is free" in err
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
    assert op(data, "role", "--name", "reader", "--grant", "no.such.action") == 1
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
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    args = (
        "connect",
        "--role",
        "reader",
        "--agent",
        "one",
        "--token-file",
        str(tmp_path / "t"),
    )
    assert op(data, *args, "--days", "0") == 1
    assert not (tmp_path / "t").exists()


def test_a_failed_write_keeps_nothing(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import errno
    import os

    from mvd.app import build_core

    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0

    def full(fd: int, data: bytes) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "write", full)
    token_file, secret_file = tmp_path / "tok", tmp_path / "sec"
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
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
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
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
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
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

    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    monkeypatch.setattr(AuditChain, "append", broken)
    token_file = tmp_path / "tok"
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
              str(token_file)) == 1  # fmt: skip
    assert not token_file.exists()
    monkeypatch.undo()
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
              str(token_file)) == 0  # fmt: skip


def test_renew_writes_a_new_token_and_ends_the_old_one(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core

    first, second = tmp_path / "one-token", tmp_path / "one-token-2"
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
              str(first)) == 0  # fmt: skip
    assert op(data, "renew", "--role", "reader", "--agent", "one", "--token-file",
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
    assert op(data, "role", "--name", "reader") == 0
    target = tmp_path / "token"
    assert op(data, "renew", "--role", "reader", "--agent", "nobody", "--token-file",
              str(target)) == 1  # fmt: skip
    assert "does not fill" in capsys.readouterr().err
    assert not target.exists()


def test_renew_issues_a_fresh_token_when_only_a_grace_period_token_is_left(
    data: Path, tmp_path: Path
) -> None:
    from mvd.app import build_core

    first, second, third = (tmp_path / n for n in ("t1", "t2", "t3"))
    assert op(data, "role", "--name", "reader", "--grant", "core.service.use@service:hub") == 0
    assert op(data, "connect", "--role", "reader", "--agent", "one", "--token-file",
              str(first)) == 0  # fmt: skip
    assert op(data, "renew", "--role", "reader", "--agent", "one", "--token-file",
              str(second)) == 0  # fmt: skip
    core = build_core(data)
    try:
        who = core.identities.authenticate(private(second))
        assert who is not None
        tid = next(str(t["id"]) for t in reversed(core.identities.tokens(who.id)))
        core.identities.revoke_token(tid)
    finally:
        core.store.close()
    assert op(data, "renew", "--role", "reader", "--agent", "one", "--token-file",
              str(third)) == 0  # fmt: skip
    core = build_core(data)
    try:
        assert core.identities.authenticate(private(third)) is not None
    finally:
        core.store.close()


# -- a service that exists: a new secret, off and on -------------------------------


@pytest.fixture
def hub(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """The first secret of a service named hub."""
    path = tmp_path / "first"
    assert op(data, "service", "--name", "hub", "--redirect-uri", HUB,
              "--secret-file", str(path)) == 0  # fmt: skip
    capsys.readouterr()
    return private(path)


def working(data: Path, *tried: str) -> list[bool]:
    from mvd.app import build_core
    from mvd.core.oauth import OAuthError

    core = build_core(data)
    try:
        service = core.oidc.service("hub")
        assert service is not None
        answers = []
        for secret in tried:
            try:
                core.oidc.authenticate_client(service.client_id, secret)
                answers.append(True)
            except OAuthError:
                answers.append(False)
        return answers
    finally:
        core.store.close()


def last_audit(data: Path) -> tuple[str, str, str]:
    from mvd.app import build_core

    core = build_core(data)
    try:
        entry = core.audit.recent(1)[0]
        return entry.action, entry.target, entry.outcome
    finally:
        core.store.close()


def test_a_new_secret_for_a_service(
    data: Path, tmp_path: Path, hub: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "second"
    args = ("service", "--name", "hub", "--new-secret", "--secret-file", str(path))
    before = last_audit(data)
    assert op(data, *args) == 0
    out = capsys.readouterr().out
    assert "stops working at once" in out
    assert "--apply" in out
    assert not path.exists()
    assert working(data, hub) == [True]
    assert last_audit(data) == before

    assert op(data, *args, "--apply") == 0
    said = capsys.readouterr()
    second = private(path)
    assert "stops working at once" in said.out
    assert second not in said.out + said.err
    assert working(data, hub, second) == [False, True]
    action, target, outcome = last_audit(data)
    assert (action, outcome) == ("core.service.manage", "ok")
    assert "service:hub" in target
    assert "rotate-secret via=cli" in target
    assert second not in target

    # The same file is not written over: it says so before anything else, and nothing changes.
    for more in ((), ("--apply",)):
        assert op(data, *args, *more) == 1
        assert capsys.readouterr().out == ""
    assert private(path) == second
    assert working(data, second) == [True]


def test_the_old_secret_works_for_the_time_you_choose(
    data: Path, tmp_path: Path, hub: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def new(name: str, *more: str) -> str:
        path = tmp_path / name
        assert op(data, "service", "--name", "hub", "--new-secret", "--secret-file", str(path),
                  "--apply", *more) == 0  # fmt: skip
        return private(path)

    second = new("second", "--grace-hours", "24")
    assert "works for 24 hours" in capsys.readouterr().out
    assert working(data, hub, second) == [True, True]
    assert "grace_hours=24" in last_audit(data)[1]
    third = new("third", "--grace-hours", "1")
    assert "from before that" in capsys.readouterr().out
    assert working(data, hub, second, third) == [False, True, True]


def test_a_service_goes_off_and_on(
    data: Path, tmp_path: Path, hub: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def switch(*args: str) -> str:
        assert op(data, "service", "--name", "hub", *args) == 0
        return capsys.readouterr().out

    assert "--apply" in switch("--off")
    assert working(data, hub) == [True]
    assert "is off now" in switch("--off", "--apply")
    assert "disable via=cli" in last_audit(data)[1]
    assert working(data, hub) == [False]
    # Whatever is asked of a service that is off, it says so.
    assert "nobody can sign in" in switch("--off", "--apply")
    assert "nobody can sign in" in switch(
        "--redirect-uri", HUB, "--secret-file", str(tmp_path / "x")
    )
    second = tmp_path / "second"
    assert "nobody can sign in" in switch("--new-secret", "--secret-file", str(second), "--apply")
    late = ("service", "--name", "hub", "--new-secret", "--secret-file", str(tmp_path / "y"),
            "--grace-hours", "1", "--apply")  # fmt: skip
    assert op(data, *late) == 1
    assert "nobody can sign in" in capsys.readouterr().err
    assert not (tmp_path / "y").exists()

    on = switch("--on")
    assert "--apply" in on
    assert "last secret works again" in on
    assert working(data, private(second)) == [False]
    assert "is on now" in switch("--on", "--apply")
    assert "enable via=cli" in last_audit(data)[1]
    assert working(data, hub, private(second)) == [False, True]
    assert "already" in switch("--on", "--apply")


@pytest.mark.parametrize(
    "args",
    [
        ("--new-secret", "--apply"),
        ("--new-secret", "--secret-file", "F", "--grace-hours", "169", "--apply"),
        ("--new-secret", "--secret-file", "F", "--grace-hours", "-1", "--apply"),
        ("--new-secret", "--secret-file", "F", "--redirect-uri", HUB, "--apply"),
        ("--off", "--secret-file", "F", "--apply"),
        ("--on", "--grace-hours", "0", "--apply"),
        ("--secret-file", "F"),
        ("--secret-file", "F", "--redirect-uri", HUB, "--apply"),
    ],
)
def test_what_does_not_go_together_changes_nothing(
    data: Path, tmp_path: Path, hub: str, args: tuple[str, ...]
) -> None:
    file = tmp_path / "F"
    given = [str(file) if a == "F" else a for a in args]
    assert op(data, "service", "--name", "hub", *given) == 1
    assert not file.exists()
    assert working(data, hub) == [True]


def test_only_a_service_that_can_hold_a_secret_gets_one(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "F"
    new = ("--new-secret", "--secret-file", str(file), "--apply")
    assert op(data, "service", "--name", "nowhere", *new) == 1
    assert op(data, "service", "--name", "fwd", "--forward", "--redirect-uri",
              "https://f.example.test/_mvd/callback") == 0  # fmt: skip
    assert op(data, "service", "--name", "fwd", *new) == 1
    assert "proxy" in capsys.readouterr().err
    assert op(data, "service", "--name", "hub", "--no-secret", "--redirect-uri", HUB) == 0
    assert op(data, "service", "--name", "hub", *new, "--grace-hours", "2") == 1
    assert not file.exists()
    assert op(data, "service", "--name", "hub", *new) == 0
    assert "first secret" in capsys.readouterr().out
    assert working(data, private(file)) == [True]


def test_changing_a_service_needs_the_right(
    data: Path, tmp_path: Path, hub: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core
    from mvd.core.identity import Kind

    core = build_core(data)
    try:
        core.identities.add("person-b", Kind.PERSON)
    finally:
        core.store.close()
    file = tmp_path / "F"
    for args in (("--off",), ("--new-secret", "--secret-file", str(file))):
        for more in ((), ("--apply",)):
            assert op(data, "service", "--name", "hub", *args, *more, admin="person-b") == 1
            said = capsys.readouterr()
            assert "not allowed" in said.err
            assert said.out == ""
            action, target, outcome = last_audit(data)
            assert (action, outcome) == ("core.service.manage", "denied")
            assert ("disable" if args == ("--off",) else "rotate-secret") in target
    # It does not learn which services there are.
    assert op(data, "service", "--name", "nowhere", "--off", admin="person-b") == 1
    assert "not allowed" in capsys.readouterr().err
    assert not file.exists()
    assert working(data, hub) == [True]


def test_a_change_that_needs_an_approval_changes_nothing(
    data: Path, hub: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import build_core
    from mvd.core.identity import Kind
    from mvd.core.permissions import Mode

    core = build_core(data)
    try:
        admin = core.identities.by_name("admin-a")
        assert admin is not None
        who = core.identities.add("person-c", Kind.PERSON)
        core.permissions.grant(
            who, by=admin, pattern="core.service.manage", mode=Mode.APPROVE, scope="service:hub"
        )
    finally:
        core.store.close()
    before = last_audit(data)
    assert op(data, "service", "--name", "hub", "--off", admin="person-c") == 1
    assert "needs an approval" in capsys.readouterr().err
    assert last_audit(data) == before
    assert op(data, "service", "--name", "hub", "--off", "--apply", admin="person-c") == 1
    assert "needs an approval" in capsys.readouterr().err
    assert last_audit(data)[2] == "pending"
    assert working(data, hub) == [True]


def test_going_on_says_nothing_of_a_secret_where_there_is_none(
    data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert op(data, "service", "--name", "hub", "--no-secret", "--redirect-uri", HUB) == 0
    assert op(data, "service", "--name", "hub", "--off", "--apply") == 0
    capsys.readouterr()
    assert op(data, "service", "--name", "hub", "--on") == 0
    assert "secret" not in capsys.readouterr().out
