"""One sign-in for every estate service (ADR 0005): discovery, the key set, the code flow
with PKCE and a signed ID token, pairwise subjects, grants, refresh tied to the MVD
session, max_age and the service registry."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.credentials import TOTP_STEP, totp_code
from mvd.core.identity import Kind, Principal
from mvd.core.oidc import WRAP_FILE, thumbprint
from mvd.core.sessions import COOKIE

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
CALLBACK = "https://svc.example.test/callback"
OTHER_CALLBACK = "https://other.example.test/callback"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _admin(core: Core) -> dict[str, str]:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.service.manage")
    return strong_headers(core, core.identities.issue_token(who.id, "test")[1])


def _person(core: Core, name: str = "person-a", *services: str) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    boss = core.identities.by_name("admin") or who
    for service in services:
        core.permissions.grant(
            who, by=boss, bootstrap=True, pattern="core.service.use", scope=f"service:{service}"
        )
    return who


def _passkey_session(core: Core, person_id: str) -> str:
    """A session on a token a passkey owns, as a passkey sign-in starts (synthetic row)."""
    token_id, _ = core.identities.issue_token(person_id, "passkey")
    key = secrets.token_hex(4)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (f"pk_{key}", person_id, f"cred-{key}", token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    return sid


def _token_session(core: Core, person_id: str) -> str:
    token_id, _ = core.identities.issue_token(person_id, "plain")
    sid, _, _ = core.sessions.start(token_id)
    return sid


def _password_session(core: Core, who: Principal, method: str = "totp") -> str:
    """A real sign-in with a password and a second step (ADR 0010)."""
    core.credentials.sender = lambda recipient, subject, text: None
    if method == "mail":
        _, mailed = core.credentials.email_begin(who, "person-a@example.test")
        core.credentials.email_confirm(who, mailed)
        core.credentials.set_password(who, "correct horse battery")
        ticket, _, _ = core.credentials.check_password(who.name, "correct horse battery")
        found = core.credentials.ticket_mail_code(ticket)
        assert found is not None
        return core.credentials.second_step(ticket, found[1], "mail")[0]
    text, _ = core.credentials.totp_begin(who)
    secret = base64.b32decode(text + "=" * (-len(text) % 8))
    step = int(datetime.now(UTC).timestamp()) // TOTP_STEP
    core.credentials.totp_confirm(who, totp_code(secret, step))
    core.credentials.set_password(who, "correct horse battery")
    ticket, _, _ = core.credentials.check_password(who.name, "correct horse battery")
    return core.credentials.second_step(ticket, totp_code(secret, step + 1))[0]


def _age_session(core: Core, sid: str, minutes: int) -> None:
    from mvd.core.sessions import digest

    when = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = ? WHERE hash = ?", (when, digest(sid)))


def _register(
    client: TestClient, admin: dict[str, str], name: str = "svc", **extra: Any
) -> dict[str, Any]:
    body = {"name": name, "redirect_uris": [CALLBACK], **extra}
    made = client.post("/api/core/services", json=body, headers=admin)
    assert made.status_code == 201, made.text
    return dict(made.json())


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


def _query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def _authorize(
    client: TestClient, client_id: str, sid: str | None, challenge: str, **extra: str
) -> Any:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "scope": "openid profile",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-1",
        "nonce": "n-1",
    }
    params.update(extra)
    params = {k: v for k, v in params.items() if v != ""}
    client.cookies.clear()
    headers = {"Cookie": f"{COOKIE}={sid}"} if sid else {}
    return client.get("/oidc/authorize", params=params, headers=headers)


def _code(client: TestClient, client_id: str, sid: str, **extra: str) -> tuple[str, str]:
    verifier, challenge = _pkce()
    answer = _authorize(client, client_id, sid, challenge, **extra)
    assert answer.status_code == 303, answer.text
    location = answer.headers["location"]
    assert location.startswith(CALLBACK + "?"), location
    params = _query(location)
    assert params["state"] == "st-1"
    assert params["iss"] == MVD
    return params["code"], verifier


def _basic(client_id: str, secret: str) -> dict[str, str]:
    raw = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    return {**FORM, "Authorization": f"Basic {raw}"}


def _exchange(
    client: TestClient, service: dict[str, Any], code: str, verifier: str, **extra: str
) -> Any:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "code_verifier": verifier,
        **extra,
    }
    if service.get("client_secret"):
        return client.post(
            "/oidc/token", data=data, headers=_basic(service["client_id"], service["client_secret"])
        )
    return client.post(
        "/oidc/token", data={**data, "client_id": service["client_id"]}, headers=FORM
    )


def _refresh(client: TestClient, service: dict[str, Any], refresh: str) -> Any:
    data = {"grant_type": "refresh_token", "refresh_token": refresh}
    return client.post(
        "/oidc/token", data=data, headers=_basic(service["client_id"], service["client_secret"])
    )


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _verified(client: TestClient, id_token: str) -> dict[str, Any]:
    """The claims of an ID token after checking its signature against the key set."""
    header_b64, payload_b64, signature_b64 = id_token.split(".")
    header = json.loads(_b64d(header_b64))
    assert header["alg"] == "EdDSA"
    keys = {k["kid"]: k for k in client.get("/oidc/jwks").json()["keys"]}
    jwk = keys[header["kid"]]
    public = Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))
    public.verify(_b64d(signature_b64), f"{header_b64}.{payload_b64}".encode())
    claims: dict[str, Any] = json.loads(_b64d(payload_b64))
    return claims


def _signed_in_flow(
    core: Core, client: TestClient, name: str = "svc"
) -> tuple[dict[str, Any], Principal, str, dict[str, Any]]:
    """A registered confidential service, a person with the grant and a passkey session,
    and the token answer of one complete sign-in."""
    admin = _admin(core) if core.identities.by_name("admin") is None else None
    service = _register(client, admin or _admin_headers(core), name)
    who = core.identities.by_name("person-a") or _person(core)
    core.permissions.grant(
        who, by=who, bootstrap=True, pattern="core.service.use", scope=f"service:{name}"
    )
    sid = _passkey_session(core, who.id)
    code, verifier = _code(client, service["client_id"], sid)
    answer = _exchange(client, service, code, verifier)
    assert answer.status_code == 200, answer.text
    return service, who, sid, answer.json()


def _admin_headers(core: Core) -> dict[str, str]:
    admin = core.identities.by_name("admin")
    assert admin is not None
    return strong_headers(core, core.identities.issue_token(admin.id, "again")[1])


# -- discovery and keys --------------------------------------------------------------


def test_discovery_names_the_endpoints_and_what_is_served(client: TestClient) -> None:
    doc = client.get("/.well-known/openid-configuration").json()
    assert doc["issuer"] == MVD
    assert doc["authorization_endpoint"] == f"{MVD}/oidc/authorize"
    assert doc["token_endpoint"] == f"{MVD}/oidc/token"
    assert doc["jwks_uri"] == f"{MVD}/oidc/jwks"
    assert doc["userinfo_endpoint"] == f"{MVD}/oidc/userinfo"
    assert doc["response_types_supported"] == ["code"]
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert doc["id_token_signing_alg_values_supported"] == ["EdDSA"]
    assert doc["subject_types_supported"] == ["pairwise"]
    assert doc["request_parameter_supported"] is False
    assert doc["request_uri_parameter_supported"] is False


def test_discovery_is_off_without_a_configured_origin(tmp_path: Path) -> None:
    core = build_core(tmp_path / "plain")
    try:
        with TestClient(create_app(core), base_url=MVD) as c:
            assert c.get("/.well-known/openid-configuration").status_code == 404
            assert c.get("/oidc/jwks").status_code == 404
    finally:
        core.store.close()


def test_the_key_set_holds_an_ed25519_key_named_by_its_thumbprint(
    core: Core, client: TestClient
) -> None:
    keys = client.get("/oidc/jwks").json()["keys"]
    assert len(keys) == 1
    key = keys[0]
    assert key["kty"] == "OKP"
    assert key["crv"] == "Ed25519"
    assert key["alg"] == "EdDSA"
    assert key["use"] == "sig"
    assert key["kid"] == thumbprint(key["x"])
    assert "d" not in key
    assert len(_b64d(key["x"])) == 32


def test_the_private_key_is_sealed_and_the_wrapping_key_is_private(
    core: Core, client: TestClient, tmp_path: Path
) -> None:
    client.get("/oidc/jwks")
    wrap = tmp_path / "data" / WRAP_FILE
    assert stat.S_IMODE(os.stat(wrap).st_mode) == 0o600
    assert len(wrap.read_bytes()) == 32
    _kid, key = core.oidc.keys.current()
    raw = key.private_bytes_raw()
    with core.store.reading() as conn:
        sealed = bytes(conn.execute("SELECT sealed FROM oidc_key").fetchone()[0])
    assert raw not in sealed
    assert raw not in (tmp_path / "data" / "mvd.db").read_bytes()


def test_rotation_publishes_the_current_and_the_previous_key(
    core: Core, client: TestClient
) -> None:
    first = client.get("/oidc/jwks").json()["keys"][0]["kid"]
    second = core.oidc.keys.rotate()
    third = core.oidc.keys.rotate()
    kids = [k["kid"] for k in client.get("/oidc/jwks").json()["keys"]]
    assert kids == [third, second]
    assert first not in kids
    assert core.oidc.keys.current()[0] == third


def test_the_signing_key_survives_a_restart(tmp_path: Path) -> None:
    first = build_core(tmp_path / "data", origins=[MVD])
    kid = first.oidc.keys.current()[0]
    first.store.close()
    again = build_core(tmp_path / "data", origins=[MVD])
    try:
        assert again.oidc.keys.current()[0] == kid
    finally:
        again.store.close()


def test_a_loose_wrapping_key_file_is_refused(core: Core, tmp_path: Path) -> None:
    from mvd.core.oidc import KeyFileError, read_or_make_wrap_key

    path = tmp_path / "loose.key"
    path.write_bytes(b"x" * 32)
    path.chmod(0o644)
    with pytest.raises(KeyFileError):
        read_or_make_wrap_key(path)


def test_two_first_users_of_a_key_file_get_the_same_key(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from mvd.core.oidc import read_or_make_wrap_key

    together = Barrier(8)

    def first_use(path: Path) -> bytes:
        together.wait(timeout=30)
        return read_or_make_wrap_key(path)

    with ThreadPoolExecutor(8) as pool:
        for turn in range(50):
            path = tmp_path / f"{turn}.key"
            assert len(set(pool.map(first_use, [path] * 8))) == 1
            assert path.stat().st_mode & 0o777 == 0o600
    assert len(list(tmp_path.glob("*.key"))) == len(list(tmp_path.iterdir()))


# -- the code flow ---------------------------------------------------------------


def test_a_full_sign_in_gives_a_signed_id_token_and_userinfo(
    core: Core, client: TestClient
) -> None:
    service, who, _, answer = _signed_in_flow(core, client)
    assert answer["token_type"] == "Bearer"
    assert answer["expires_in"] == 3600
    claims = _verified(client, answer["id_token"])
    assert claims["iss"] == MVD
    assert claims["aud"] == service["client_id"]
    assert claims["azp"] == service["client_id"]
    assert claims["name"] == "person-a"
    assert claims["nonce"] == "n-1"
    assert claims["amr"] == ["pop", "user"]
    assert claims["acr"] == "mvd:passkey"
    assert 0 < claims["exp"] - claims["iat"] <= 3600
    assert claims["auth_time"] <= claims["iat"]
    assert claims["sub"] != who.id
    assert who.id not in answer["id_token"]
    assert "email" not in claims
    info = client.get("/oidc/userinfo", headers=_bearer(answer["access_token"]))
    assert info.status_code == 200
    assert info.json() == {"sub": claims["sub"], "name": "person-a"}
    assert info.headers["cache-control"] == "no-store"
    entries = [e for e in core.audit.recent(50) if e.action == "core.service.use"]
    assert entries
    assert entries[0].outcome == "ok"
    assert "service:svc" in entries[0].target


def test_token_answers_are_never_cached(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    code, verifier = _code(client, service["client_id"], _passkey_session(core, who.id))
    answer = _exchange(client, service, code, verifier)
    assert answer.headers["cache-control"] == "no-store"
    bad = _exchange(client, service, "mvdoc_nope", verifier)
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_grant"
    assert bad.headers["cache-control"] == "no-store"


def test_a_token_sign_in_says_so_in_amr(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    code, verifier = _code(client, service["client_id"], _token_session(core, who.id))
    claims = _verified(client, _exchange(client, service, code, verifier).json()["id_token"])
    assert claims["amr"] == ["pwd"]
    assert claims["acr"] == "mvd:secret"


@pytest.mark.parametrize(
    ("method", "amr"), [("totp", ["pwd", "otp", "mfa"]), ("mail", ["pwd", "mca"])]
)
def test_a_password_sign_in_never_claims_a_passkey(
    core: Core, client: TestClient, method: str, amr: list[str]
) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _password_session(core, who, method)
    code, verifier = _code(client, service["client_id"], sid)
    answer = _exchange(client, service, code, verifier).json()
    claims = _verified(client, answer["id_token"])
    assert claims["amr"] == amr
    assert claims["acr"] == "mvd:strong"
    # A renewed ID token says the same.
    renewed = _refresh(client, service, answer["refresh_token"]).json()
    claims = _verified(client, renewed["id_token"])
    assert (claims["amr"], claims["acr"]) == (amr, "mvd:strong")


def test_a_password_sign_in_from_before_the_upgrade_keeps_working(
    core: Core, client: TestClient
) -> None:
    """Before the second step was recorded: MVD knows it was a password with some second
    step, and says no more than that, also for a grant stored as a passkey sign-in."""
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _password_session(core, who)
    code, verifier = _code(client, service["client_id"], sid)
    first = _exchange(client, service, code, verifier).json()
    with core.store.transaction() as conn:
        conn.execute("UPDATE password_token SET second_step = NULL")
        conn.execute("UPDATE oidc_grant SET by_passkey = 1")
    live = core.sessions.lookup(sid)
    assert live is not None
    assert live.strong
    answer = _refresh(client, service, first["refresh_token"])
    assert answer.status_code == 200
    claims = _verified(client, answer.json()["id_token"])
    assert claims["amr"] == ["pwd"]
    assert claims["acr"] == "mvd:strong"


def test_a_password_sign_in_still_satisfies_max_age(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    _code(client, service["client_id"], _password_session(core, who), max_age="300")


def test_the_subject_is_pairwise_and_stable(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    one = _register(client, admin, "svc")
    two = _register(client, admin, "other", redirect_uris=[CALLBACK])
    who = _person(core, "person-a", "svc", "other")
    sid = _passkey_session(core, who.id)

    def sub(service: dict[str, Any]) -> str:
        code, verifier = _code(client, service["client_id"], sid)
        answer = _exchange(client, service, code, verifier).json()
        return str(_verified(client, answer["id_token"])["sub"])

    first = sub(one)
    assert sub(one) == first
    assert sub(two) != first
    other_person = _person(core, "person-b", "svc")
    code, verifier = _code(client, one["client_id"], _passkey_session(core, other_person.id))
    claims = _verified(client, _exchange(client, one, code, verifier).json()["id_token"])
    assert claims["sub"] != first


def test_without_the_grant_the_service_gets_access_denied_only(
    core: Core, client: TestClient
) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "elsewhere")
    _, challenge = _pkce()
    answer = _authorize(client, service["client_id"], _passkey_session(core, who.id), challenge)
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith(CALLBACK)
    params = _query(location)
    assert params["error"] == "access_denied"
    assert set(params) == {"error", "error_description", "iss", "state"}
    assert "person-a" not in location
    denied = [e for e in core.audit.recent(50) if e.action == "core.service.use"]
    assert denied
    assert denied[0].outcome == "denied"


def test_a_disabled_service_cannot_sign_anyone_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    service, _, sid, answer = _signed_in_flow(core, client)
    off = client.post("/api/core/services/svc/disable", headers=admin)
    assert off.status_code == 200
    assert off.json() == {"disabled": True, "changed": True}
    _, challenge = _pkce()
    refused = _authorize(client, service["client_id"], sid, challenge)
    assert refused.status_code == 400
    assert "location" not in refused.headers
    assert _refresh(client, service, answer["refresh_token"]).json()["error"] == "invalid_client"
    info = client.get("/oidc/userinfo", headers=_bearer(answer["access_token"]))
    assert info.status_code == 401


def test_an_unregistered_redirect_address_is_never_followed(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    _, challenge = _pkce()
    for uri in (OTHER_CALLBACK, CALLBACK + "/", CALLBACK + "?x=1", ""):
        answer = _authorize(client, service["client_id"], sid, challenge, redirect_uri=uri)
        assert answer.status_code == 400, uri
        assert "location" not in answer.headers
    unknown = _authorize(client, "mvdsvc_unknown", sid, challenge)
    assert unknown.status_code == 400


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"request": "eyJ"}, "request_not_supported"),
        ({"request_uri": "https://svc.example.test/r"}, "request_uri_not_supported"),
        ({"scope": "profile"}, "invalid_scope"),
        ({"scope": "openid email"}, "invalid_scope"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"response_mode": "fragment"}, "invalid_request"),
        ({"prompt": "consent"}, "invalid_request"),
        ({"max_age": "-1"}, "invalid_request"),
        ({"nonce": "n" * 501}, "invalid_request"),
    ],
)
def test_a_bad_request_goes_back_with_an_error(
    core: Core, client: TestClient, extra: dict[str, str], error: str
) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    _, challenge = _pkce()
    answer = _authorize(
        client, service["client_id"], _passkey_session(core, who.id), challenge, **extra
    )
    assert answer.status_code == 303, answer.text
    params = _query(answer.headers["location"])
    assert params["error"] == error
    assert "code" not in params
    assert params["state"] == "st-1"


def test_a_repeated_or_overlong_parameter_is_refused_here(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    query = f"client_id={service['client_id']}&client_id=x"
    assert client.get(f"/oidc/authorize?{query}").status_code == 400
    long_state = "s" * 3000
    _, challenge = _pkce()
    answer = _authorize(client, service["client_id"], None, challenge, state=long_state)
    assert answer.status_code == 400


def test_a_code_works_once_and_a_replay_ends_the_sign_in(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    code, verifier = _code(client, service["client_id"], _passkey_session(core, who.id))
    first = _exchange(client, service, code, verifier)
    assert first.status_code == 200
    again = _exchange(client, service, code, verifier)
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"
    assert _refresh(client, service, first.json()["refresh_token"]).status_code == 400
    info = client.get("/oidc/userinfo", headers=_bearer(first.json()["access_token"]))
    assert info.status_code == 401


def test_a_wrong_verifier_or_redirect_spends_the_code(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    code, verifier = _code(client, service["client_id"], sid)
    wrong = _exchange(client, service, code, secrets.token_urlsafe(48))
    assert wrong.json()["error"] == "invalid_grant"
    assert _exchange(client, service, code, verifier).status_code == 400
    code, verifier = _code(client, service["client_id"], sid)
    moved = _exchange(client, service, code, verifier, redirect_uri=OTHER_CALLBACK)
    assert moved.json()["error"] == "invalid_grant"


def test_an_expired_code_is_refused(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    code, verifier = _code(client, service["client_id"], _passkey_session(core, who.id))
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_code SET expires_at = '2000-01-01T00:00:00+00:00'")
    assert _exchange(client, service, code, verifier).json()["error"] == "invalid_grant"


def test_a_confidential_client_must_prove_its_secret(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    code, verifier = _code(client, service["client_id"], sid)
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "code_verifier": verifier,
    }
    wrong = client.post(
        "/oidc/token", data=data, headers=_basic(service["client_id"], "mvdss_wrong")
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"] == "invalid_client"
    assert wrong.headers["www-authenticate"].startswith("Basic")
    bare = client.post(
        "/oidc/token", data={**data, "client_id": service["client_id"]}, headers=FORM
    )
    assert bare.status_code == 401
    both = client.post(
        "/oidc/token",
        data={**data, "client_secret": service["client_secret"]},
        headers=_basic(service["client_id"], service["client_secret"]),
    )
    assert both.status_code == 401
    # client_secret_post works too.
    posted = client.post(
        "/oidc/token",
        data={**data, "client_id": service["client_id"], "client_secret": service["client_secret"]},
        headers=FORM,
    )
    assert posted.status_code == 200, posted.text


def test_a_public_client_uses_pkce_only_and_may_not_send_a_secret(
    core: Core, client: TestClient
) -> None:
    service = _register(client, _admin(core), confidential=False)
    assert service["client_secret"] is None
    assert service["confidential"] is False
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    code, verifier = _code(client, service["client_id"], sid)
    with_secret = client.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
            "client_id": service["client_id"],
            "client_secret": "mvdss_guess",
        },
        headers=FORM,
    )
    assert with_secret.status_code == 401
    code, verifier = _code(client, service["client_id"], sid)
    assert _exchange(client, service, code, verifier).status_code == 200


# -- refresh and the MVD session ---------------------------------------------------


def test_refresh_rotates_and_a_reused_refresh_token_ends_the_sign_in(
    core: Core, client: TestClient
) -> None:
    service, _, _, answer = _signed_in_flow(core, client)
    renewed = _refresh(client, service, answer["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    fresh = renewed.json()
    assert fresh["refresh_token"] != answer["refresh_token"]
    claims = _verified(client, fresh["id_token"])
    assert "nonce" not in claims
    assert claims["auth_time"] == _verified(client, answer["id_token"])["auth_time"]
    replay = _refresh(client, service, answer["refresh_token"])
    assert replay.json()["error"] == "invalid_grant"
    assert _refresh(client, service, fresh["refresh_token"]).status_code == 400


def test_refresh_stops_when_the_mvd_session_ends(core: Core, client: TestClient) -> None:
    service, _, sid, answer = _signed_in_flow(core, client)
    client.cookies.clear()
    out = client.delete("/api/core/session", headers={**ORIGIN, "Cookie": f"{COOKIE}={sid}"})
    assert out.status_code == 200
    ended = _refresh(client, service, answer["refresh_token"])
    assert ended.status_code == 400
    assert ended.json()["error"] == "invalid_grant"
    info = client.get("/oidc/userinfo", headers=_bearer(answer["access_token"]))
    assert info.status_code == 401


def test_refresh_stops_when_the_grant_is_revoked(core: Core, client: TestClient) -> None:
    service, who, _, answer = _signed_in_flow(core, client)
    for grant in core.permissions.grants(who):
        if grant.pattern == "core.service.use":
            core.permissions.revoke(grant.id)
    assert _refresh(client, service, answer["refresh_token"]).status_code == 400


def test_a_refresh_token_belongs_to_its_service(core: Core, client: TestClient) -> None:
    _, _, _, answer = _signed_in_flow(core, client)
    other = _register(client, _admin_headers(core), "other")
    assert _refresh(client, other, answer["refresh_token"]).status_code == 400


# -- signing in first, prompt and max_age --------------------------------------------


def test_without_a_session_the_person_signs_in_at_mvd_and_comes_back(
    core: Core, client: TestClient
) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    verifier, challenge = _pkce()
    answer = _authorize(client, service["client_id"], None, challenge)
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith("/#/oidc?request=oidr_")
    request_id = location.split("request=")[1]
    sid = _passkey_session(core, who.id)
    cookie = {"Cookie": f"{COOKIE}={sid}"}
    page = client.get(f"/api/core/oidc/requests/{request_id}", headers=cookie)
    assert page.status_code == 200
    assert page.json() == {
        "service": "svc",
        "need": None,
        "continue": f"/oidc/resume?request={request_id}",
    }
    back = client.get(page.json()["continue"], headers=cookie)
    assert back.status_code == 303
    params = _query(back.headers["location"])
    assert _exchange(client, service, params["code"], verifier).status_code == 200
    # The request is spent.
    assert client.get(page.json()["continue"], headers=cookie).status_code == 404


def test_prompt_none_without_a_session_answers_login_required(
    core: Core, client: TestClient
) -> None:
    service = _register(client, _admin(core))
    _, challenge = _pkce()
    answer = _authorize(client, service["client_id"], None, challenge, prompt="none")
    assert _query(answer.headers["location"])["error"] == "login_required"


def test_prompt_login_asks_for_a_new_sign_in(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    _age_session(core, sid, 1)
    _, challenge = _pkce()
    answer = _authorize(client, service["client_id"], sid, challenge, prompt="login")
    request_id = answer.headers["location"].split("request=")[1]
    page = client.get(
        f"/api/core/oidc/requests/{request_id}", headers={"Cookie": f"{COOKIE}={sid}"}
    )
    assert page.json()["need"] == "fresh"
    new_sid = _passkey_session(core, who.id)
    back = client.get(
        f"/oidc/resume?request={request_id}", headers={"Cookie": f"{COOKIE}={new_sid}"}
    )
    assert "code" in _query(back.headers["location"])


def test_a_remembered_device_asks_for_the_passkey_at_a_new_service(
    core: Core, client: TestClient
) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    _, challenge = _pkce()
    sid = _passkey_session(core, who.id)
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET remembered = 1")
    good = _authorize(client, service["client_id"], sid, challenge)
    assert "code=" in good.headers["location"]
    _age_session(core, sid, 60 * 13)
    asked = _authorize(client, service["client_id"], sid, challenge)
    assert asked.headers["location"].startswith("/#/oidc?request=")
    silent = _authorize(client, service["client_id"], sid, challenge, prompt="none")
    assert "error=login_required" in silent.headers["location"]


def test_max_age_asks_for_a_fresh_passkey_sign_in(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    old = _passkey_session(core, who.id)
    _age_session(core, old, 10)
    _, challenge = _pkce()
    stale = _authorize(client, service["client_id"], old, challenge, max_age="60")
    assert stale.headers["location"].startswith("/#/oidc?request=")
    request_id = stale.headers["location"].split("request=")[1]
    page = client.get(
        f"/api/core/oidc/requests/{request_id}", headers={"Cookie": f"{COOKIE}={old}"}
    )
    assert page.json()["need"] == "passkey"
    # A token session never counts as a passkey sign-in, however young.
    token_sid = _token_session(core, who.id)
    back = client.get(
        f"/oidc/resume?request={request_id}", headers={"Cookie": f"{COOKIE}={token_sid}"}
    )
    assert back.headers["location"].startswith("/#/oidc?request=")
    # With prompt=none the service hears it cannot happen silently.
    silent = _authorize(client, service["client_id"], old, challenge, max_age="60", prompt="none")
    assert _query(silent.headers["location"])["error"] == "login_required"
    # A new passkey sign-in, even with max_age=0, satisfies the request.
    verifier, challenge = _pkce()
    zero = _authorize(client, service["client_id"], old, challenge, max_age="0")
    request_id = zero.headers["location"].split("request=")[1]
    new_sid = _passkey_session(core, who.id)
    done = client.get(
        f"/oidc/resume?request={request_id}", headers={"Cookie": f"{COOKIE}={new_sid}"}
    )
    code = _query(done.headers["location"])["code"]
    claims = _verified(client, _exchange(client, service, code, verifier).json()["id_token"])
    assert claims["amr"] == ["pop", "user"]
    assert claims["auth_time"] >= int(datetime.now(UTC).timestamp()) - 60


def test_a_recent_passkey_sign_in_satisfies_max_age(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    _code(client, service["client_id"], sid, max_age="300")


# -- the registry ------------------------------------------------------------------


def test_registering_shows_the_secret_once_and_keeps_a_digest(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    service = _register(client, admin, logout_uri="https://svc.example.test/logout")
    secret = service["client_secret"]
    assert secret.startswith("mvdss_")
    assert service["confidential"] is True
    listed = client.get("/api/core/services", headers=admin).json()
    assert [s["name"] for s in listed] == ["svc"]
    assert "client_secret" not in listed[0]
    assert listed[0]["logout_uri"] == "https://svc.example.test/logout"
    with core.store.reading() as conn:
        stored = conn.execute("SELECT secret_hash FROM oidc_service").fetchone()[0]
    assert stored == hashlib.sha256(secret.encode()).hexdigest()
    assert secret.encode() not in (Path(core.store.path)).read_bytes()


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Bad Name", "redirect_uris": [CALLBACK]},
        {"name": "svc", "redirect_uris": ["http://svc.example.test/cb"]},
        {"name": "svc", "redirect_uris": ["https://svc.example.test/*"]},
        {"name": "svc", "redirect_uris": [CALLBACK + "#x"]},
        {"name": "svc", "redirect_uris": [CALLBACK, CALLBACK]},
        {"name": "svc", "redirect_uris": [f"https://svc.example.test/{i}" for i in range(11)]},
        {"name": "svc", "redirect_uris": [CALLBACK], "logout_uri": "http://svc.example.test/x"},
    ],
)
def test_a_bad_registration_is_refused(
    core: Core, client: TestClient, body: dict[str, Any]
) -> None:
    answer = client.post("/api/core/services", json=body, headers=_admin(core))
    assert answer.status_code in (400, 422), answer.text
    assert core.oidc.services() == []


def test_a_name_is_registered_once(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _register(client, admin)
    again = client.post(
        "/api/core/services", json={"name": "svc", "redirect_uris": [CALLBACK]}, headers=admin
    )
    assert again.status_code == 400


def test_managing_services_needs_the_right_and_is_audited(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    plain = core.identities.add("plain", Kind.PERSON)
    core.permissions.grant(plain, by=plain, bootstrap=True, pattern="monitoring.*")
    other = strong_headers(core, core.identities.issue_token(plain.id, "t")[1])
    body = {"name": "svc", "redirect_uris": [CALLBACK]}
    assert client.post("/api/core/services", json=body, headers=other).status_code == 403
    assert client.get("/api/core/services", headers=other).status_code == 403
    service = _register(client, admin)
    assert client.post("/api/core/services/svc/secret", headers=other).status_code == 403
    assert client.post("/api/core/services/svc/disable", headers=other).status_code == 403
    rotated = client.post("/api/core/services/svc/secret", headers=admin)
    assert rotated.status_code == 200
    new_secret = rotated.json()["client_secret"]
    assert new_secret != service["client_secret"]
    with pytest.raises(Exception, match="client authentication"):
        core.oidc.authenticate_client(service["client_id"], service["client_secret"])
    assert core.oidc.authenticate_client(service["client_id"], new_secret).name == "svc"
    assert client.post("/api/core/services/svc/disable", headers=admin).status_code == 200
    assert client.post("/api/core/services/nope/disable", headers=admin).status_code == 404
    entries = [e for e in core.audit.recent(100) if e.action == "core.service.manage"]
    outcomes = sorted((e.outcome, e.target.split()[0]) for e in entries)
    assert outcomes.count(("ok", "service:svc")) == 3
    assert ("denied", "service:svc") in outcomes
    assert all(secret not in e.target for e in entries for secret in (new_secret,))


def test_management_actions_are_registered_with_their_risk(core: Core) -> None:
    from mvd.core.actions import Risk
    from mvd.core.web import RISKY_ACTIONS

    assert core.actions.get("core.service.manage").risk is Risk.RISKY
    assert "core.service.manage" in RISKY_ACTIONS
    assert core.actions.get("core.service.use").risk is Risk.WRITE
    assert core.actions.get("core.service.read").risk is Risk.READ


def test_the_sign_in_page_api_needs_a_browser_session(core: Core, client: TestClient) -> None:
    service = _register(client, _admin(core))
    _, challenge = _pkce()
    answer = _authorize(client, service["client_id"], None, challenge)
    request_id = answer.headers["location"].split("request=")[1]
    assert client.get(f"/api/core/oidc/requests/{request_id}").status_code == 401
    who = _person(core, "person-a", "svc")
    token = core.identities.issue_token(who.id, "t")[1]
    bearer = client.get(f"/api/core/oidc/requests/{request_id}", headers=_bearer(token))
    assert bearer.status_code == 403
    sid = _passkey_session(core, who.id)
    cookie = {"Cookie": f"{COOKIE}={sid}"}
    assert client.get("/api/core/oidc/requests/oidr_unknown", headers=cookie).status_code == 404


def test_the_sign_in_page_is_served_with_its_texts(client: TestClient) -> None:
    import re

    from mvd.core import i18n

    page = client.get("/static/oidc.js")
    assert page.status_code == 200
    assert "export async function showOidc" in page.text
    # It only follows the address the server built.
    assert "location.assign(answer.continue)" in page.text
    keys = set(re.findall(r'"(oidc\.[a-z_.]+)"', page.text))
    assert keys
    folder = Path(i18n.__file__).parent
    for lang in ("en", "nl"):
        texts = json.loads((folder / f"{lang}.json").read_text(encoding="utf-8"))
        assert sorted(k for k in keys if k not in texts) == [], lang


def test_a_refresh_keeps_the_issuer_of_its_sign_in(tmp_path: Path) -> None:
    other = "https://mvd-b.example.test"
    built = build_core(tmp_path / "data", origins=[MVD, other])
    try:
        with TestClient(create_app(built), base_url=MVD, follow_redirects=False) as client:
            service, _, _, answer = _signed_in_flow(built, client)
        with TestClient(create_app(built), base_url=other, follow_redirects=False) as elsewhere:
            moved = _refresh(elsewhere, service, answer["refresh_token"])
            assert moved.json()["error"] == "invalid_grant"
        with TestClient(create_app(built), base_url=MVD, follow_redirects=False) as client:
            same = _refresh(client, service, answer["refresh_token"])
            assert same.status_code == 200, same.text
            assert _verified(client, same.json()["id_token"])["iss"] == MVD
    finally:
        built.store.close()


def test_the_token_endpoint_never_asks_for_the_key_inside_its_transaction(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One lock order: the signing key is resolved before the store is taken."""
    keys = core.oidc.keys
    original = keys.current

    def guarded() -> Any:
        busy = core.store._conn.in_transaction
        assert not busy, "signing key asked for inside a transaction"
        return original()

    monkeypatch.setattr(keys, "current", guarded)
    service, _, _, answer = _signed_in_flow(core, client)
    assert _refresh(client, service, answer["refresh_token"]).status_code == 200


def test_a_non_ascii_redirect_address_is_compared_without_an_error(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    service = _register(client, admin, "svc")
    who = _person(core)
    core.permissions.grant(
        who, by=who, bootstrap=True, pattern="core.service.use", scope="service:svc"
    )
    code, verifier = _code(client, service["client_id"], _passkey_session(core, who.id))
    answer = _exchange(
        client, service, code, verifier, redirect_uri="https://svc.example.test/café"
    )
    assert (answer.status_code, answer.json()["error"]) == (400, "invalid_grant")
