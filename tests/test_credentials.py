"""Sign-in with a password and an authenticator code (ADR 0010). Synthetic data only."""

from __future__ import annotations

import base64
import contextlib
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.credentials import (
    LOCK_FAILURES,
    TICKET_COOKIE,
    TOTP_STEP,
    CredentialError,
    LastSecondStepError,
    SignInFailed,
    totp_code,
)
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import SessionError

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
PASSWORD = "correct horse battery"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def browser(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=MVD)


class Phone:
    """An authenticator app: the shared secret and a clock that moves a step per code."""

    def __init__(self, core: Core, secret: str) -> None:
        self.secret = base64.b32decode(secret + "=" * (-len(secret) % 8))
        self.step = int(time.time()) // TOTP_STEP - 1
        self.core = core

    def code(self) -> str:
        # Each code a fresh step (one step either side is allowed), so codes never repeat.
        self.step += 1
        now = self.step * TOTP_STEP + 1
        self.core.credentials._clock = lambda: now
        return totp_code(self.secret, self.step)


def ready(core: Core, name: str = "person-a") -> tuple[Principal, Phone]:
    """A person with a confirmed authenticator and a password."""
    who = core.identities.add(name, Kind.PERSON)
    secret, uri = core.credentials.totp_begin(who)
    assert uri.startswith("otpauth://totp/MVD:person-a?") or name != "person-a"
    phone = Phone(core, secret)
    core.credentials.totp_confirm(who, phone.code())
    core.credentials.set_password(who, PASSWORD)
    return who, phone


def give_passkey(core: Core, who: Principal, tag: str = "a") -> None:
    """A stored passkey row (the WebAuthn checks are tested in test_passkeys.py)."""
    token_id, _ = core.identities.issue_token(who.id, "passkey: test", 1)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"pk_{tag}",
                who.id,
                f"cred-{tag}",
                b"key",
                who.id.encode(),
                "mvd.example.test",
                "Test",
                token_id,
                "2026-01-01T00:00:00Z",
            ),
        )


def test_a_password_needs_an_authenticator_first(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    with pytest.raises(CredentialError):
        core.credentials.set_password(who, PASSWORD)
    with pytest.raises(CredentialError):
        core.credentials.set_password(who, "short")


def test_an_authenticator_setup_survives_a_reload(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    first = core.credentials.totp_begin(who)
    assert core.credentials.totp_begin(who) == first
    assert core.credentials.status(who).totp_setup
    phone = Phone(core, first[0])
    with pytest.raises(CredentialError):
        core.credentials.totp_confirm(who, "000000" if phone.code() != "000000" else "111111")
    core.credentials.totp_confirm(who, phone.code())
    status = core.credentials.status(who)
    assert status.totp
    assert not status.totp_setup
    assert not status.password


def test_password_and_code_give_a_strong_session(core: Core) -> None:
    who, phone = ready(core)
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", "wrong password!")
    ticket, found, _ = core.credentials.check_password("person-a", PASSWORD)
    assert found.id == who.id
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, "12345")
    code = phone.code()
    sid, person, _ = core.credentials.second_step(ticket, code)
    assert person.id == who.id
    live = core.sessions.lookup(sid)
    assert live is not None
    assert live.strong
    # The ticket is spent, and the same code does not work twice.
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, phone.code())
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, code)


def test_unknown_names_agents_and_blocked_people_fail_alike(core: Core) -> None:
    who, _ = ready(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    for name in ("nobody", agent.name):
        with pytest.raises(SignInFailed):
            core.credentials.check_password(name, PASSWORD)
    core.identities.set_active(who.id, False)
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", PASSWORD)
    with pytest.raises(CredentialError):
        core.credentials.totp_begin(agent)


def test_a_person_is_locked_after_repeated_failures(core: Core) -> None:
    ready(core)
    for _ in range(LOCK_FAILURES):
        with pytest.raises(SignInFailed):
            core.credentials.check_password("person-a", "wrong password!")
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", PASSWORD)  # right, but locked


def test_a_ticket_allows_only_a_few_tries(core: Core) -> None:
    _, phone = ready(core)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    for _ in range(5):
        with pytest.raises(SignInFailed):
            core.credentials.second_step(ticket, "000000")
    # The ticket is used up after 5 tries (and the person is locked for a while).
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, phone.code())


def test_the_last_second_step_stays_while_a_password_is_set(core: Core) -> None:
    who, _ = ready(core)
    with pytest.raises(CredentialError):
        core.credentials.totp_remove(who)
    give_passkey(core, who)  # else the password is the last way to sign in
    core.credentials.remove_password(who)
    core.credentials.totp_remove(who)
    assert core.credentials.status(who) == type(core.credentials.status(who))(False, False, False)


def test_a_change_voids_tickets_waiting_for_a_second_step(core: Core) -> None:
    who, phone = ready(core)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    core.credentials.set_password(who, "another long password")
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, phone.code())


def test_a_password_changed_while_it_is_checked_gives_no_ticket(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    who, _ = ready(core)
    verify = core.credentials._verify

    def slow(*args: str) -> bool:
        right = verify(*args)
        core.credentials.set_password(who, "another long password")
        return right

    monkeypatch.setattr(core.credentials, "_verify", slow)
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", PASSWORD)
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM password_ticket").fetchone()[0] == 0


def test_the_ticket_goes_together_with_the_new_session(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else a new password in between would find neither, and the session would stay."""
    _, phone = ready(core)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    issue = core.identities.issue_token
    seen: list[int] = []

    def watched(*args: Any) -> tuple[str, str]:
        with contextlib.closing(sqlite3.connect(core.store.path)) as other:
            seen.append(other.execute("SELECT COUNT(*) FROM password_ticket").fetchone()[0])
        return issue(*args)

    monkeypatch.setattr(core.identities, "issue_token", watched)
    core.credentials.second_step(ticket, phone.code())
    assert seen == [1]  # for everyone else it is still there
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM password_ticket").fetchone()[0] == 0


def test_a_ticket_is_used_up_also_when_the_session_cannot_start(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, phone = ready(core)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise SessionError("no session")

    monkeypatch.setattr(core.credentials._sessions, "start", refuse)
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, phone.code())
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM password_ticket").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM password_token").fetchone()[0] == 0


def test_changing_the_password_ends_other_password_sessions(core: Core) -> None:
    who, phone = ready(core)
    sessions = []
    for _ in range(2):
        ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
        sessions.append(core.credentials.second_step(ticket, phone.code())[0])
    mine, other = sessions
    core.credentials.set_password(who, "another long password", keep_sid=mine)
    assert core.sessions.lookup(mine) is not None
    assert core.sessions.lookup(other) is None


def test_the_web_sign_in_needs_both_steps(core: Core) -> None:
    _, phone = ready(core)
    client = browser(core)
    wrong = client.post(
        "/api/core/session/password", json={"name": "person-a", "password": "nope"}, headers=ORIGIN
    )
    assert wrong.status_code == 401
    first = client.post(
        "/api/core/session/password",
        json={"name": "person-a", "password": PASSWORD},
        headers=ORIGIN,
    )
    assert first.status_code == 200
    assert first.json() == {"second_step": ["totp"]}
    assert TICKET_COOKIE in first.headers["set-cookie"]
    assert "Path=/;" in first.headers["set-cookie"]  # required by the __Host- prefix
    assert client.get("/api/core/me").status_code == 401  # no session from a password alone
    done = client.post("/api/core/session/second-step", json={"code": phone.code()}, headers=ORIGIN)
    assert done.status_code == 200
    assert client.get("/api/core/me").json()["name"] == "person-a"
    actions = [(e.action, e.outcome) for e in core.audit.entries()]
    assert ("core.session.start", "ok") in actions
    assert all(PASSWORD not in str(e) for e in core.audit.entries())


def test_the_account_api_counts_only_passkeys_that_work(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = browser(core)
    secret = core.sessions.new_link(who.id)
    client.post("/api/core/session/link", json={"secret": secret}, headers=ORIGIN)
    give_passkey(core, who, "a")
    give_passkey(core, who, "b")
    assert client.get("/api/core/account/sign-in").json()["passkeys"] == 2
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE token SET revoked_at = created_at"
            " WHERE id = (SELECT token FROM passkey WHERE id = 'pk_a')"
        )
    assert client.get("/api/core/account/sign-in").json()["passkeys"] == 1


def test_the_account_api_manages_password_and_authenticator(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = browser(core)
    secret = core.sessions.new_link(who.id)
    signed_in = client.post("/api/core/session/link", json={"secret": secret}, headers=ORIGIN)
    assert signed_in.status_code == 200
    assert client.get("/api/core/account/sign-in").json() == {
        "passkeys": 0,
        "password": False,
        "password_last": False,
        "totp": False,
        "totp_setup": False,
        "email": None,
        "email_pending": None,
        "mail": False,
    }
    refused = client.put("/api/core/account/password", json={"password": PASSWORD}, headers=ORIGIN)
    assert refused.status_code == 409
    setup = client.post("/api/core/account/totp", headers=ORIGIN).json()
    phone = Phone(core, setup["secret"])
    confirm = client.post(
        "/api/core/account/totp/confirm", json={"code": phone.code()}, headers=ORIGIN
    )
    assert confirm.status_code == 200
    saved = client.put("/api/core/account/password", json={"password": PASSWORD}, headers=ORIGIN)
    assert saved.status_code == 200
    assert client.get("/api/core/account/sign-in").json()["password"] is True
    names = [e.action for e in core.audit.entries()]
    assert "core.totp.add" in names
    assert "core.password.set" in names
    # Another origin cannot drive it.
    foreign = client.delete("/api/core/account/password", headers={"Origin": "https://x.test"})
    assert foreign.status_code == 403


def test_non_ascii_digits_are_a_wrong_code(core: Core) -> None:
    _, _ = ready(core)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, "\uff11\uff12\uff13\uff14\uff15\uff16")


def test_the_password_stays_while_it_is_the_last_way_to_sign_in(core: Core) -> None:
    who, _ = ready(core)
    with pytest.raises(CredentialError, match="last way to sign in"):
        core.credentials.remove_password(who)
    assert core.credentials.status(who).password
    give_passkey(core, who)
    core.credentials.remove_password(who)
    assert not core.credentials.status(who).password
    with pytest.raises(CredentialError, match="no password is set"):
        core.credentials.remove_password(who)


def test_the_web_refuses_to_remove_the_last_way_to_sign_in(core: Core) -> None:
    who, _ = ready(core)
    client = browser(core)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    refused = client.delete("/api/core/account/password", headers=ORIGIN)
    assert refused.status_code == 409
    assert client.get("/api/core/account/sign-in").json()["password"] is True
    tried = [e.outcome for e in core.audit.entries() if e.action == "core.password.remove"]
    assert tried == ["denied"]


def signed_in(core: Core, who: Principal) -> TestClient:
    client = browser(core)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    return client


def sign_in_works(core: Core, phone: Phone) -> bool:
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    try:
        core.credentials.second_step(ticket, phone.code())
    except SignInFailed:
        return False
    return True


def test_the_old_authenticator_works_until_the_new_one_is_confirmed(core: Core) -> None:
    who, old = ready(core)
    secret, uri = core.credentials.totp_begin(who)
    new = Phone(core, secret)
    assert new.secret != old.secret
    # A reload resumes the same setup, and the current authenticator still counts.
    assert core.credentials.totp_begin(who) == (secret, uri)
    status = core.credentials.status(who)
    assert (status.totp, status.totp_setup) == (True, True)
    assert sign_in_works(core, old)
    assert not sign_in_works(core, new)
    # A wrong first code changes nothing.
    with pytest.raises(CredentialError):
        core.credentials.totp_confirm(who, "12345")
    assert sign_in_works(core, old)
    assert core.credentials.totp_confirm(who, new.code()) is True
    status = core.credentials.status(who)
    assert (status.totp, status.totp_setup) == (True, False)
    assert sign_in_works(core, new)
    assert not sign_in_works(core, old)


def test_a_replacement_that_lapses_leaves_the_old_authenticator(core: Core) -> None:
    who, old = ready(core)
    new = Phone(core, core.credentials.totp_begin(who)[0])
    with core.store.transaction() as conn:
        conn.execute("UPDATE totp_setup SET expires_at = '2026-01-01T00:00:00Z'")
    assert not core.credentials.status(who).totp_setup
    with pytest.raises(CredentialError):
        core.credentials.totp_confirm(who, new.code())
    assert sign_in_works(core, old)


def test_replacing_ends_the_other_password_sessions(core: Core) -> None:
    who, old = ready(core)
    sessions = []
    for _ in range(2):
        ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
        sessions.append(core.credentials.second_step(ticket, old.code())[0])
    new = Phone(core, core.credentials.totp_begin(who)[0])
    assert all(core.sessions.lookup(sid) for sid in sessions)  # starting ends nothing
    core.credentials.totp_confirm(who, new.code(), keep_sid=sessions[0])
    assert core.sessions.lookup(sessions[0]) is not None
    assert core.sessions.lookup(sessions[1]) is None


def test_the_web_audits_a_replacement_as_one(core: Core) -> None:
    who, _ = ready(core)
    client = signed_in(core, who)
    setup = client.post("/api/core/account/totp", headers=ORIGIN).json()
    assert client.post("/api/core/account/totp", headers=ORIGIN).json() == setup
    state = client.get("/api/core/account/sign-in").json()
    assert (state["totp"], state["totp_setup"]) == (True, True)
    new = Phone(core, setup["secret"])
    url = "/api/core/account/totp/confirm"
    assert client.post(url, json={"code": "12345"}, headers=ORIGIN).status_code == 409
    assert client.post(url, json={"code": new.code()}, headers=ORIGIN).is_success
    entries = [e for e in core.audit.entries() if e.action.startswith("core.totp.")]
    assert [(e.action, e.outcome) for e in entries] == [
        ("core.totp.replace", "failed"),
        ("core.totp.replace", "ok"),
    ]
    assert all(setup["secret"] not in str(e) for e in entries)


def test_a_refused_removal_of_the_last_authenticator_is_audited(core: Core) -> None:
    who, _ = ready(core)
    with pytest.raises(LastSecondStepError):
        core.credentials.totp_remove(who)
    client = signed_in(core, who)
    assert client.delete("/api/core/account/totp", headers=ORIGIN).status_code == 409
    assert core.credentials.status(who).totp
    tried = [(e.target, e.outcome) for e in core.audit.entries() if e.action == "core.totp.remove"]
    assert tried == [(f"principal:{who.id} last-second-step", "denied")]


def test_removing_an_authenticator_that_is_not_there_is_not_a_denial(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = signed_in(core, who)
    assert client.delete("/api/core/account/totp", headers=ORIGIN).status_code == 409
    assert "core.totp.remove" not in [e.action for e in core.audit.entries()]
