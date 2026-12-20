"""Mail address, mail codes and recovery by mail (ADR 0010 step 2). Synthetic data only."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.credentials import MAIL_PER_HOUR, CredentialError, SignInFailed
from mvd.core.identity import Kind, Principal
from mvd.core.mail import MailError, MailSettings

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
PASSWORD = "correct horse battery"
ADDRESS = "person-a@example.test"


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, recipient: str, subject: str, text: str) -> None:
        self.sent.append((recipient, subject, text))

    def last_code(self) -> str:
        found: list[str] = re.findall(r"\b\d{6}\b", self.sent[-1][2])
        assert found
        return found[0]


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture
def core(tmp_path: Path, outbox: Outbox) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], mail_sender=outbox)
    yield built
    built.store.close()


def with_address(core: Core, name: str = "person-a") -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    _, code = core.credentials.email_begin(who, ADDRESS)
    core.credentials.email_confirm(who, code)
    return who


def test_an_address_counts_only_once_confirmed(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    address, code = core.credentials.email_begin(who, f"  {ADDRESS} ")
    assert address == ADDRESS
    assert core.credentials.status(who).email is None
    assert core.credentials.status(who).email_pending == ADDRESS
    with pytest.raises(CredentialError):
        core.credentials.email_confirm(who, "000000" if code != "000000" else "111111")
    core.credentials.email_confirm(who, code)
    assert core.credentials.status(who).email == ADDRESS
    with pytest.raises(CredentialError):
        core.credentials.email_begin(who, "not an address")


def test_a_password_with_a_mail_code(core: Core) -> None:
    who = with_address(core)
    core.credentials.set_password(who, PASSWORD)
    ticket, _, methods = core.credentials.check_password("person-a", PASSWORD)
    assert methods == ["mail"]
    found = core.credentials.ticket_mail_code(ticket)
    assert found is not None
    address, code = found
    assert address == ADDRESS
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, "000000" if code != "000000" else "111111", "mail")
    sid, person, _ = core.credentials.second_step(ticket, code, "mail")
    assert person.id == who.id
    live = core.sessions.lookup(sid)
    assert live is not None
    assert live.by_passkey
    # The address cannot go while it is the password's only second step.
    with pytest.raises(CredentialError):
        core.credentials.email_remove(who)


def test_mails_per_person_are_limited(core: Core) -> None:
    who = with_address(core)  # one mail used by the confirmation
    core.credentials.set_password(who, PASSWORD)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    sent = [core.credentials.ticket_mail_code(ticket) for _ in range(MAIL_PER_HOUR)]
    assert sum(1 for s in sent if s is not None) == MAIL_PER_HOUR - 1
    assert core.credentials.recovery("person-a") is None


def test_recovery_only_for_a_confirmed_address(core: Core) -> None:
    who = with_address(core)
    found = core.credentials.recovery("person-a")
    assert found is not None
    address, secret = found
    assert address == ADDRESS
    sid, person, _ = core.sessions.redeem_link(secret)
    assert person.id == who.id
    live = core.sessions.lookup(sid)
    assert live is not None
    assert not live.by_passkey  # a link is not a strong sign-in
    assert core.credentials.recovery("nobody") is None
    core.identities.add("person-b", Kind.PERSON)
    assert core.credentials.recovery("person-b") is None


def test_the_recovery_page_answers_alike_and_mails_a_link(core: Core, outbox: Outbox) -> None:
    with_address(core)
    outbox.sent.clear()
    client = TestClient(create_app(core), base_url=MVD)
    for name in ("nobody", "person-a"):
        answer = client.post("/api/core/session/recover", json={"name": name}, headers=ORIGIN)
        assert answer.status_code == 202
        assert answer.json() == {"accepted": True}
    assert len(outbox.sent) == 1
    recipient, _, text = outbox.sent[0]
    assert recipient == ADDRESS
    secret = re.search(rf"{re.escape(MVD)}/#link=(\S+)", text)
    assert secret is not None
    redeem = client.post("/api/core/session/link", json={"secret": secret.group(1)}, headers=ORIGIN)
    assert redeem.status_code == 200


def test_the_web_sign_in_with_a_mail_code(core: Core, outbox: Outbox) -> None:
    who = with_address(core)
    core.credentials.set_password(who, PASSWORD)
    client = TestClient(create_app(core), base_url=MVD)
    first = client.post(
        "/api/core/session/password",
        json={"name": "person-a", "password": PASSWORD},
        headers=ORIGIN,
    )
    assert first.json() == {"second_step": ["mail"]}
    sent = client.post("/api/core/session/second-step/mail", headers=ORIGIN)
    assert sent.status_code == 202
    assert "Max-Age=600" in sent.headers["set-cookie"]  # ticket lives as long as the code
    assert outbox.sent[-1][0] == ADDRESS
    done = client.post(
        "/api/core/session/second-step",
        json={"code": outbox.last_code(), "method": "mail"},
        headers=ORIGIN,
    )
    assert done.status_code == 200
    assert client.get("/api/core/me").json()["id"] == who.id


def test_changes_send_a_security_notice(core: Core, outbox: Outbox) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = TestClient(create_app(core), base_url=MVD)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    assert client.put(
        "/api/core/account/email", json={"address": ADDRESS}, headers=ORIGIN
    ).is_success
    confirm = client.post(
        "/api/core/account/email/confirm", json={"code": outbox.last_code()}, headers=ORIGIN
    )
    assert confirm.status_code == 200
    assert client.put(
        "/api/core/account/password", json={"password": PASSWORD}, headers=ORIGIN
    ).is_success
    notices = [s for s in outbox.sent if "core.password.set" not in s[2]]
    assert notices[-1][0] == ADDRESS
    assert PASSWORD not in " ".join(s[2] for s in outbox.sent)
    state = client.get("/api/core/account/sign-in").json()
    assert state["email"] == ADDRESS
    assert state["mail"] is True


def test_without_mail_settings_mail_is_off(tmp_path: Path) -> None:
    core = build_core(tmp_path / "data", origins=[MVD], mail_sender=None)
    try:
        who = core.identities.add("person-a", Kind.PERSON)
        with pytest.raises(CredentialError):
            core.credentials.email_begin(who, ADDRESS)
        assert core.credentials.recovery("person-a") is None
    finally:
        core.store.close()


def test_mail_settings_from_the_environment(tmp_path: Path) -> None:
    assert MailSettings.from_environment({}) is None
    env = {
        "MVD_MAIL_SMTP_HOST": "smtp.example.test",
        "MVD_MAIL_SMTP_USER": "sender",
        "MVD_MAIL_SENDER": "mvd@example.test",
        "MVD_MAIL_SMTP_SECURITY": "starttls",
        "CREDENTIALS_DIRECTORY": str(tmp_path),
    }
    settings = MailSettings.from_environment(env)
    assert settings is not None
    assert settings.port == 587
    assert settings.password_file == tmp_path / "smtp-password"
    with pytest.raises(MailError):
        MailSettings.from_environment({**env, "MVD_MAIL_SMTP_SECURITY": "plain"})
    with pytest.raises(MailError):
        MailSettings.from_environment({"MVD_MAIL_SMTP_HOST": "smtp.example.test"})


def test_a_mail_code_gives_one_session_even_when_requests_overlap(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = with_address(core)
    core.credentials.set_password(who, PASSWORD)
    ticket, _, _ = core.credentials.check_password("person-a", PASSWORD)
    found = core.credentials.ticket_mail_code(ticket)
    assert found is not None
    # Simulate a second request with the same code that consumed the ticket right after
    # this one checked the code.
    checked = core.credentials._mail_code_matches

    def then_overlap(key: str, principal_id: str, code: str | None) -> bool:
        ok = checked(key, principal_id, code)
        assert core.credentials._drop_ticket(key)
        return ok

    monkeypatch.setattr(core.credentials, "_mail_code_matches", then_overlap)
    with pytest.raises(SignInFailed):
        core.credentials.second_step(ticket, found[1], "mail")


def test_only_the_checked_pending_address_is_confirmed(
    core: Core, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    _, code = core.credentials.email_begin(who, ADDRESS)
    digest = core.credentials._code_digest

    def change_in_between(principal_id: str, clean: str) -> str:
        # Another request starts a new address change after this one read the pending row.
        monkeypatch.setattr(core.credentials, "_code_digest", digest)
        expected = digest(principal_id, clean)
        core.credentials.email_begin(who, "other@example.test")
        return expected

    monkeypatch.setattr(core.credentials, "_code_digest", change_in_between)
    with pytest.raises(CredentialError):
        core.credentials.email_confirm(who, code)
    assert core.credentials.status(who).email is None


def test_no_recovery_link_without_a_configured_origin(tmp_path: Path, outbox: Outbox) -> None:
    core = build_core(tmp_path / "data", mail_sender=outbox)
    try:
        with_address(core)
        outbox.sent.clear()
        client = TestClient(create_app(core), base_url=MVD)
        answer = client.post("/api/core/session/recover", json={"name": "person-a"}, headers=ORIGIN)
        assert answer.status_code == 202
        assert outbox.sent == []
    finally:
        core.store.close()
