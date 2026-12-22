"""Which browser session may manage sign-in methods: a token session only sets up the first
one, a one-time link stays the way back in. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_credentials import MVD, ORIGIN, PASSWORD, browser, give_passkey, ready
from test_passkeys import Device, add_passkey, passkey_sign_in

from mvd.app import build_core
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

CALLS: list[tuple[str, str, Any]] = [
    ("GET", "/passkeys", None),
    ("POST", "/passkeys/options", None),
    ("POST", "/passkeys", {"credential": {"id": "x"}, "name": "x"}),
    ("DELETE", "/passkeys/pk_a", None),
    ("PUT", "/account/password", {"password": PASSWORD}),
    ("DELETE", "/account/password", None),
    ("POST", "/account/totp", None),
    ("POST", "/account/totp/confirm", {"code": "123456"}),
    ("DELETE", "/account/totp", None),
    ("PUT", "/account/email", {"address": "a@example.test"}),
    ("POST", "/account/email/confirm", {"code": "123456"}),
    ("DELETE", "/account/email", None),
]


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def by_token(core: Core, who: Principal) -> TestClient:
    client = browser(core)
    # The label is the caller's own text: it never makes a token session a link session.
    token = core.identities.issue_token(who.id, "sign-in link")[1]
    assert client.post("/api/core/session", json={"token": token}, headers=ORIGIN).is_success
    return client


def by_link(core: Core, who: Principal) -> TestClient:
    client = browser(core)
    link = {"secret": core.sessions.new_link(who.id)}
    assert client.post("/api/core/session/link", json=link, headers=ORIGIN).is_success
    return client


@pytest.mark.parametrize("method", ["passkey", "password"])
def test_a_token_session_manages_nothing_once_there_is_a_method(core: Core, method: str) -> None:
    if method == "password":
        who, _ = ready(core)
    else:
        who = core.identities.add("person-a", Kind.PERSON)
        give_passkey(core, who)
    client = by_token(core, who)
    for verb, path, body in CALLS:
        answer = client.request(verb, f"/api/core{path}", json=body, headers=ORIGIN)
        assert answer.status_code == 403, (verb, path)
        assert "one-time link" in answer.json()["detail"]
    denied = [e for e in core.audit.entries() if e.action == "core.signin_method.manage"]
    assert len(denied) == len(CALLS) - 1  # reading is not audited
    assert {e.outcome for e in denied} == {"denied"}


def test_a_token_session_sets_up_the_first_passkey_and_then_stops(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = by_token(core, who)
    device = Device()
    add_passkey(client, device)
    assert client.post("/api/core/passkeys/options", headers=ORIGIN).status_code == 403
    strong = browser(core)
    assert passkey_sign_in(strong, device).status_code == 200
    add_passkey(strong, Device(tag=1), "Laptop")


def test_a_one_time_link_still_gets_a_person_back_in(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    give_passkey(core, who)  # a device that is lost
    client = by_link(core, who)
    add_passkey(client, Device(), "New phone")
    assert client.delete("/api/core/passkeys/pk_a", headers=ORIGIN).status_code == 200


def test_a_dead_passkey_does_not_loosen_the_rule(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    give_passkey(core, who)
    with core.store.transaction() as conn:
        conn.execute("UPDATE passkey SET rp_id = 'old.example.test'")
    refused = by_token(core, who).post("/api/core/passkeys/options", headers=ORIGIN)
    assert refused.status_code == 403
    add_passkey(by_link(core, who), Device())


@pytest.mark.parametrize("mail_on", [True, False])
def test_a_password_with_a_mail_code_counts_as_the_server_really_runs(
    tmp_path: Path, mail_on: bool
) -> None:
    """The mail settings come from the environment, as with ``mvd serve``."""
    secret = tmp_path / "smtp"
    secret.write_text("x")
    secret.chmod(0o600)
    environ = {
        "MVD_MAIL_SMTP_HOST": "smtp.example.test",
        "MVD_MAIL_SMTP_USER": "u",
        "MVD_MAIL_SENDER": "mvd@example.test",
        "MVD_MAIL_SMTP_PASSWORD_FILE": str(secret),
    }
    core = build_core(tmp_path / "data", origins=[MVD], environ=environ)
    who = core.identities.add("person-a", Kind.PERSON)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO person_email (principal, address, confirmed_at) VALUES (?, ?, ?)",
            (who.id, "a@example.test", "2026-01-01T00:00:00+00:00"),
        )
    core.credentials.set_password(who, PASSWORD)
    give_passkey(core, who)
    # A password with a mail code is a second way in, so the only passkey may go.
    assert [p["last_method"] for p in core.passkeys.list_own(who)] == [False]
    core.passkeys.remove(who, "pk_a")
    if not mail_on:
        core.store.close()
        core = build_core(tmp_path / "data", origins=[MVD], environ={})
    try:
        client = by_token(core, who)
        for path in ("/passkeys/options", "/account/totp"):
            assert client.post(f"/api/core{path}", headers=ORIGIN).status_code == 403
    finally:
        core.store.close()


def test_the_first_passkey_drops_what_a_token_session_had_started(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    seen = by_token(core, who).post("/api/core/account/totp", headers=ORIGIN).json()["secret"]
    add_passkey(by_link(core, who), Device())
    assert not core.credentials.status(who).totp_setup
    assert core.credentials.totp_begin(who)[0] != seen


def test_a_password_sign_in_manages_methods(core: Core) -> None:
    who, phone = ready(core)
    client = browser(core)
    first = client.post(
        "/api/core/session/password",
        json={"name": who.name, "password": PASSWORD},
        headers=ORIGIN,
    )
    assert first.status_code == 200
    done = client.post("/api/core/session/second-step", json={"code": phone.code()}, headers=ORIGIN)
    assert done.status_code == 200, done.text
    add_passkey(client, Device())
