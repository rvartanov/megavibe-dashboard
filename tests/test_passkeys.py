"""Passkey sign-in and browser sessions: a small software authenticator (ES256, attestation
"none") drives the real py_webauthn checks through the assembled app. Synthetic data only."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import struct
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from mvd import cli
from mvd.app import build_core, create_app
from mvd.core import passkeys as passkeys_module
from mvd.core import web as web_module
from mvd.core.context import Core
from mvd.core.credentials import totp_code
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.passkeys import OriginError, Origins
from mvd.core.sessions import SessionError, iso

MVD = "https://mvd.example.test"
HUB = "https://hub.example.test"
EVIL = "https://evil.example.test"
SESSION = "/api/core/session"
SESSION_COOKIE = "__Host-mvd_session"


def b64(data: bytes) -> str:
    return bytes_to_base64url(data)


class Device:
    """One passkey on one device, made for one relying party."""

    def __init__(self, rp_id: str = "mvd.example.test", origin: str = MVD, tag: int = 0) -> None:
        self.rp_id = rp_id
        self.origin = origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = b"cred-" + bytes([tag]) + bytes(range(15))
        self.count = 0
        self.handle = b""

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps(
            {1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")}
        )

    def _auth_data(self, attested: bool, count: int | None = None) -> bytes:
        if count is None:
            self.count += 1
            count = self.count
        flags = 0x01 | 0x04 | (0x40 if attested else 0)  # user present, verified, attested
        data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags])
        data += struct.pack(">I", count)
        if attested:
            data += bytes(16) + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose()
        return data

    def _client(self, kind: str, challenge: str, origin: str | None) -> bytes:
        body = {"type": kind, "challenge": challenge, "origin": origin or self.origin}
        return json.dumps(body).encode()

    def create(self, options: dict[str, Any], origin: str | None = None) -> dict[str, Any]:
        self.handle = base64url_to_bytes(options["user"]["id"])
        client = self._client("webauthn.create", options["challenge"], origin)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": self._auth_data(True)})
        return {
            "id": b64(self.cred_id),
            "rawId": b64(self.cred_id),
            "type": "public-key",
            "response": {"clientDataJSON": b64(client), "attestationObject": b64(att)},
        }

    def get(
        self,
        options: dict[str, Any],
        origin: str | None = None,
        count: int | None = None,
        handle: bytes | None = None,
    ) -> dict[str, Any]:
        client = self._client("webauthn.get", options["challenge"], origin)
        auth = self._auth_data(False, count)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": b64(self.cred_id),
            "rawId": b64(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64(client),
                "authenticatorData": b64(auth),
                "signature": b64(sig),
                "userHandle": b64(self.handle if handle is None else handle),
            },
        }


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD, HUB])
    yield built
    built.store.close()


def browser(core: Core, base: str = MVD) -> TestClient:
    return TestClient(create_app(core), base_url=base)


@pytest.fixture
def client(core: Core) -> TestClient:
    return browser(core)


def person(core: Core, name: str = "person-a") -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.PERSON)
    return who, core.identities.issue_token(who.id, "test")[1]


def sign_in_token(client: TestClient, token: str, origin: str | None = MVD) -> Any:
    headers = {"Origin": origin} if origin else {}
    return client.post(SESSION, json={"token": token}, headers=headers)


def signed_in(core: Core, name: str = "person-a") -> tuple[TestClient, Principal]:
    """A browser signed in with a one-time link: it may manage sign-in methods (a token
    session only sets up the first one)."""
    who, _ = person(core, name)
    client = browser(core)
    link = {"secret": core.sessions.new_link(who.id)}
    answer = client.post("/api/core/session/link", json=link, headers={"Origin": MVD})
    assert answer.status_code == 200
    return client, who


def add_passkey(client: TestClient, device: Device, name: str = "Phone") -> dict[str, Any]:
    headers = {"Origin": device.origin}
    opts = client.post("/api/core/passkeys/options", headers=headers)
    assert opts.status_code == 200, opts.text
    done = client.post(
        "/api/core/passkeys",
        json={"credential": device.create(opts.json()), "name": name},
        headers=headers,
    )
    assert done.status_code == 201, done.text
    added: dict[str, Any] = done.json()
    return added


def passkey_sign_in(
    client: TestClient, device: Device, origin: str | None = None, **kwargs: Any
) -> Any:
    headers = {"Origin": origin or device.origin}
    opts = client.post(f"{SESSION}/passkey/options", headers=headers)
    assert opts.status_code == 200, opts.text
    answer = device.get(opts.json(), **kwargs)
    return client.post(f"{SESSION}/passkey", json={"credential": answer}, headers=headers)


def sql(core: Core, statement: str, *params: object) -> None:
    with core.store.transaction() as conn:
        conn.execute(statement, params)


# -- cookie, session and sign-out -------------------------------------------------


def test_token_sign_in_sets_a_locked_down_cookie(core: Core, client: TestClient) -> None:
    _, token = person(core)
    response = sign_in_token(client, token)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("__host-mvd_session=")
    for flag in ("httponly", "secure", "samesite=strict", "path=/"):
        assert flag in cookie
    assert "max-age=" in cookie
    assert client.get("/api/core/me").json()["name"] == "person-a"


def test_the_store_keeps_only_a_digest_of_the_session_id(core: Core, client: TestClient) -> None:
    _, token = person(core)
    sid = sign_in_token(client, token).cookies[SESSION_COOKIE]
    with core.store.reading() as conn:
        hashes_ = [r[0] for r in conn.execute("SELECT hash FROM web_session")]
    assert hashes_ == [hashlib.sha256(sid.encode()).hexdigest()]
    assert sid not in hashes_


def test_a_new_sign_in_replaces_the_older_session_of_that_browser(core: Core) -> None:
    _, token = person(core)
    first = browser(core)
    old = sign_in_token(first, token).cookies[SESSION_COOKIE]
    sign_in_token(first, token)
    stale = browser(core)
    stale.cookies.set(SESSION_COOKIE, old)
    assert stale.get("/api/core/me").status_code == 401
    assert first.get("/api/core/me").status_code == 200


def test_sign_out_ends_the_session_and_clears_the_cookie(core: Core) -> None:
    client, _ = signed_in(core)
    sid = client.cookies[SESSION_COOKIE]
    response = client.delete(SESSION, headers={"Origin": MVD})
    assert response.status_code == 200
    assert "max-age=0" in response.headers["set-cookie"].lower()
    other = browser(core)
    other.cookies.set(SESSION_COOKIE, sid)
    assert other.get("/api/core/me").status_code == 401


def test_a_session_expires(core: Core) -> None:
    client, _ = signed_in(core)
    sql(core, "UPDATE web_session SET expires_at = '2000-01-01T00:00:00.000000+00:00'")
    assert client.get("/api/core/me").status_code == 401


def test_a_session_ends_with_its_token_and_with_the_person(core: Core) -> None:
    who, token = person(core)
    client = browser(core)
    sign_in_token(client, token)
    core.identities.set_active(who.id, False)
    assert client.get("/api/core/me").status_code == 401
    core.identities.set_active(who.id, True)
    assert client.get("/api/core/me").status_code == 200
    token_id = core.identities.tokens(who.id)[0]["id"]
    assert token_id is not None
    core.identities.revoke_token(token_id)
    assert client.get("/api/core/me").status_code == 401


def test_a_session_never_outlives_its_token(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    _, token = core.identities.issue_token(who.id, "short", 1)
    response = sign_in_token(browser(core), token)
    assert int(response.headers["set-cookie"].lower().split("max-age=")[1].split(";")[0]) <= 86400


def test_a_wrong_token_is_refused_and_audited(core: Core, client: TestClient) -> None:
    assert sign_in_token(client, "mvd_nope").status_code == 401
    last = core.audit.entries()[-1]
    assert (last.actor, last.action, last.outcome) == ("anonymous", "core.session.start", "failed")
    assert "mvd_nope" not in last.target


def test_successful_sign_in_is_audited_without_secrets(core: Core, client: TestClient) -> None:
    _, token = person(core)
    sign_in_token(client, token)
    last = core.audit.entries()[-1]
    assert (last.actor, last.action, last.outcome) == (
        "person:person-a",
        "core.session.start",
        "ok",
    )
    assert token not in last.target
    assert core.audit.verify().ok


def test_agents_get_no_browser_session(core: Core, client: TestClient) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    token = core.identities.issue_token(agent.id, "t")[1]
    assert sign_in_token(client, token).status_code == 401
    assert core.audit.entries()[-1].actor == "agent:agent-a"
    # The bearer header keeps working for agents.
    assert (
        client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    )


def test_a_bad_bearer_header_is_not_rescued_by_a_cookie(core: Core) -> None:
    client, _ = signed_in(core)
    assert client.get("/api/core/me", headers={"Authorization": "Bearer mvd_x"}).status_code == 401


# -- CSRF -------------------------------------------------------------------------


def test_a_cookie_request_that_changes_something_must_come_from_our_origin(core: Core) -> None:
    client, _ = signed_in(core)
    url = "/api/core/passkeys/options"
    assert client.post(url).status_code == 403  # no Origin
    assert client.post(url, headers={"Origin": "null"}).status_code == 403
    assert client.post(url, headers={"Origin": EVIL}).status_code == 403
    assert client.post(url, headers={"Origin": MVD}).status_code == 200
    # A configured origin counts, and so does the origin the request itself came in on.
    assert client.delete(SESSION, headers={"Origin": EVIL}).status_code == 403
    assert client.get("/api/core/me").status_code == 200  # reading needs no Origin


def test_the_request_own_origin_counts_without_a_configured_list(tmp_path: Path) -> None:
    core = build_core(tmp_path / "plain")
    try:
        client, _ = signed_in(core)
        own = {"Origin": MVD}
        assert client.post("/api/core/principals", json={}, headers=own).status_code != 403
        for port, refused in ((":443", False), (":8443", True)):
            named = {**own, "Host": "mvd.example.test" + port}
            answer = client.post("/api/core/principals", json={}, headers=named)
            assert (answer.status_code == 403) is refused, port
        assert (
            client.post("/api/core/principals", json={}, headers={"Origin": EVIL}).status_code
            == 403
        )
    finally:
        core.store.close()


def test_a_bearer_request_needs_no_origin(core: Core, client: TestClient) -> None:
    _, token = person(core)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/core/principals", json={}, headers=headers).status_code != 401


def test_sign_in_from_another_origin_is_refused(core: Core, client: TestClient) -> None:
    _, token = person(core)
    assert sign_in_token(client, token, EVIL).status_code == 403
    assert "set-cookie" not in sign_in_token(client, token, EVIL).headers
    assert sign_in_token(client, token, None).status_code == 200  # curl-style, no Origin


# -- passkeys ---------------------------------------------------------------------


def test_register_a_passkey_then_sign_in_with_it(core: Core) -> None:
    client, who = signed_in(core)
    device = Device()
    added = add_passkey(client, device)
    assert added["rp_id"] == "mvd.example.test"
    listed = client.get("/api/core/passkeys").json()
    assert [(p["name"], p["rp_id"]) for p in listed] == [("Phone", "mvd.example.test")]
    with core.store.reading() as conn:
        stored = conn.execute("SELECT rp_id, user_handle FROM passkey").fetchall()
    assert [(r[0], bytes(r[1])) for r in stored] == [("mvd.example.test", who.id.encode())]

    fresh = browser(core)
    response = passkey_sign_in(fresh, device)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "person-a"
    assert fresh.get("/api/core/me").json()["id"] == who.id
    cookie = response.headers.get_list("set-cookie")
    assert any("__Host-mvd_session=" in c and "httponly" in c.lower() for c in cookie)
    outcomes = [(e.action, e.outcome) for e in core.audit.entries()]
    assert ("core.passkey.add", "ok") in outcomes
    assert outcomes[-1] == ("core.session.start", "ok")
    assert core.audit.verify().ok


def test_passkey_routes_answer_404_without_a_configured_origin(tmp_path: Path) -> None:
    core = build_core(tmp_path / "plain")
    try:
        client, _ = signed_in(core)
        response = client.post("/api/core/passkeys/options", headers={"Origin": MVD})
        assert response.status_code == 404
        assert "--origin" in response.json()["detail"]
        assert client.post(f"{SESSION}/passkey/options", headers={"Origin": MVD}).status_code == 404
        assert client.get("/api/core/me").status_code == 200  # tokens and sessions still work
    finally:
        core.store.close()


def test_an_origin_outside_the_list_gets_no_passkey_options(core: Core, client: TestClient) -> None:
    for origin in (EVIL, "http://mvd.example.test", "https://mvd.example.test:8443"):
        assert (
            client.post(f"{SESSION}/passkey/options", headers={"Origin": origin}).status_code == 403
        )
    assert client.post(f"{SESSION}/passkey/options").status_code == 403  # no Origin at all


def test_a_challenge_is_single_use(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    headers = {"Origin": MVD}
    opts = other.post(f"{SESSION}/passkey/options", headers=headers).json()
    body = {"credential": device.get(opts)}
    assert other.post(f"{SESSION}/passkey", json=body, headers=headers).status_code == 200
    again = {"credential": device.get(opts)}
    assert other.post(f"{SESSION}/passkey", json=again, headers=headers).status_code == 401


def confirm(client: TestClient, device: Device, person_id: str) -> Any:
    headers = {"Origin": MVD}
    opts = client.post(f"{SESSION}/passkey/options", headers=headers).json()
    body = {"credential": device.get(opts), "confirms": person_id}
    return client.post(f"{SESSION}/passkey", json=body, headers=headers)


def test_a_step_is_confirmed_only_with_a_passkey_of_the_same_person(core: Core) -> None:
    first, who = signed_in(core)
    second, other = signed_in(core, "person-b")
    mine, theirs = Device(tag=1), Device(tag=2)
    add_passkey(first, mine)
    add_passkey(second, theirs)
    before = first.cookies["__Host-mvd_session"]
    refused = confirm(first, theirs, who.id)
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "other_person"}
    # Nobody's session changed: no cookie, and the page goes on as the first person.
    assert "__Host-mvd_session" not in refused.headers.get("set-cookie", "")
    assert first.cookies["__Host-mvd_session"] == before
    assert first.get("/api/core/me").json()["id"] == who.id
    entry = next(e for e in core.audit.recent(10) if e.action == "core.session.start")
    assert (entry.actor, entry.outcome) == (other.actor, "denied")
    assert confirm(first, mine, who.id).status_code == 200
    assert first.get("/api/core/me").json()["id"] == who.id


def test_a_page_of_somebody_who_is_gone_confirms_nothing(core: Core) -> None:
    """Another person signed in in this browser: the old page may not end their session."""
    first, who = signed_in(core)
    mine = Device()
    add_passkey(first, mine)
    second, other = signed_in(core, "person-b")
    refused = confirm(second, mine, who.id)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "other_session"
    assert second.get("/api/core/me").json()["id"] == other.id


def test_a_page_loaded_for_somebody_else_does_nothing(core: Core) -> None:
    """Another tab signed somebody else in: what the old page still sends is refused."""
    _, before = signed_in(core)
    now, other = signed_in(core, "person-b")
    add_passkey(now, Device())
    old_page = {"Origin": MVD, "MVD-Person": before.id}
    key = now.get("/api/core/passkeys").json()[0]["id"]
    for answer in (
        now.get("/api/core/me", headers=old_page),  # any signed-in caller
        now.post("/api/core/passkeys/options", headers=old_page),  # a fresh browser session
        now.delete(f"/api/core/passkeys/{key}", headers=old_page),
        now.get("/api/core/account/devices", headers=old_page),  # a person in a browser
    ):
        assert answer.status_code == 409, answer.text
        assert answer.json()["detail"]["code"] == "other_session"
    # Signing out is for the person of the page too.
    refused = now.delete(SESSION, headers=old_page)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "other_session"
    assert len(now.get("/api/core/passkeys").json()) == 1
    own_page = {"Origin": MVD, "MVD-Person": other.id}
    assert now.get("/api/core/me", headers=own_page).json()["id"] == other.id
    assert now.delete(SESSION, headers=own_page).json() == {"ended": True}


def test_the_name_of_the_page_lets_nobody_in(core: Core) -> None:
    client, who = signed_in(core)
    client.cookies.clear()
    assert client.get("/api/core/me", headers={"MVD-Person": who.id}).status_code == 401
    # A program has no page: its token alone says who it is.
    token = core.identities.issue_token(who.id, "test")[1]
    program = {"Authorization": f"Bearer {token}", "MVD-Person": "p_0000000000000000"}
    assert client.get("/api/core/me", headers=program).status_code == 200


def test_a_failed_check_still_uses_up_the_challenge(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    headers = {"Origin": MVD}
    opts = other.post(f"{SESSION}/passkey/options", headers=headers).json()
    bad = {"credential": device.get(opts, count=1)}  # stale counter
    assert other.post(f"{SESSION}/passkey", json=bad, headers=headers).status_code == 401
    good = {"credential": device.get(opts)}
    assert other.post(f"{SESSION}/passkey", json=good, headers=headers).status_code == 401


def test_a_challenge_expires(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    headers = {"Origin": MVD}
    opts = other.post(f"{SESSION}/passkey/options", headers=headers).json()
    sql(core, "UPDATE passkey_challenge SET expires_at = '2000-01-01T00:00:00.000000+00:00'")
    body = {"credential": device.get(opts)}
    assert other.post(f"{SESSION}/passkey", json=body, headers=headers).status_code == 401


def test_a_sign_in_challenge_belongs_to_the_browser_that_asked(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    asker, thief = browser(core), browser(core)
    headers = {"Origin": MVD}
    opts = asker.post(f"{SESSION}/passkey/options", headers=headers).json()
    assert "__Secure-mvd_passkey_binding" in asker.cookies
    body = {"credential": device.get(opts)}
    assert thief.post(f"{SESSION}/passkey", json=body, headers=headers).status_code == 401
    # The asker's challenge was used up by the thief's try; it cannot be replayed.
    assert asker.post(f"{SESSION}/passkey", json=body, headers=headers).status_code == 401


def test_the_binding_cookie_is_locked_down(core: Core, client: TestClient) -> None:
    response = client.post(f"{SESSION}/passkey/options", headers={"Origin": MVD})
    cookie = response.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=strict", "path=/api/core/session/passkey"):
        assert flag in cookie


def test_a_wrong_origin_in_the_answer_is_refused(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    headers = {"Origin": MVD}
    opts = other.post(f"{SESSION}/passkey/options", headers=headers).json()
    body = {"credential": device.get(opts, origin=EVIL)}
    assert other.post(f"{SESSION}/passkey", json=body, headers=headers).status_code == 401


def test_a_challenge_issued_for_one_rp_id_is_not_taken_for_another(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    opts = other.post(f"{SESSION}/passkey/options", headers={"Origin": MVD}).json()
    body = {"credential": device.get(opts)}
    answered = other.post(f"{SESSION}/passkey", json=body, headers={"Origin": HUB})
    assert answered.status_code == 401


def test_each_passkey_is_only_checked_against_its_own_rp_id(core: Core) -> None:
    client, _ = signed_in(core)
    hub_device = Device("hub.example.test", HUB, tag=1)
    added = add_passkey(client, hub_device, "Hub key")
    assert added["rp_id"] == "hub.example.test"
    # It works for the RP ID it was registered with...
    assert passkey_sign_in(browser(core, HUB), hub_device).status_code == 200
    # ...and not for another one, even when that origin is configured too.
    sql(core, "UPDATE passkey SET rp_id = 'mvd.example.test'")
    assert passkey_sign_in(browser(core, HUB), hub_device).status_code == 401
    sql(core, "UPDATE passkey SET rp_id = 'hub.example.test'")
    assert passkey_sign_in(browser(core, HUB), hub_device).status_code == 200


def test_the_user_handle_must_match(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    response = passkey_sign_in(browser(core), device, handle=b"someone-else")
    assert response.status_code == 401


def test_a_replayed_older_counter_is_refused(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    assert passkey_sign_in(browser(core), device).status_code == 200
    assert passkey_sign_in(browser(core), device, count=1).status_code == 401


def test_an_unknown_credential_is_refused_and_audited(core: Core) -> None:
    response = passkey_sign_in(browser(core), _unregistered())
    assert response.status_code == 401
    last = core.audit.entries()[-1]
    assert (last.action, last.outcome) == ("core.session.start", "failed")


def _unregistered() -> Device:
    device = Device(tag=9)
    device.handle = b"nobody"
    return device


def test_a_passkey_for_a_blocked_person_signs_nobody_in(core: Core) -> None:
    client, who = signed_in(core)
    device = Device()
    add_passkey(client, device)
    core.identities.set_active(who.id, False)
    response = passkey_sign_in(browser(core), device)
    assert response.status_code == 401
    assert core.audit.entries()[-1].actor == "person:person-a"


def test_removing_a_passkey_ends_its_sessions_and_revokes_its_token(core: Core) -> None:
    client, who = signed_in(core)
    device = Device()
    added = add_passkey(client, device)
    spare = add_passkey(client, Device(tag=1), "Laptop")  # the last one would stay
    session = browser(core)
    assert passkey_sign_in(session, device).status_code == 200
    token = next(t for t in core.identities.tokens(who.id) if t["label"] == "passkey: Phone")
    assert token["revoked_at"] is None

    removed = client.delete(f"/api/core/passkeys/{added['id']}", headers={"Origin": MVD})
    assert removed.status_code == 200
    assert session.get("/api/core/me").status_code == 401  # its session ended
    assert client.get("/api/core/me").status_code == 200  # the token session lives on
    token = next(t for t in core.identities.tokens(who.id) if t["label"] == "passkey: Phone")
    assert token["revoked_at"] is not None
    assert [p["id"] for p in client.get("/api/core/passkeys").json()] == [spare["id"]]
    assert passkey_sign_in(browser(core), device).status_code == 401
    assert ("core.passkey.remove", "ok") in [(e.action, e.outcome) for e in core.audit.entries()]


def test_nobody_removes_the_passkey_of_another_person(core: Core) -> None:
    mine, _ = signed_in(core, "person-a")
    theirs, _ = signed_in(core, "person-b")
    added = add_passkey(theirs, Device())
    response = mine.delete(f"/api/core/passkeys/{added['id']}", headers={"Origin": MVD})
    assert response.status_code == 404
    assert len(theirs.get("/api/core/passkeys").json()) == 1
    assert mine.get("/api/core/passkeys").json() == []


def test_agents_cannot_register_passkeys(core: Core, client: TestClient) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    token = core.identities.issue_token(agent.id, "t")[1]
    headers = {"Authorization": f"Bearer {token}", "Origin": MVD}
    assert client.post("/api/core/passkeys/options", headers=headers).status_code == 403
    assert client.get("/api/core/passkeys", headers=headers).status_code == 403
    credential = Device().create({"user": {"id": b64(b"x")}, "challenge": b64(b"c" * 32)})
    body = {"credential": credential, "name": "x"}
    assert client.post("/api/core/passkeys", json=body, headers=headers).status_code == 403
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM passkey").fetchone()[0] == 0


def test_a_registration_challenge_is_for_one_person(core: Core) -> None:
    first, _ = signed_in(core, "person-a")
    second, _ = signed_in(core, "person-b")
    device = Device()
    opts = first.post("/api/core/passkeys/options", headers={"Origin": MVD}).json()
    body = {"credential": device.create(opts), "name": "x"}
    assert second.post("/api/core/passkeys", json=body, headers={"Origin": MVD}).status_code == 403


def test_registration_needs_the_origin_it_was_asked_on(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    opts = client.post("/api/core/passkeys/options", headers={"Origin": MVD}).json()
    body = {"credential": device.create(opts, origin=EVIL), "name": "x"}
    assert client.post("/api/core/passkeys", json=body, headers={"Origin": MVD}).status_code == 403


def test_a_passkey_cannot_be_added_twice(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    opts = client.post("/api/core/passkeys/options", headers={"Origin": MVD}).json()
    body = {"credential": device.create(opts), "name": "again"}
    assert client.post("/api/core/passkeys", json=body, headers={"Origin": MVD}).status_code == 400


def test_the_number_of_passkeys_and_open_challenges_is_capped(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = signed_in(core)
    monkeypatch.setattr(passkeys_module, "MAX_PER_PERSON", 1)
    add_passkey(client, Device())
    response = client.post("/api/core/passkeys/options", headers={"Origin": MVD})
    assert response.status_code == 400
    monkeypatch.setattr(passkeys_module, "OPEN_CHALLENGES_MAX", 2)
    sql(core, "DELETE FROM passkey_challenge")
    other = browser(core)
    statuses = [
        other.post(f"{SESSION}/passkey/options", headers={"Origin": MVD}).status_code
        for _ in range(3)
    ]
    assert statuses == [200, 200, 200]  # sign-in makes room instead of refusing


def test_an_oversized_credential_is_refused(core: Core, client: TestClient) -> None:
    body = {"credential": {"id": "x" * 30_000}}
    response = client.post(f"{SESSION}/passkey", json=body, headers={"Origin": MVD})
    assert response.status_code == 400


# -- origins ----------------------------------------------------------------------


def test_origins_are_public_https_origins_with_a_host_name() -> None:
    origins = Origins(["https://MVD.example.test", "https://hub.example.test:443/"])
    assert origins.all() == ("https://mvd.example.test", "https://hub.example.test")
    rp = origins.match("https://mvd.example.test")
    assert rp is not None
    assert rp.rp_id == "mvd.example.test"
    assert origins.match("https://mvd.example.test:444") is None
    assert origins.match("http://mvd.example.test") is None
    assert origins.match(None) is None
    assert not Origins().enabled
    for bad in (
        "http://mvd.example.test",
        "mvd.example.test",
        "https://mvd.example.test/path",
        "https://user@mvd.example.test",
        "https://192.0.2.1",
        "https://[2001:db8::1]",
        "",
    ):
        with pytest.raises(OriginError):
            Origins([bad])


# -- sign-in link -----------------------------------------------------------------


def test_a_sign_in_link_works_once(core: Core, client: TestClient) -> None:
    who, _ = person(core)
    secret = core.sessions.new_link(who.id)
    response = client.post(f"{SESSION}/link", json={"secret": secret}, headers={"Origin": MVD})
    assert response.status_code == 200
    assert client.get("/api/core/me").json()["id"] == who.id
    assert core.audit.entries()[-1].action == "core.session.start"
    again = browser(core).post(f"{SESSION}/link", json={"secret": secret}, headers={"Origin": MVD})
    assert again.status_code == 401
    assert core.audit.entries()[-1].outcome == "failed"


def test_a_sign_in_link_expires(core: Core, client: TestClient) -> None:
    who, _ = person(core)
    secret = core.sessions.new_link(who.id)
    sql(core, "UPDATE signin_link SET expires_at = '2000-01-01T00:00:00.000000+00:00'")
    response = client.post(f"{SESSION}/link", json={"secret": secret}, headers={"Origin": MVD})
    assert response.status_code == 401


def test_a_link_is_only_for_active_people(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(SessionError):
        core.sessions.new_link(agent.id)


def test_mvd_link_prints_a_link_that_signs_in(
    core: Core, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    person(core)
    core.store.close()  # the command opens the same data folder
    data = str(tmp_path / "data")
    code = cli.main(["link", "--data", data, "--origin", MVD, "person-a"], {"MVD_LANG": "en"})
    assert code == cli.EXIT_OK
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[-1].startswith(f"{MVD}/#link=")
    secret = lines[-1].split("#link=")[1]
    reopened = build_core(Path(data), origins=[MVD])
    try:
        response = browser(reopened).post(
            f"{SESSION}/link", json={"secret": secret}, headers={"Origin": MVD}
        )
        assert response.status_code == 200
        assert reopened.audit.verify().ok
        assert any(e.action == "core.session.link" for e in reopened.audit.entries())
    finally:
        reopened.store.close()
    # Rebuild the fixture's store so its teardown can close it.
    core.store = build_core(Path(data)).store


def test_mvd_link_refuses_an_unknown_person_and_agents(
    core: Core, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    core.identities.add("agent-a", Kind.AGENT)
    core.store.close()
    data = str(tmp_path / "data")
    for name in ("nobody", "agent-a"):
        assert cli.main(["link", "--data", data, name], {"MVD_LANG": "en"}) == cli.EXIT_PROBLEMS
        assert "nothing was made" in capsys.readouterr().err
    assert (
        cli.main(["link", "--data", data, "--origin", "http://x", "p"], {}) == cli.EXIT_UNREADABLE
    )
    core.store = build_core(Path(data)).store


def test_serve_refuses_a_bad_origin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["serve", "--data", str(tmp_path / "d"), "--origin", "http://x"], {})
    assert code == cli.EXIT_UNREADABLE
    assert "http://x" in capsys.readouterr().err


# -- passkeys are managed from a fresh, full browser session ----------------------

NEEDS_FRESH = "/api/core/passkeys"


def age_sessions(core: Core, minutes: int) -> None:
    then = iso(datetime.now(UTC) - timedelta(minutes=minutes))
    sql(
        core,
        "UPDATE web_session SET created_at = ?, last_seen_at = ?",
        then,
        iso(datetime.now(UTC)),
    )


def restricted_token(core: Core, who: Principal) -> str:
    restriction = Restriction(("core.principal.read",), None)
    return core.identities.issue_token(who.id, "narrow", restriction=restriction)[1]


def test_a_bearer_token_never_manages_passkeys_not_even_an_unrestricted_one(core: Core) -> None:
    who, token = person(core)
    narrow = restricted_token(core, who)
    for secret in (token, narrow):
        headers = {"Authorization": f"Bearer {secret}", "Origin": MVD}
        client = browser(core)
        assert client.get(NEEDS_FRESH, headers=headers).status_code == 403
        assert client.post(f"{NEEDS_FRESH}/options", headers=headers).status_code == 403
        body = {"credential": {"id": "x"}, "name": "x"}
        assert client.post(NEEDS_FRESH, json=body, headers=headers).status_code == 403
        assert client.delete(f"{NEEDS_FRESH}/pk_x", headers=headers).status_code == 403


def test_a_session_from_a_restricted_token_carries_the_restriction(core: Core) -> None:
    who, _ = person(core)
    client = browser(core)
    response = sign_in_token(client, restricted_token(core, who))
    assert response.status_code == 200
    live = core.sessions.lookup(client.cookies[SESSION_COOKIE])
    assert live is not None
    assert live.principal.restriction == Restriction(("core.principal.read",), None)
    # It sees only what its token allows, and cannot manage passkeys.
    assert client.get("/api/core/me").json()["actions"] == []
    assert client.get(NEEDS_FRESH).status_code == 403
    assert client.post(f"{NEEDS_FRESH}/options", headers={"Origin": MVD}).status_code == 403
    body = {"credential": {"id": "x"}, "name": "x"}
    assert client.post(NEEDS_FRESH, json=body, headers={"Origin": MVD}).status_code == 403


def test_a_restricted_session_cannot_remove_passkeys(core: Core) -> None:
    client, who = signed_in(core)
    added = add_passkey(client, Device())
    narrow = browser(core)
    assert sign_in_token(narrow, restricted_token(core, who)).status_code == 200
    response = narrow.delete(f"{NEEDS_FRESH}/{added['id']}", headers={"Origin": MVD})
    assert response.status_code == 403
    assert len(client.get(NEEDS_FRESH).json()) == 1


def test_an_old_session_cannot_manage_passkeys_until_it_signs_in_again(core: Core) -> None:
    client, who = signed_in(core)
    added = add_passkey(client, Device())
    age_sessions(core, 16)
    headers = {"Origin": MVD}
    assert client.get("/api/core/me").status_code == 200  # still a session
    for response in (
        client.get(NEEDS_FRESH),
        client.post(f"{NEEDS_FRESH}/options", headers=headers),
        client.post(NEEDS_FRESH, json={"credential": {"id": "x"}, "name": "x"}, headers=headers),
        client.delete(f"{NEEDS_FRESH}/{added['id']}", headers=headers),
    ):
        assert response.status_code == 403
        assert "sign in again" in response.json()["detail"]
    link = {"secret": core.sessions.new_link(who.id)}
    assert client.post("/api/core/session/link", json=link, headers=headers).status_code == 200
    assert client.get(NEEDS_FRESH).status_code == 200


def test_a_session_just_inside_the_fresh_window_still_manages_passkeys(core: Core) -> None:
    client, _ = signed_in(core)
    age_sessions(core, 14)
    assert client.get(NEEDS_FRESH).status_code == 200


def test_a_passkey_sign_in_is_a_fresh_session(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    assert passkey_sign_in(other, device).status_code == 200
    assert other.get(NEEDS_FRESH).status_code == 200


def test_a_session_knows_whether_a_passkey_started_it(core: Core) -> None:
    client, who = signed_in(core)
    by_token = core.sessions.lookup(client.cookies[SESSION_COOKIE])
    assert by_token is not None
    assert not by_token.strong
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    assert passkey_sign_in(other, device).status_code == 200
    by_key = core.sessions.lookup(other.cookies[SESSION_COOKIE])
    assert by_key is not None
    assert by_key.strong
    sid, _, _ = core.sessions.redeem_link(core.sessions.new_link(who.id))
    by_link = core.sessions.lookup(sid)
    assert by_link is not None
    assert not by_link.strong


def test_the_cookie_needs_a_signed_in_browser_for_passkeys(core: Core, client: TestClient) -> None:
    assert client.get(NEEDS_FRESH).status_code == 401


# -- cookie names -------------------------------------------------------------------


def test_the_session_cookie_has_the_host_prefix_and_no_domain(
    core: Core, client: TestClient
) -> None:
    _, token = person(core)
    cookie = sign_in_token(client, token).headers["set-cookie"].lower()
    assert cookie.startswith("__host-mvd_session=")
    assert "domain" not in cookie
    for flag in ("secure", "path=/;", "httponly", "samesite=strict"):
        assert flag in cookie
    # Signing out clears the same cookie.
    cleared = client.delete(SESSION, headers={"Origin": MVD}).headers["set-cookie"].lower()
    assert cleared.startswith("__host-mvd_session=")


def test_the_binding_cookie_has_the_secure_prefix(core: Core, client: TestClient) -> None:
    response = client.post(f"{SESSION}/passkey/options", headers={"Origin": MVD})
    assert response.headers["set-cookie"].lower().startswith("__secure-mvd_passkey_binding=")


# -- idle timeout -------------------------------------------------------------------


def last_seen(core: Core) -> str:
    with core.store.reading() as conn:
        return str(conn.execute("SELECT last_seen_at FROM web_session").fetchone()[0])


def test_a_session_ends_after_thirty_minutes_without_requests(core: Core) -> None:
    client, _ = signed_in(core)
    sql(
        core,
        "UPDATE web_session SET last_seen_at = ?",
        iso(datetime.now(UTC) - timedelta(minutes=31)),
    )
    assert client.get("/api/core/me").status_code == 401


def test_a_session_within_the_idle_limit_lives_on_and_is_seen(core: Core) -> None:
    client, _ = signed_in(core)
    old = iso(datetime.now(UTC) - timedelta(minutes=29))
    sql(core, "UPDATE web_session SET last_seen_at = ?", old)
    assert client.get("/api/core/me").status_code == 200
    assert last_seen(core) > old


def test_last_seen_is_written_at_most_once_a_minute(core: Core) -> None:
    client, _ = signed_in(core)
    recent = iso(datetime.now(UTC) - timedelta(seconds=20))
    sql(core, "UPDATE web_session SET last_seen_at = ?", recent)
    client.get("/api/core/me")
    client.get("/api/core/me")
    assert last_seen(core) == recent  # no write for a visit within the minute
    stale = iso(datetime.now(UTC) - timedelta(seconds=90))
    sql(core, "UPDATE web_session SET last_seen_at = ?", stale)
    client.get("/api/core/me")
    assert last_seen(core) > stale


# -- failed sign-ins: audit budget and throttle -----------------------------------


def failed_sign_ins(core: Core) -> list[Any]:
    return [e for e in core.audit.entries() if e.action == "core.session.start"]


def test_every_failed_sign_in_shares_one_bounded_audit_budget(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web_module, "FAILED_AUTH_AUDIT_PER_MINUTE", 4)
    monkeypatch.setattr(web_module, "THROTTLE_LIMIT", 1000)
    monkeypatch.setattr(
        web_module, "time", SimpleNamespace(time=lambda: 6000.0, monotonic=time.monotonic)
    )
    headers = {"Origin": MVD}
    for _ in range(3):
        sign_in_token(client, "mvd_nope")
        client.post(f"{SESSION}/link", json={"secret": "nope"}, headers=headers)
        client.get("/api/core/me", headers={"Authorization": "Bearer mvd_nope"})
        passkey_sign_in(client, _unregistered())
    entries = failed_sign_ins(core)
    assert [e.outcome for e in entries].count("throttled") == 1
    assert len(entries) == 4 + 1  # the budget, then one marker; nothing more


def test_a_client_is_throttled_after_thirty_failed_sign_ins(core: Core) -> None:
    _, token = person(core)
    client = browser(core)
    for _ in range(30):
        assert sign_in_token(client, "mvd_nope").status_code == 401
    blocked = sign_in_token(client, "mvd_nope")
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "600"
    # Even the right token waits, on every sign-in route.
    assert sign_in_token(client, token).status_code == 429
    assert (
        client.post(f"{SESSION}/link", json={"secret": "x"}, headers={"Origin": MVD}).status_code
        == 429
    )
    assert client.post(f"{SESSION}/passkey/options", headers={"Origin": MVD}).status_code == 429
    # Another address is not affected, and X-Forwarded-For does not move the count.
    shared = TestClient(client.app, base_url=MVD, client=("203.0.113.9", 5000))
    assert sign_in_token(shared, token).status_code == 200
    spoofed = client.post(
        SESSION,
        json={"token": token},
        headers={"Origin": MVD, "X-Forwarded-For": "203.0.113.77"},
    )
    assert spoofed.status_code == 429


def test_passkey_sign_in_options_are_throttled_per_client(core: Core) -> None:
    client = browser(core)
    headers = {"Origin": MVD}
    for _ in range(30):
        assert client.post(f"{SESSION}/passkey/options", headers=headers).status_code == 200
    response = client.post(f"{SESSION}/passkey/options", headers=headers)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "600"
    other = TestClient(client.app, base_url=MVD, client=("203.0.113.9", 5000))
    assert other.post(f"{SESSION}/passkey/options", headers=headers).status_code == 200


def test_the_throttle_forgets_old_events_and_keeps_a_bounded_size() -> None:
    throttle = web_module.Throttle(2, 600.0, max_keys=5)
    for n in range(50):
        throttle.add(f"198.51.100.{n}")
    assert throttle.size() <= 5
    throttle.add("a")
    throttle.add("a")
    assert throttle.blocked("a")
    short = web_module.Throttle(1, 0.0)
    short.add("a")
    assert not short.blocked("a")


# -- challenge caps -----------------------------------------------------------------


def open_challenges(core: Core, purpose: str) -> int:
    with core.store.reading() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM passkey_challenge WHERE purpose = ?", (purpose,)
            ).fetchone()[0]
        )


def test_a_full_sign_in_cap_drops_the_oldest_challenge_and_never_starves_registration(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(passkeys_module, "OPEN_CHALLENGES_MAX", 2)
    monkeypatch.setattr(web_module, "THROTTLE_LIMIT", 1000)
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    sql(core, "DELETE FROM passkey_challenge")
    headers = {"Origin": MVD}
    askers = [browser(core) for _ in range(4)]
    options = [a.post(f"{SESSION}/passkey/options", headers=headers) for a in askers]
    assert [o.status_code for o in options] == [200, 200, 200, 200]
    assert open_challenges(core, "login") == 2
    # Registration has its own room, even with the sign-in cap full.
    assert client.post(f"{NEEDS_FRESH}/options", headers=headers).status_code == 200
    # The oldest sign-in challenge was dropped; the newest still works.
    oldest = askers[0].post(
        f"{SESSION}/passkey", json={"credential": device.get(options[0].json())}, headers=headers
    )
    assert oldest.status_code == 401
    newest = askers[3].post(
        f"{SESSION}/passkey", json={"credential": device.get(options[3].json())}, headers=headers
    )
    assert newest.status_code == 200


def test_a_full_registration_cap_refuses(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passkeys_module, "OPEN_CHALLENGES_MAX", 1)
    client, _ = signed_in(core)
    headers = {"Origin": MVD}
    assert client.post(f"{NEEDS_FRESH}/options", headers=headers).status_code == 200
    assert client.post(f"{NEEDS_FRESH}/options", headers=headers).status_code == 400


# -- origin ---------------------------------------------------------------------------


def test_with_configured_origins_the_host_header_does_not_count(core: Core) -> None:
    _, token = person(core)
    # A request that reaches us on an unconfigured host and claims that origin.
    stranger = browser(core, EVIL)
    assert sign_in_token(stranger, token, None).status_code == 200
    url = "/api/core/principals"
    assert stranger.post(url, json={}, headers={"Origin": EVIL}).status_code == 403
    assert stranger.post(url, json={}, headers={"Origin": MVD}).status_code != 403
    # Sign-in from that origin is refused as well.
    assert sign_in_token(browser(core, EVIL), token, EVIL).status_code == 403


# -- credential ids and user handles --------------------------------------------------

COPY = (
    "INSERT INTO passkey (id, principal, credential_id, public_key, sign_count, user_handle,"
    " rp_id, name, token, created_at) SELECT ?, principal, credential_id, public_key,"
    " sign_count, user_handle, ?, name, token, created_at FROM passkey"
)


def test_a_credential_id_is_unique_per_rp_id(core: Core) -> None:
    client, _ = signed_in(core)
    add_passkey(client, Device())
    sql(core, COPY, "pk_other_rp", "hub.example.test")  # same credential id, another RP ID
    with pytest.raises(sqlite3.IntegrityError):
        sql(core, COPY, "pk_same_rp", "mvd.example.test")


def test_the_same_credential_id_may_exist_for_another_rp_id(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    sql(core, COPY, "pk_other_rp", "hub.example.test")
    # Sign-in looks up by RP ID and credential id together.
    assert passkey_sign_in(browser(core), device).status_code == 200
    # Adding it again for the same RP ID is still refused; the copy does not confuse it.
    opts = client.post(f"{NEEDS_FRESH}/options", headers={"Origin": MVD}).json()
    body = {"credential": device.create(opts), "name": "again"}
    assert client.post(NEEDS_FRESH, json=body, headers={"Origin": MVD}).status_code == 400


def test_sign_in_needs_the_user_handle(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    add_passkey(client, device)
    other = browser(core)
    headers = {"Origin": MVD}
    opts = other.post(f"{SESSION}/passkey/options", headers=headers).json()
    answer = device.get(opts)
    del answer["response"]["userHandle"]
    refused = other.post(f"{SESSION}/passkey", json={"credential": answer}, headers=headers)
    assert refused.status_code == 401
    assert core.audit.entries()[-1].actor == "person:person-a"
    empty = passkey_sign_in(browser(core), device, handle=b"")
    assert empty.status_code == 401


# -- sign-in link origin ---------------------------------------------------------------


def test_a_sign_in_link_needs_a_same_origin_origin_header(core: Core, client: TestClient) -> None:
    who, _ = person(core)
    secret = core.sessions.new_link(who.id)
    url = f"{SESSION}/link"
    assert client.post(url, json={"secret": secret}).status_code == 403
    assert client.post(url, json={"secret": secret}, headers={"Origin": "null"}).status_code == 403
    assert client.post(url, json={"secret": secret}, headers={"Origin": EVIL}).status_code == 403
    assert "set-cookie" not in client.post(url, json={"secret": secret}).headers
    # A refused request does not spend the link.
    assert client.post(url, json={"secret": secret}, headers={"Origin": MVD}).status_code == 200


def test_a_valid_token_is_never_throttled_and_ipv6_counts_per_64() -> None:
    from starlette.requests import Request as StarletteRequest

    from mvd.core.web import client_key

    def req(host: str) -> StarletteRequest:
        return StarletteRequest({"type": "http", "client": (host, 1), "headers": []})

    assert client_key(req("2001:db8:1:2::5")) == client_key(req("2001:db8:1:2:ffff::9"))
    assert client_key(req("2001:db8:1:3::5")) != client_key(req("2001:db8:1:2::5"))
    assert client_key(req("192.0.2.7")) == "192.0.2.7"


# -- a public entrance (``--public-origin``) with a parent-domain RP ID -----------------

CONNECT = "https://connect.mvd.example.test"


def test_an_origin_may_name_a_parent_domain_as_its_rp_id() -> None:
    origins = Origins([MVD, f"{CONNECT}=mvd.example.test"])
    found = origins.match(CONNECT)
    assert found is not None
    assert found.rp_id == "mvd.example.test"
    for bad in (
        f"{CONNECT}=other.example.test",  # not a parent of the host
        f"{CONNECT}=test",  # one label: a public suffix
        f"{CONNECT}=nect.mvd.example.test",  # not on a label boundary
        f"{CONNECT}=mvd..example.test",
    ):
        with pytest.raises(OriginError):
            Origins([bad])


def test_a_public_origin_must_be_configured_and_not_the_only_one() -> None:
    with pytest.raises(OriginError):
        Origins([MVD], public=[CONNECT])
    with pytest.raises(OriginError):
        Origins([CONNECT], public=[CONNECT])
    origins = Origins([MVD, CONNECT], public=[CONNECT])
    assert origins.public_host("connect.mvd.example.test")
    assert not origins.public_host("mvd.example.test")
    assert not origins.public_host(None)


# -- several passkeys and the last way to sign in (issue 5) -------------------------


def test_each_of_several_passkeys_is_added_and_removed_on_its_own(core: Core) -> None:
    client, _ = signed_in(core)
    devices = [Device(tag=n) for n in range(3)]
    added = [add_passkey(client, d, f"Device {n}") for n, d in enumerate(devices)]
    assert len({a["id"] for a in added}) == 3
    gone = client.delete(f"/api/core/passkeys/{added[1]['id']}", headers={"Origin": MVD})
    assert gone.status_code == 200
    left = [p["id"] for p in client.get("/api/core/passkeys").json()]
    assert left == [added[0]["id"], added[2]["id"]]
    # The others still sign in; the removed one does not.
    assert passkey_sign_in(browser(core), devices[0]).status_code == 200
    assert passkey_sign_in(browser(core), devices[2]).status_code == 200
    assert passkey_sign_in(browser(core), devices[1]).status_code == 401


def test_the_last_passkey_stays_without_a_password(core: Core) -> None:
    client, _ = signed_in(core)
    device = Device()
    added = add_passkey(client, device)
    refused = client.delete(f"/api/core/passkeys/{added['id']}", headers={"Origin": MVD})
    assert refused.status_code == 409
    assert "last way to sign in" in refused.json()["detail"]
    assert len(client.get("/api/core/passkeys").json()) == 1
    assert passkey_sign_in(browser(core), device).status_code == 200
    denied = [e for e in core.audit.entries() if e.action == "core.passkey.remove"]
    assert [(e.outcome, "last-method" in e.target) for e in denied] == [("denied", True)]


def test_the_last_passkey_may_go_while_a_password_remains(core: Core) -> None:
    client, who = signed_in(core)
    added = add_passkey(client, Device())
    secret, _ = core.credentials.totp_begin(who)
    raw = base64.b32decode(secret + "=" * (-len(secret) % 8))
    core.credentials.totp_confirm(who, totp_code(raw, int(time.time()) // 30))
    core.credentials.set_password(who, "a long enough password")
    removed = client.delete(f"/api/core/passkeys/{added['id']}", headers={"Origin": MVD})
    assert removed.status_code == 200
    assert client.get("/api/core/passkeys").json() == []


def test_removing_the_last_passkey_still_needs_a_fresh_session(core: Core) -> None:
    client, who = signed_in(core)
    added = add_passkey(client, Device())
    narrow = browser(core)
    assert sign_in_token(narrow, restricted_token(core, who)).status_code == 200
    response = narrow.delete(f"{NEEDS_FRESH}/{added['id']}", headers={"Origin": MVD})
    assert response.status_code == 403  # the session rule comes first, as before
    assert all(e.action != "core.passkey.remove" for e in core.audit.entries())
