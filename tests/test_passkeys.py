"""Passkey sign-in and browser sessions: a small software authenticator (ES256, attestation
"none") drives the real py_webauthn checks through the assembled app. Synthetic data only."""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Iterator
from pathlib import Path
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
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.passkeys import OriginError, Origins
from mvd.core.sessions import SessionError

MVD = "https://mvd.example.test"
HUB = "https://hub.example.test"
EVIL = "https://evil.example.test"
SESSION = "/api/core/session"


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
    who, token = person(core, name)
    client = browser(core)
    assert sign_in_token(client, token).status_code == 200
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
    assert cookie.startswith("mvd_session=")
    for flag in ("httponly", "secure", "samesite=strict", "path=/"):
        assert flag in cookie
    assert "max-age=" in cookie
    assert client.get("/api/core/me").json()["name"] == "person-a"


def test_the_store_keeps_only_a_digest_of_the_session_id(core: Core, client: TestClient) -> None:
    _, token = person(core)
    sid = sign_in_token(client, token).cookies["mvd_session"]
    with core.store.reading() as conn:
        hashes_ = [r[0] for r in conn.execute("SELECT hash FROM web_session")]
    assert hashes_ == [hashlib.sha256(sid.encode()).hexdigest()]
    assert sid not in hashes_


def test_a_new_sign_in_replaces_the_older_session_of_that_browser(core: Core) -> None:
    _, token = person(core)
    first = browser(core)
    old = sign_in_token(first, token).cookies["mvd_session"]
    sign_in_token(first, token)
    stale = browser(core)
    stale.cookies.set("mvd_session", old)
    assert stale.get("/api/core/me").status_code == 401
    assert first.get("/api/core/me").status_code == 200


def test_sign_out_ends_the_session_and_clears_the_cookie(core: Core) -> None:
    client, _ = signed_in(core)
    sid = client.cookies["mvd_session"]
    response = client.delete(SESSION, headers={"Origin": MVD})
    assert response.status_code == 200
    assert "max-age=0" in response.headers["set-cookie"].lower()
    other = browser(core)
    other.cookies.set("mvd_session", sid)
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
    assert any("mvd_session=" in c and "httponly" in c.lower() for c in cookie)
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
    assert "mvd_passkey_binding" in asker.cookies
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
    assert client.get("/api/core/passkeys").json() == []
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
    assert statuses == [200, 200, 400]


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
    again = browser(core).post(f"{SESSION}/link", json={"secret": secret})
    assert again.status_code == 401
    assert core.audit.entries()[-1].outcome == "failed"


def test_a_sign_in_link_expires(core: Core, client: TestClient) -> None:
    who, _ = person(core)
    secret = core.sessions.new_link(who.id)
    sql(core, "UPDATE signin_link SET expires_at = '2000-01-01T00:00:00.000000+00:00'")
    assert client.post(f"{SESSION}/link", json={"secret": secret}).status_code == 401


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
        response = browser(reopened).post(f"{SESSION}/link", json={"secret": secret})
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
