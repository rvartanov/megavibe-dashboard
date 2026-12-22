"""A security notice for every sign-in method added or removed (issue 5): an audit entry, a
mail to the confirmed address and a push when the person has a device. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from test_credentials import Phone
from test_credentials_mail import ADDRESS, ORIGIN, PASSWORD, Outbox
from test_passkeys import Device, add_passkey

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.webpush import b64url, public_bytes

MVD = "https://mvd.example.test"


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture
def core(tmp_path: Path, outbox: Outbox) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], mail_sender=outbox)
    yield built
    built.store.close()


def signed_in(core: Core, address: str | None = ADDRESS) -> tuple[TestClient, Principal]:
    who = core.identities.add("person-a", Kind.PERSON)
    if address:
        _, code = core.credentials.email_begin(who, address)
        core.credentials.email_confirm(who, code)
    client = TestClient(create_app(core), base_url=MVD)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    return client, who


def phone(core: Core, who: Principal) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    core.push.add_device(
        who,
        "https://web.push.apple.com/device-a",
        b64url(public_bytes(key.public_key())),
        b64url(b"0123456789abcdef"),
        "phone",
    )
    core.push.set_quiet(who, None, None, "UTC")


def pushes(core: Core) -> list[tuple[str, str, str]]:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT title, body, link FROM push_message ORDER BY rowid").fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def notices(outbox: Outbox) -> list[tuple[str, str, str]]:
    return [s for s in outbox.sent if "MVD" in s[1] and "sign-in" in s[1]]


def test_adding_and_removing_a_passkey_mails_a_notice(core: Core, outbox: Outbox) -> None:
    client, _ = signed_in(core)
    outbox.sent.clear()
    first = add_passkey(client, Device(tag=1), "Phone")
    add_passkey(client, Device(tag=2), "Laptop")
    gone = client.delete(f"/api/core/passkeys/{first['id']}", headers=ORIGIN)
    assert gone.status_code == 200
    sent = notices(outbox)
    assert [s[0] for s in sent] == [ADDRESS] * 3
    assert "Add a passkey" in sent[0][2]
    assert "Een passkey toevoegen" in sent[0][2]
    assert "Remove a passkey" in sent[2][2]
    # The notice names the change only: no passkey id, name or credential.
    assert all(first["id"] not in s[2] and "Phone" not in s[2] for s in sent)
    actions = [(e.action, e.outcome) for e in core.audit.entries() if "passkey" in e.action]
    assert actions == [
        ("core.passkey.add", "ok"),
        ("core.passkey.add", "ok"),
        ("core.passkey.remove", "ok"),
    ]


def test_a_person_with_a_device_also_gets_a_push(core: Core, outbox: Outbox) -> None:
    client, who = signed_in(core)
    phone(core, who)
    added = add_passkey(client, Device(tag=1))
    add_passkey(client, Device(tag=2))
    assert client.delete(f"/api/core/passkeys/{added['id']}", headers=ORIGIN).is_success
    found = pushes(core)
    assert len(found) == 3
    assert {link for _, _, link in found} == {"#/passkeys"}
    assert found[0][0] == "Wijziging in je inlog / Change to your sign-in"
    assert "Add a passkey" in found[0][1]
    assert "Remove a passkey" in found[2][1]


def test_password_methods_also_push(core: Core, outbox: Outbox) -> None:
    client, who = signed_in(core)
    phone(core, who)
    assert client.put(
        "/api/core/account/password", json={"password": PASSWORD}, headers=ORIGIN
    ).is_success
    found = pushes(core)
    assert len(found) == 1
    assert "Set a password" in found[0][1]
    assert PASSWORD not in " ".join(b for _, b, _ in found)
    assert PASSWORD not in " ".join(s[2] for s in outbox.sent)


def test_without_a_device_there_is_no_push(core: Core, outbox: Outbox) -> None:
    client, _ = signed_in(core)
    add_passkey(client, Device(tag=1))
    assert pushes(core) == []
    assert len(notices(outbox)) == 1


def test_without_mail_or_device_the_change_is_still_audited(core: Core, outbox: Outbox) -> None:
    client, _ = signed_in(core, address=None)
    outbox.sent.clear()
    add_passkey(client, Device(tag=1))
    assert outbox.sent == []
    assert pushes(core) == []
    assert ("core.passkey.add", "ok") in [(e.action, e.outcome) for e in core.audit.entries()]


def test_a_refused_removal_sends_no_notice(core: Core, outbox: Outbox) -> None:
    client, who = signed_in(core)
    phone(core, who)
    added = add_passkey(client, Device(tag=1))
    outbox.sent.clear()
    before = len(pushes(core))
    refused = client.delete(f"/api/core/passkeys/{added['id']}", headers=ORIGIN)
    assert refused.status_code == 409
    assert notices(outbox) == []
    assert len(pushes(core)) == before


def test_a_failed_registration_sends_no_notice(core: Core, outbox: Outbox) -> None:
    client, _ = signed_in(core)
    outbox.sent.clear()
    opts = client.post("/api/core/passkeys/options", headers=ORIGIN).json()
    answer = Device(tag=1).create(opts, origin="https://evil.example.test")
    bad = client.post(
        "/api/core/passkeys", json={"credential": answer, "name": "x"}, headers=ORIGIN
    )
    assert bad.status_code == 403
    assert notices(outbox) == []
    assert ("core.passkey.add", "failed") in [(e.action, e.outcome) for e in core.audit.entries()]


def test_replacing_the_authenticator_is_noticed_and_starting_is_not(
    core: Core, outbox: Outbox
) -> None:
    client, who = signed_in(core)
    old = Phone(core, core.credentials.totp_begin(who)[0])
    core.credentials.totp_confirm(who, old.code())
    phone(core, who)
    outbox.sent.clear()
    setup = client.post("/api/core/account/totp", headers=ORIGIN).json()
    assert notices(outbox) == []
    new = Phone(core, setup["secret"])
    confirmed = client.post(
        "/api/core/account/totp/confirm", json={"code": new.code()}, headers=ORIGIN
    )
    assert confirmed.is_success
    (sent,) = notices(outbox)
    assert sent[0] == ADDRESS
    assert "Replace an authenticator" in sent[2]
    assert "Een authenticator vervangen" in sent[2]
    assert setup["secret"] not in sent[2]
    (pushed,) = pushes(core)
    assert "Replace an authenticator" in pushed[1]


def test_a_refused_removal_of_the_last_mail_address_is_audited_without_a_notice(
    core: Core, outbox: Outbox
) -> None:
    client, who = signed_in(core)
    core.credentials.set_password(who, PASSWORD)
    outbox.sent.clear()
    assert client.delete("/api/core/account/email", headers=ORIGIN).status_code == 409
    assert core.credentials.status(who).email == ADDRESS
    tried = [e for e in core.audit.entries() if e.action == "core.email.remove"]
    assert [(e.target, e.outcome) for e in tried] == [
        (f"principal:{who.id} last-second-step", "denied")
    ]
    assert ADDRESS not in str(tried)
    assert outbox.sent == []
