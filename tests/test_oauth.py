"""OAuth for MCP clients (ADR 0003 decisions 9a and 10): discovery, consent with a role,
PKCE, short-lived access tokens, rotating refresh tokens, revocation."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app, rights_list
from mvd.core import oauth
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.oauth import OAuthError, redirect_matches, resource_matches, valid_redirect_uri
from mvd.core.passkeys import Origins
from mvd.core.permissions import Mode
from mvd.core.web_oauth import suggested_name

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}
DOC_URL = "https://client.example.test/oauth/client.json"
CALLBACK = "https://client.example.test/callback"
DOCUMENTS: dict[str, Any] = {}
JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"
ASSERTION = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


def fake_fetch(url: str) -> bytes:
    if url not in DOCUMENTS:
        raise OAuthError("invalid_client", "not found")
    return json.dumps(DOCUMENTS[url]).encode()


@pytest.fixture(autouse=True)
def documents() -> None:
    DOCUMENTS.clear()
    DOCUMENTS[DOC_URL] = {
        "client_id": DOC_URL,
        "client_name": "Example Client",
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
    }


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], oauth_fetch=fake_fetch)
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        yield c


def _admin(core: Core) -> str:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return core.identities.issue_token(who.id, "test")[1]


def _signed_in(client: TestClient, token: str) -> None:
    """A browser signed in as with a passkey: connecting asks a strong sign-in."""
    answer = client.post("/api/core/session", json={"token": token}, headers=ORIGIN)
    assert answer.status_code == 200
    make_strong(client.app.state.core, client)  # type: ignore[attr-defined]


def _role(client: TestClient) -> str:
    made = client.post("/api/core/estate/roles", json={"name": "watcher"}, headers=ORIGIN)
    role_id = str(made.json()["id"])
    granted = client.post(
        f"/api/core/estate/roles/{role_id}/grants",
        json={"pattern": "monitoring.status.read"},
        headers=ORIGIN,
    )
    assert granted.status_code == 201, granted.text
    return role_id


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


def _authorize(client: TestClient, **extra: str) -> Any:
    _, challenge = _pkce()
    params = {
        "response_type": "code",
        "client_id": DOC_URL,
        "redirect_uri": CALLBACK,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
        "resource": f"{MVD}/mcp",
    }
    params.update(extra)
    return client.get("/oauth/authorize", params={k: v for k, v in params.items() if v})


def _query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def _consent(
    client: TestClient, admin_token: str, role_id: str, name: str = "example", **extra: str
) -> tuple[str, str]:
    """Run authorize and approve as the signed-in admin: ``(code, verifier)``."""
    verifier, challenge = _pkce()
    started = _authorize(client, code_challenge=challenge, **extra)
    assert started.status_code == 303, started.text
    request_id = started.headers["location"].split("request=")[1]
    _signed_in(client, admin_token)
    shown = client.get(f"/api/core/oauth/requests/{request_id}")
    assert shown.status_code == 200, shown.text
    decided = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "role": role_id, "name": name, "days": 30},
        headers=ORIGIN,
    )
    assert decided.status_code == 200, decided.text
    back = _query(decided.json()["redirect"])
    assert back["state"] == "xyz"
    assert back["iss"] == MVD
    client.cookies.clear()
    return back["code"], verifier


def _token(client: TestClient, **fields: str) -> Any:
    return client.post("/oauth/token", data={"client_id": DOC_URL, **fields}, headers=FORM)


def _exchange(client: TestClient, code: str, verifier: str) -> Any:
    return _token(
        client,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        redirect_uri=CALLBACK,
        resource=f"{MVD}/mcp",
    )


def _tools(client: TestClient, token: str) -> Any:
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )


def _connected(core: Core, client: TestClient) -> dict[str, Any]:
    admin = _admin(core)
    _signed_in(client, admin)
    role_id = _role(client)
    code, verifier = _consent(client, admin, role_id)
    answer = _exchange(client, code, verifier)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"
    return {**answer.json(), "admin": admin, "role": role_id, "code": code, "verifier": verifier}


# -- discovery ------------------------------------------------------------------------


def test_the_mcp_server_says_where_to_sign_in(client: TestClient) -> None:
    refused = client.post("/mcp", json={}, headers=MCP_HEADERS)
    assert refused.status_code == 401
    assert refused.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{MVD}/.well-known/oauth-protected-resource/mcp", scope="mcp"'
    )
    bare = client.post("/", json={}, headers=MCP_HEADERS)
    assert bare.status_code == 401
    assert bare.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{MVD}/.well-known/oauth-protected-resource", scope="mcp"'
    )
    # Each names the address it is for: a client compares them.
    for path, resource in (
        ("/.well-known/oauth-protected-resource/mcp", f"{MVD}/mcp"),
        ("/.well-known/oauth-protected-resource", MVD),
    ):
        meta = client.get(path).json()
        assert meta["resource"] == resource
        assert meta["authorization_servers"] == [MVD]
        assert meta["scopes_supported"] == ["mcp"]
    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == MVD
    assert server["scopes_supported"] == ["mcp", "offline_access"]
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["client_id_metadata_document_supported"] is True
    assert server["authorization_response_iss_parameter_supported"] is True
    assert server["token_endpoint_auth_methods_supported"] == ["none"]


@pytest.mark.parametrize("resource", [MVD, f"{MVD}/", f"{MVD}/mcp", ""])
def test_an_ai_service_on_the_bare_address_connects_and_works(
    core: Core, client: TestClient, resource: str
) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    role_id = _role(client)
    code, verifier = _consent(client, admin, role_id, resource=resource)
    asked = {"resource": resource} if resource else {}
    got = _token(
        client,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        redirect_uri=CALLBACK,
        **asked,
    )
    assert got.status_code == 200, got.text
    again = _token(
        client, grant_type="refresh_token", refresh_token=got.json()["refresh_token"], **asked
    )
    assert again.status_code == 200, again.text
    key = {"Authorization": f"Bearer {again.json()['access_token']}"}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    answers = [
        client.post(path, json=call, headers={**MCP_HEADERS, **key}) for path in ("/", "/mcp")
    ]
    assert [a.status_code for a in answers] == [200, 200]
    assert answers[0].json() == answers[1].json()
    # A stream is answered as on /mcp, never with the page.
    stream = {"Accept": "text/event-stream", **key}
    assert (
        client.get("/", headers=stream).status_code
        == client.get("/mcp", headers=stream).status_code
    )


def test_the_bare_address_still_opens_the_page_and_takes_no_session(
    core: Core, client: TestClient
) -> None:
    browser = "text/html,application/xhtml+xml,*/*;q=0.8"
    for accept in (browser, "*/*", "text/html, text/event-stream"):
        page = client.get("/", headers={"Accept": accept})
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
    _signed_in(client, _admin(core))
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/", json=call, headers={**MCP_HEADERS, **ORIGIN}).status_code == 401
    other = {**MCP_HEADERS, "Origin": "https://other.example.test"}
    assert client.post("/", json=call, headers=other).status_code == 403


def test_a_scan_of_the_bare_address_leaves_the_log_to_failed_sign_ins(
    core: Core, client: TestClient
) -> None:
    def refused() -> list[str]:
        return [e.target for e in core.audit.entries() if e.action == "core.session.start"]

    for _ in range(40):
        assert client.post("/", json={}, headers=MCP_HEADERS).status_code == 401
    assert refused() == []
    wrong = {**MCP_HEADERS, "Authorization": "Bearer nothing"}
    assert client.post("/", json={}, headers=wrong).status_code == 401
    assert len(refused()) == 1


def test_oauth_is_off_on_an_address_that_is_not_configured(core: Core) -> None:
    with TestClient(create_app(core), base_url="https://other.example.test") as other:
        assert other.get("/.well-known/oauth-authorization-server").status_code == 404
        assert other.get("/oauth/authorize").status_code == 404
        refused = other.post("/mcp", json={}, headers=MCP_HEADERS)
        assert refused.headers["www-authenticate"] == "Bearer"


def test_the_default_https_port_is_the_same_address(core: Core, client: TestClient) -> None:
    server = "/.well-known/oauth-authorization-server"
    plain = client.get(server)
    named = client.get(server, headers={"Host": "MVD.example.test:443"})
    assert named.status_code == 200
    assert named.json() == plain.json()
    assert named.json()["issuer"] == MVD
    refused = client.post("/mcp", json={}, headers={**MCP_HEADERS, "Host": "mvd.example.test:443"})
    assert f'resource_metadata="{MVD}/' in refused.headers["www-authenticate"]
    # An access token keeps its audience: the same server, named with its default port.
    token = _connected(core, client)["access_token"]
    auth = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for host, status in (("mvd.example.test:443", 200), ("mvd.example.test:8443", 401)):
        answer = client.post("/mcp", json=ask, headers={**auth, "Host": host})
        assert answer.status_code == status, host


@pytest.mark.parametrize(
    "host",
    [
        "mvd.example.test:80",
        "mvd.example.test:8443",
        "mvd.example.test:0443",
        "mvd.example.test:443:443",
        "mvd.example.test:",
        "mvd.example.test.:443",
        "other.example.test:443",
        "x@mvd.example.test:443",
        ":443",
    ],
)
def test_any_other_port_or_host_is_another_address(client: TestClient, host: str) -> None:
    server = "/.well-known/oauth-authorization-server"
    assert client.get(server, headers={"Host": host}).status_code == 404


# -- the whole flow -------------------------------------------------------------------


def test_a_person_connects_a_client_with_oauth_and_picks_the_role(
    core: Core, client: TestClient
) -> None:
    got = _connected(core, client)
    assert got["token_type"] == "Bearer"
    assert got["expires_in"] == 15 * 60
    assert got["access_token"].startswith("mvda_")
    assert got["refresh_token"].startswith("mvdr_")
    listed = _tools(client, got["access_token"])
    assert listed.status_code == 200, listed.text
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert "monitoring_status" in names
    assert "core_audit_read" not in names  # the role, not the admin who connected it
    entity = core.identities.by_name("example")
    assert entity is not None
    assert entity.kind is Kind.AGENT
    assert core.identities.created_by(entity.id) is not None


def test_an_access_token_works_only_at_the_mcp_server(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    bearer = {"Authorization": f"Bearer {got['access_token']}"}
    assert client.get("/api/core/me", headers=bearer).status_code == 401
    assert (
        client.post(
            "/api/core/session", json={"token": got["access_token"]}, headers=ORIGIN
        ).status_code
        == 401
    )
    refresh_as_access = _tools(client, got["refresh_token"])
    assert refresh_as_access.status_code == 401


def test_a_recheck_follows_the_one_access_token_not_only_its_grant(
    core: Core, client: TestClient
) -> None:
    # Introspection of an exchanged agent token rechecks the access token it came from: when
    # that token alone is revoked, the grant still stands but the recheck fails.
    got = _connected(core, client)
    found = core.oauth.lookup(got["access_token"], issuer=MVD)
    assert found is not None
    hashed = found[0]
    assert core.oauth.access_principal(hashed, issuer=MVD) is not None
    core.oauth.revoke(got["access_token"])
    assert core.oauth.access_principal(hashed, issuer=MVD) is None
    assert _tools(client, got["refresh_token"]).status_code == 401  # a refresh is no access


def test_a_refresh_token_rotates_and_a_reused_one_ends_the_grant(
    core: Core, client: TestClient
) -> None:
    got = _connected(core, client)
    renewed = _token(client, grant_type="refresh_token", refresh_token=got["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    fresh = renewed.json()
    assert fresh["refresh_token"] != got["refresh_token"]
    assert _tools(client, fresh["access_token"]).status_code == 200
    # The old refresh token comes back: someone holds a copy, so everything stops.
    again = _token(client, grant_type="refresh_token", refresh_token=got["refresh_token"])
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"
    assert _tools(client, fresh["access_token"]).status_code == 401
    later = _token(client, grant_type="refresh_token", refresh_token=fresh["refresh_token"])
    assert later.status_code == 400


def test_a_code_works_once_and_a_replay_ends_the_grant(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    replay = _exchange(client, got["code"], got["verifier"])
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"
    assert _tools(client, got["access_token"]).status_code == 401


def test_the_code_needs_the_right_verifier_client_and_redirect(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    role_id = _role(client)
    for number, wrong in enumerate(
        (
            {"code_verifier": secrets.token_urlsafe(48)},
            {"client_id": "https://other.example.test/client.json"},
            {"redirect_uri": "https://client.example.test/elsewhere"},
        )
    ):
        _signed_in(client, admin)
        code, verifier = _consent(client, admin, role_id, name=f"example-{number}")
        fields = {
            "client_id": DOC_URL,
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": CALLBACK,
            **wrong,
        }
        refused = client.post("/oauth/token", data=fields, headers=FORM)
        assert refused.status_code == 400, wrong
        # The code is spent after one try, right or wrong.
        assert _exchange(client, code, verifier).status_code == 400


def test_ending_the_assignment_stops_access_and_refresh(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    _signed_in(client, got["admin"])
    roles = client.get("/api/core/estate/roles").json()
    [assignment] = [a["id"] for r in roles for a in r["assignments"]]
    assert (
        client.delete(f"/api/core/estate/assignments/{assignment}", headers=ORIGIN).status_code
        == 200
    )
    client.cookies.clear()
    assert _tools(client, got["access_token"]).status_code == 401
    refused = _token(client, grant_type="refresh_token", refresh_token=got["refresh_token"])
    assert refused.json()["error"] == "invalid_grant"


def test_revoking_the_refresh_token_ends_the_connection(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    revoked = client.post("/oauth/revoke", data={"token": got["refresh_token"]}, headers=FORM)
    assert revoked.status_code == 200
    assert _tools(client, got["access_token"]).status_code == 401
    unknown = client.post("/oauth/revoke", data={"token": "mvdr_nothing"}, headers=FORM)
    assert unknown.status_code == 200


def test_a_person_can_say_no(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    started = _authorize(client)
    request_id = started.headers["location"].split("request=")[1]
    _signed_in(client, admin)
    said = client.post(
        f"/api/core/oauth/requests/{request_id}/decision", json={"approve": False}, headers=ORIGIN
    )
    assert said.status_code == 200, said.text
    back = _query(said.json()["redirect"])
    assert back == {"error": "access_denied", "state": "xyz", "iss": MVD}
    assert client.get(f"/api/core/oauth/requests/{request_id}").status_code == 404


def test_only_a_fresh_browser_session_decides(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    role_id = _role(client)
    client.cookies.clear()
    started = _authorize(client)
    request_id = started.headers["location"].split("request=")[1]
    bearer = {"Authorization": f"Bearer {admin}", **ORIGIN}
    assert client.get(f"/api/core/oauth/requests/{request_id}", headers=bearer).status_code in (
        401,
        403,
    )
    refused = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "role": role_id, "name": "example"},
        headers=bearer,
    )
    assert refused.status_code in (401, 403)
    assert core.identities.by_name("example") is None


def test_the_role_rules_of_connecting_apply(core: Core, client: TestClient) -> None:
    admin_token = _admin(core)
    _signed_in(client, admin_token)
    role_id = _role(client)
    admin = core.identities.by_name("admin")
    assert admin is not None
    other = core.identities.add("other-person", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern="core.role.manage")
    core.permissions.grant(other, by=admin, pattern="core.role.read")
    other_token = core.identities.issue_token(other.id, "t")[1]
    client.cookies.clear()
    started = _authorize(client)
    request_id = started.headers["location"].split("request=")[1]
    _signed_in(client, other_token)
    refused = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "role": role_id, "name": "example"},
        headers=ORIGIN,
    )
    assert refused.status_code == 400  # holds less than the role
    assert core.identities.by_name("example") is None


def test_a_taken_name_is_said_and_another_one_is_suggested(core: Core, client: TestClient) -> None:
    admin_token = _admin(core)
    _signed_in(client, admin_token)
    role_id = _role(client)
    client.cookies.clear()
    request_id = _authorize(client).headers["location"].split("request=")[1]
    _signed_in(client, admin_token)
    path = f"/api/core/oauth/requests/{request_id}"
    first = client.get(path).json()["suggested_name"]
    agent = core.identities.add(first, Kind.AGENT)
    with core.store.transaction() as conn:  # removed: its name stays taken
        conn.execute(
            "UPDATE principal SET active = 0, removed_at = '2026-01-01T00:00:00+00:00'"
            " WHERE id = ?",
            (agent.id,),
        )
    body = {"approve": True, "role": role_id, "name": first}
    refused = client.post(f"{path}/decision", json=body, headers=ORIGIN)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "name_taken"
    assert refused.json()["detail"]["name"] == first
    assert refused.json()["detail"]["free"] == f"{first}-2"
    second = client.get(path).json()["suggested_name"]
    assert second == f"{first}-2"
    done = client.post(f"{path}/decision", json={**body, "name": second}, headers=ORIGIN)
    assert done.status_code == 200, done.text


@pytest.mark.parametrize(
    ("client_name", "name"),
    [("ChatGPT", "chatgpt"), ("My AI  App!", "my-ai-app"), ("--x", "x"), ("\u4f60", "mcp-client")],
)
def test_a_suggested_name_has_safe_characters_only(client_name: str, name: str) -> None:
    assert suggested_name(client_name) == name


# -- the authorization request --------------------------------------------------------


def test_an_untrusted_client_or_redirect_is_never_redirected_to(client: TestClient) -> None:
    unknown = _authorize(client, client_id="https://nowhere.example.test/c.json")
    assert unknown.status_code == 400
    assert "location" not in unknown.headers
    elsewhere = _authorize(client, redirect_uri="https://attacker.example.test/cb")
    assert elsewhere.status_code == 400
    assert "location" not in elsewhere.headers


def test_a_metadata_document_must_name_itself(core: Core, client: TestClient) -> None:
    DOCUMENTS[DOC_URL]["client_id"] = "https://client.example.test/other.json"
    assert _authorize(client).status_code == 400


# What a client that serves many servers publishes: it prefers a signed proof, and can do without.
MANY_WAYS: dict[str, Any] = {
    "client_uri": "https://client.example.test/",
    "client_ip_ranges_uri": "https://client.example.test/ranges.json",
    "logo_uri": "https://client.example.test/logo.png",
    "token_endpoint_auth_method": "private_key_jwt",
    "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
    "grant_types": ["authorization_code", "refresh_token", JWT_BEARER],
    "response_types": ["code"],
    "token_endpoint_auth_signing_alg": "RS256",
    "jwks_uri": "https://client.example.test/jwks.json",
}


def test_a_client_that_can_also_do_without_a_secret_connects(
    core: Core, client: TestClient
) -> None:
    DOCUMENTS[DOC_URL].update(MANY_WAYS)
    admin = _admin(core)
    _signed_in(client, admin)
    code, verifier = _consent(client, admin, _role(client))
    # It may send its proof anyway. MVD never checks it, so it neither helps nor harms: the
    # PKCE verifier decides, as for every other client.
    proof = {"client_assertion_type": ASSERTION, "client_assertion": "a.b." + "c" * 1500}
    fields = {"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK}
    answer = _token(client, **fields, code_verifier=verifier, **proof)
    assert answer.status_code == 200, answer.text
    again = {"grant_type": "refresh_token", "refresh_token": answer.json()["refresh_token"]}
    renewed = _token(client, **again, **proof)
    assert renewed.status_code == 200, renewed.text
    token = renewed.json()["refresh_token"]
    ended = client.post(
        "/oauth/revoke", data={"client_id": DOC_URL, "token": token, **proof}, headers=FORM
    )
    assert ended.status_code == 200
    gone = _token(client, grant_type="refresh_token", refresh_token=token, **proof)
    assert gone.json()["error"] == "invalid_grant"


def test_a_signed_proof_never_replaces_the_verifier(core: Core, client: TestClient) -> None:
    DOCUMENTS[DOC_URL].update(MANY_WAYS)
    admin = _admin(core)
    _signed_in(client, admin)
    code, _ = _consent(client, admin, _role(client))
    proof = {"client_assertion_type": ASSERTION, "client_assertion": "a.b.c"}
    fields = {"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK}
    assert _token(client, **fields, **proof).json()["error"] == "invalid_grant"
    # The document names this grant; MVD does not serve it.
    refused = _token(client, grant_type=JWT_BEARER, assertion="a.b.c", **proof)
    assert refused.json()["error"] == "unsupported_grant_type"


@pytest.mark.parametrize("listed", [None, [], ["private_key_jwt"], "none", {"none": 1}])
def test_a_client_that_needs_another_proof_is_refused_and_the_log_says_why(
    client: TestClient, caplog: pytest.LogCaptureFixture, listed: object
) -> None:
    DOCUMENTS[DOC_URL].update({**MANY_WAYS, "token_endpoint_auth_methods_supported": listed})
    answer = _authorize(client)
    assert answer.status_code == 400
    assert answer.json() == {"detail": "unknown client"}
    assert "only public clients" in caplog.text


def test_a_client_hears_which_scopes_it_got_and_the_log_which_it_did_not(
    core: Core, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    admin_token = _admin(core)
    _signed_in(client, admin_token)
    role_id = _role(client)
    client.cookies.clear()
    code, verifier = _consent(client, admin_token, role_id, scope="openid mcp profile")
    assert "asks for scopes it does not get: openid profile" in caplog.text
    first = _exchange(client, code, verifier).json()
    assert first["scope"] == "mcp offline_access"
    assert "id_token" not in first
    again = _token(
        client,
        client_id=DOC_URL,
        grant_type="refresh_token",
        refresh_token=first["refresh_token"],
    )
    assert again.json()["scope"] == "mcp offline_access"


def test_known_scopes_and_strange_ones_in_the_log(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert _authorize(client, scope="mcp offline_access").status_code == 303
    assert "asks for scopes" not in caplog.text
    assert _authorize(client, scope="a\x1b[31m openid").status_code == 303
    assert "\x1b" not in caplog.text
    assert "does not get: ? openid" in caplog.text


def test_registering_still_asks_for_a_client_without_a_secret(client: TestClient) -> None:
    body = {**MANY_WAYS, "client_name": "x", "redirect_uris": [CALLBACK]}
    assert client.post("/oauth/register", json=body).status_code == 400


def test_other_request_errors_go_back_to_the_client(client: TestClient) -> None:
    for extra, error in (
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"resource": "https://other.example.test/mcp"}, "invalid_target"),
    ):
        answer = _authorize(client, **extra)
        assert answer.status_code == 303, extra
        back = _query(answer.headers["location"])
        assert answer.headers["location"].startswith(CALLBACK)
        assert back["error"] == error
        assert back["state"] == "xyz"
        assert back["iss"] == MVD


def test_dynamic_registration_for_older_clients(core: Core, client: TestClient) -> None:
    made = client.post(
        "/oauth/register",
        json={"client_name": "Old Client", "redirect_uris": ["http://127.0.0.1:33418/cb"]},
    )
    assert made.status_code == 201, made.text
    client_id = made.json()["client_id"]
    _, challenge = _pkce()
    # A loopback redirect may use another port (RFC 8252).
    started = _authorize(
        client,
        client_id=client_id,
        redirect_uri="http://127.0.0.1:50001/cb",
        code_challenge=challenge,
    )
    assert started.status_code == 303, started.text
    bad: dict[str, Any]
    for bad in (
        {"redirect_uris": ["http://example.test/cb"]},
        {"redirect_uris": ["https://a.example.test/cb#x"]},
        {"redirect_uris": []},
        {
            "redirect_uris": ["https://a.example.test/cb"],
            "token_endpoint_auth_method": "client_secret_basic",
        },
    ):
        assert client.post("/oauth/register", json=bad).status_code == 400, bad


def test_unused_registrations_cannot_fill_the_store(core: Core) -> None:
    for _ in range(oauth.MAX_UNUSED_CLIENTS + 20):
        core.oauth.register({"redirect_uris": ["https://a.example.test/cb"]})
    with core.store.reading() as conn:
        count = conn.execute("SELECT COUNT(*) FROM oauth_client").fetchone()[0]
    assert count <= oauth.MAX_UNUSED_CLIENTS


# -- the rules ------------------------------------------------------------------------


def test_redirect_addresses() -> None:
    assert valid_redirect_uri("https://client.example.test/cb")
    assert valid_redirect_uri("http://127.0.0.1:8080/cb")
    assert valid_redirect_uri("http://localhost/cb")
    assert valid_redirect_uri("com.example.app:/cb")
    assert not valid_redirect_uri("http://client.example.test/cb")
    assert not valid_redirect_uri("javascript:alert(1)")
    assert not valid_redirect_uri("https://client.example.test/cb#frag")
    assert not valid_redirect_uri("https://user@client.example.test/cb")
    assert redirect_matches(["http://127.0.0.1/cb"], "http://127.0.0.1:9999/cb")
    assert not redirect_matches(["http://127.0.0.1/cb"], "http://127.0.0.1:9999/other")
    assert not redirect_matches(["https://a.example.test/cb"], "https://a.example.test/cb/x")


def test_a_backslash_loopback_redirect_is_refused(client: TestClient) -> None:
    DOCUMENTS[DOC_URL]["redirect_uris"] = ["http://127.0.0.1/cb"]
    for sneaky in (
        "http://evil.example.test\\@127.0.0.1/cb",
        "http://127.0.0.1:8080/cb ",
        "http://user@127.0.0.1:8080/cb",
    ):
        answer = _authorize(client, redirect_uri=sneaky)
        assert answer.status_code == 400, sneaky
        assert "location" not in answer.headers
    fine = _authorize(client, redirect_uri="http://127.0.0.1:8080/cb")
    assert fine.status_code == 303


def test_flooding_does_not_drop_a_request_waiting_for_consent(
    core: Core, client: TestClient
) -> None:
    started = _authorize(client)
    request_id = started.headers["location"].split("request=")[1]
    for _ in range(oauth.MAX_UNUSED_CLIENTS + 5):
        core.oauth.register({"redirect_uris": ["https://a.example.test/cb"]})
    assert core.oauth.pending(request_id) is not None
    # And one address cannot send endless requests.
    answers = [_authorize(client).status_code for _ in range(40)]
    assert 429 in answers


def test_revoking_ends_no_role(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    client.post("/oauth/revoke", data={"token": got["refresh_token"]}, headers=FORM)
    _signed_in(client, got["admin"])
    roles = client.get("/api/core/estate/roles").json()
    given = [a for r in roles for a in r["assignments"]]
    assert given
    assert not any(a["ended_at"] for a in given)


def test_a_failed_metadata_fetch_is_not_retried_at_once(core: Core) -> None:
    calls: list[str] = []

    def failing(url: str) -> bytes:
        calls.append(url)
        raise OSError("down")

    probe = oauth.OAuth(core.store, core.identities, failing)
    assert probe.client("https://down.example.test/c.json") is None
    assert probe.client("https://down.example.test/c.json") is None
    assert len(calls) == 1


def test_addresses_that_lead_inside_are_not_public() -> None:
    assert not oauth._public("10.0.0.5")
    assert not oauth._public("::ffff:127.0.0.1")
    assert not oauth._public("64:ff9b::a00:5")
    assert not oauth._public("2002:a00:5::1")
    assert oauth._public("2606:4700::1111")


def test_a_metadata_document_is_only_fetched_from_a_public_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def private(*_: object, **__: object) -> list[Any]:
        return [(None, None, None, "", ("10.0.0.5", 443))]

    monkeypatch.setattr("mvd.core.oauth.socket.getaddrinfo", private)
    with pytest.raises(OAuthError):
        oauth.fetch_metadata("https://client.example.test/c.json")
    with pytest.raises(OAuthError):
        oauth.fetch_metadata("https://client.example.test:8443/c.json")
    with pytest.raises(OAuthError):
        oauth.fetch_metadata("http://client.example.test/c.json")


def test_a_grant_is_bound_to_the_address_it_was_made_for(tmp_path: Path) -> None:
    other = "https://other.example.test"
    built = build_core(tmp_path / "multi", origins=[MVD, other], oauth_fetch=fake_fetch)

    def mcp_at(client: TestClient, host: str, token: str) -> int:
        return client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**MCP_HEADERS, "Authorization": f"Bearer {token}", "Host": host},
        ).status_code

    try:
        with TestClient(create_app(built), base_url=MVD, follow_redirects=False) as here:
            got = _connected(built, here)
            assert mcp_at(here, "other.example.test", got["access_token"]) == 401
            assert mcp_at(here, "unknown.example.test", got["access_token"]) == 401
            refused = here.post(
                "/oauth/token",
                data={
                    "client_id": DOC_URL,
                    "grant_type": "refresh_token",
                    "refresh_token": got["refresh_token"],
                },
                headers={**FORM, "Host": "other.example.test"},
            )
            assert refused.status_code == 400
            assert mcp_at(here, "mvd.example.test", got["access_token"]) == 200
    finally:
        built.store.close()


# -- separate rights and a consent address (plan step 1b) -------------------------------


def _pending(client: TestClient, admin_token: str) -> tuple[str, str]:
    verifier, challenge = _pkce()
    started = _authorize(client, code_challenge=challenge)
    assert started.status_code == 303, started.text
    _signed_in(client, admin_token)
    return started.headers["location"].split("request=")[1], verifier


def test_separate_rights_become_a_role_of_this_connection_alone(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    request_id, verifier = _pending(client, admin)
    decided = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={
            "approve": True,
            "name": "helper",
            "days": 30,
            "grants": [{"pattern": "monitoring.status.read"}],
        },
        headers=ORIGIN,
    )
    assert decided.status_code == 200, decided.text
    code = _query(decided.json()["redirect"])["code"]
    client.cookies.clear()
    got = _exchange(client, code, verifier).json()
    names = {t["name"] for t in _tools(client, got["access_token"]).json()["result"]["tools"]}
    assert "monitoring_status" in names
    assert "core_audit_read" not in names
    # No role is made for it: the agent has the right itself, and acts as itself.
    assert core.roles.role_by_name("helper-rights") is None
    entity = core.identities.by_name("helper")
    assert entity is not None
    [grant] = core.permissions.grants(entity)
    assert (grant.pattern, grant.mode) == ("monitoring.status.read", Mode.FREE)
    [connection] = core.oauth.connections(entity.id)
    assert connection.live
    [(_, who)] = core.oauth.working_grants()
    assert (who.id, who.assignment, who.role) == (entity.id, None, None)
    # Taking the right back leaves the sign-in, with nothing.
    core.permissions.revoke(grant.id)
    names = {t["name"] for t in _tools(client, got["access_token"]).json()["result"]["tools"]}
    assert "monitoring_status" not in names
    entry = [e for e in core.audit.entries() if e.action == "core.role.manage"][-1]
    assert "rights=1: monitoring.status.read@*:free" in entry.target


def test_separate_rights_are_only_what_the_person_may_give(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    request_id, _ = _pending(client, admin)
    refused = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={
            "approve": True,
            "name": "greedy",
            "grants": [
                {"pattern": "monitoring.status.read"},
                {"pattern": "security.secret.read"},  # risky, not held by name
            ],
        },
        headers=ORIGIN,
    )
    assert refused.status_code == 400, refused.text
    # One transaction: no half-made role and no connection are left behind.
    assert core.roles.role_by_name("greedy") is None
    assert core.identities.by_name("greedy") is None


def test_roles_and_single_rights_together_or_one_of_them(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    role_id = _role(client)
    request_id, verifier = _pending(client, admin)
    url = f"/api/core/oauth/requests/{request_id}/decision"
    nothing = client.post(url, json={"approve": True, "name": "x"}, headers=ORIGIN)
    assert nothing.status_code == 400, nothing.text
    both = {"role": role_id, "grants": [{"pattern": "core.audit.read"}]}
    made = client.post(url, json={"approve": True, "name": "x", **both}, headers=ORIGIN)
    assert made.status_code == 200, made.text
    code = _query(made.json()["redirect"])["code"]
    client.cookies.clear()
    got = _exchange(client, code, verifier).json()
    names = {t["name"] for t in _tools(client, got["access_token"]).json()["result"]["tools"]}
    assert "monitoring_status" in names
    [(_, who)] = core.oauth.working_grants()
    assert who.role == "watcher"
    assert core.permissions.allowed(who, "core.audit.read")


def test_separate_rights_need_the_right_to_give_rights(core: Core, client: TestClient) -> None:
    who = core.identities.add("keeper", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.role.manage")
    token = core.identities.issue_token(who.id, "test")[1]
    request_id, _ = _pending(client, token)
    refused = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "name": "x", "grants": [{"pattern": "monitoring.status.read"}]},
        headers=ORIGIN,
    )
    assert refused.status_code == 403
    assert core.roles.role_by_name("x") is None


def test_separate_rights_are_refused_where_giving_rights_needs_an_approval(
    core: Core, client: TestClient
) -> None:
    who = core.identities.add("careful", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.role.manage")
    core.permissions.grant(
        who, by=who, bootstrap=True, pattern="core.grant.manage", mode=Mode.APPROVE
    )
    token = core.identities.issue_token(who.id, "test")[1]
    request_id, _ = _pending(client, token)
    refused = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "name": "y", "grants": [{"pattern": "monitoring.status.read"}]},
        headers=ORIGIN,
    )
    assert refused.status_code == 403, refused.text
    # A policy refusal, told apart from an expired sign-in by its code.
    assert refused.json()["detail"]["code"] == "rights_need_approval"
    assert core.roles.role_by_name("y") is None


def test_the_action_list_offers_only_what_the_caller_may_hand_on(
    core: Core, client: TestClient
) -> None:
    admin_id = core.identities.add("giver", Kind.PERSON)
    core.permissions.grant(admin_id, by=admin_id, bootstrap=True, role="admin")
    for action in ("core.grant.manage", "core.role.manage", "monitoring.status.read"):
        core.permissions.grant(admin_id, by=admin_id, bootstrap=True, pattern=action)
    role = core.roles.create_role("watchers", by=admin_id)
    core.permissions.grant_holder(role.holder, by=admin_id, pattern="monitoring.status.read")
    who = core.identities.add("member", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.role.read")
    core.roles.assign(role.id, by=admin_id, principal=who)
    token = core.identities.issue_token(who.id, "test")[1]
    _signed_in(client, token)
    by_name = {a["name"]: a for a in client.get("/api/core/actions").json()}
    # Used through the role, never handed on by who fills it.
    assert by_name["monitoring.status.read"]["held"] is False
    assert by_name["core.role.read"]["held"] is True


def test_the_action_list_says_what_the_caller_holds(core: Core, client: TestClient) -> None:
    _signed_in(client, _admin(core))
    listed = client.get("/api/core/actions")
    assert listed.status_code == 200
    by_name = {a["name"]: a for a in listed.json()}
    assert by_name["security.secret.read"]["risk"] == "risky"
    assert by_name["security.secret.read"]["held"] is False
    assert by_name["monitoring.status.read"]["held"] is True


def test_a_public_entrance_sends_the_person_to_the_consent_address(tmp_path: Path) -> None:
    public = "https://agents.example.test"
    built = build_core(
        tmp_path / "two",
        origins=[MVD, public],
        consent_origin=MVD,
        oauth_fetch=fake_fetch,
    )
    DOCUMENTS[DOC_URL] = {
        "client_id": DOC_URL,
        "client_name": "Example Client",
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
    }
    # The pages show an AI service the address it can reach, not the one the person is on.
    assert built.origins.agents == public
    # Only when one address is plainly meant for it: a public entrance wins, and with several
    # candidates the pages keep the address the person is on.
    third = "https://other.example.test"
    assert Origins([MVD, public, third], MVD).agents is None
    assert Origins([MVD, public], public, [public]).agents == public
    assert Origins([MVD, public, third], MVD, [third]).agents == third
    assert Origins([MVD]).agents is None
    try:
        with TestClient(create_app(built), base_url=public, follow_redirects=False) as outside:
            verifier, challenge = _pkce()
            started = outside.get(
                "/oauth/authorize",
                params={
                    "response_type": "code",
                    "client_id": DOC_URL,
                    "redirect_uri": CALLBACK,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": "xyz",
                    "resource": f"{public}/mcp",
                },
            )
            assert started.status_code == 303, started.text
            location = started.headers["location"]
            assert location.startswith(f"{MVD}/#/oauth?request=")
            request_id = location.split("request=")[1]
        with TestClient(create_app(built), base_url=MVD, follow_redirects=False) as inside:
            _signed_in(inside, _admin(built))
            decided = inside.post(
                f"/api/core/oauth/requests/{request_id}/decision",
                json={"approve": True, "name": "agent", "grants": [{"pattern": "monitoring.*"}]},
                headers=ORIGIN,
            )
            assert decided.status_code == 200, decided.text
            back = _query(decided.json()["redirect"])
            assert back["iss"] == public  # the client's own issuer, not the consent address
        with TestClient(create_app(built), base_url=public, follow_redirects=False) as outside:
            answer = outside.post(
                "/oauth/token",
                data={
                    "client_id": DOC_URL,
                    "grant_type": "authorization_code",
                    "code": back["code"],
                    "code_verifier": verifier,
                    "redirect_uri": CALLBACK,
                    "resource": f"{public}/mcp",
                },
                headers=FORM,
            )
            assert answer.status_code == 200, answer.text
            # Nobody signs in there, so it does not offer the scopes of signing in: an AI service
            # would ask for them and wait for an ID token that never comes.
            for path in ("openid-configuration", "oauth-authorization-server"):
                offered = outside.get(f"/.well-known/{path}").json().get("scopes_supported", [])
                assert "openid" not in offered
        with TestClient(create_app(built), base_url=MVD) as inside:
            offered = inside.get("/.well-known/openid-configuration").json()["scopes_supported"]
            assert "openid" in offered
    finally:
        built.store.close()


def test_the_consent_address_must_be_one_of_the_origins(tmp_path: Path) -> None:
    from mvd.core.passkeys import OriginError

    with pytest.raises(OriginError):
        build_core(tmp_path / "bad", origins=[MVD], consent_origin="https://elsewhere.example.test")


def test_one_connection_can_get_several_roles(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    watcher = _role(client)
    who = core.identities.by_name("admin")
    assert who is not None
    reader = core.roles.create_role("reader", by=who)
    granted = client.post(
        f"/api/core/estate/roles/{reader.id}/grants",
        json={"pattern": "core.role.read"},
        headers=ORIGIN,
    )
    assert granted.status_code == 201, granted.text
    client.cookies.clear()
    request_id, verifier = _pending(client, admin)
    decided = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "role": watcher, "also": [reader.id], "name": "both", "days": 30},
        headers=ORIGIN,
    )
    assert decided.status_code == 200, decided.text
    client.cookies.clear()
    code = _query(decided.json()["redirect"])["code"]
    got = _exchange(client, code, verifier).json()
    acting = core.oauth.authenticate(got["access_token"], issuer=MVD)
    assert acting is not None
    assert acting.roles == ("watcher", "reader")


def test_more_roles_are_refused_where_one_of_them_needs_an_approval(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    watcher = _role(client)
    who = core.identities.by_name("admin")
    assert who is not None
    other = core.roles.create_role("guarded", by=who)
    core.permissions.grant(
        who,
        by=who,
        bootstrap=True,
        pattern="core.role.manage",
        scope=f"role:{other.id}",
        mode=Mode.APPROVE,
    )
    client.cookies.clear()
    request_id, _ = _pending(client, admin)
    for first, second in ((watcher, other.id), (other.id, watcher)):
        refused = client.post(
            f"/api/core/oauth/requests/{request_id}/decision",
            json={"approve": True, "role": first, "also": [second], "name": "z", "days": 30},
            headers=ORIGIN,
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "roles_need_approval"
    assert core.identities.by_name("z") is None


def test_more_roles_must_be_known_active_role_ids(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    watcher = _role(client)
    who = core.identities.by_name("admin")
    assert who is not None
    off = core.roles.create_role("off", by=who)
    core.roles.set_role_active(off.id, False, by=who)
    client.cookies.clear()
    request_id, _ = _pending(client, admin)
    path = f"/api/core/oauth/requests/{request_id}/decision"
    base = {"approve": True, "role": watcher, "name": "z", "days": 30}
    for also, code in (
        (["role\nforged"], 422),
        (["x" * 3000], 422),
        (["r_0000000000000000"], 404),
        ([off.id], 404),
    ):
        refused = client.post(path, json={**base, "also": also}, headers=ORIGIN)
        assert refused.status_code == code, refused.text
    assert core.identities.by_name("z") is None
    assert all("\n" not in e.target for e in core.audit.entries())


def test_revoking_ends_none_of_the_roles_of_a_connection(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _signed_in(client, admin)
    watcher = _role(client)
    who = core.identities.by_name("admin")
    assert who is not None
    reader = core.roles.create_role("reader", by=who)
    client.cookies.clear()
    request_id, verifier = _pending(client, admin)
    decided = client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "role": watcher, "also": [reader.id], "name": "both", "days": 30},
        headers=ORIGIN,
    )
    assert decided.status_code == 200, decided.text
    client.cookies.clear()
    got = _exchange(client, _query(decided.json()["redirect"])["code"], verifier).json()
    entity = core.identities.by_name("both")
    assert entity is not None
    assert len(core.roles.live_roles_direct(entity)) == 2
    client.post("/oauth/revoke", data={"token": got["refresh_token"]}, headers=FORM)
    assert len(core.roles.live_roles_direct(entity)) == 2


@pytest.mark.parametrize(
    ("resource", "same"),
    [
        (f"{MVD}/mcp", True),
        (f"{MVD}:443/mcp", True),
        (f"{MVD}:8443/mcp", False),
        (f"{MVD}:443:443/mcp", False),
        (f"{MVD}/other", False),
    ],
)
def test_the_resource_may_name_the_default_port(resource: str, same: bool) -> None:
    assert resource_matches(MVD, resource) is same


def test_a_connected_app_is_in_the_list_of_rights(core: Core, client: TestClient) -> None:
    _connected(core, client)
    ways = rights_list(core.store.path.parent)["ways"].values()
    [app] = [w for w in ways if w["way"] == "app"]
    who = {p.name: p for p in core.identities.all()}[app["name"]]
    assert who.kind.value == "agent"
    assert "monitoring.status.read" in app["rights"]
    assert "core.audit.read" not in app["rights"]


def _reconnect(client: TestClient, request_id: str, agent: str, **more: Any) -> Any:
    return client.post(
        f"/api/core/oauth/requests/{request_id}/decision",
        json={"approve": True, "replaces": agent, "days": 30, **more},
        headers=ORIGIN,
    )


def test_an_app_does_not_connect_again_while_the_only_role_is_paused(
    core: Core, client: TestClient
) -> None:
    got = _connected(core, client)
    [connection] = core.oauth.connections()
    agent = core.identities.get(connection.principal)
    assert agent is not None
    [(_, role, _)] = core.roles.live_roles_direct(agent)
    admin = core.identities.by_name("admin")
    assert admin is not None
    core.roles.set_role_active(role, False, by=admin)
    client.cookies.clear()
    request_id, _ = _pending(client, got["admin"])
    refused = _reconnect(client, request_id, agent.id)
    assert (refused.status_code, "disabled" in refused.text) == (400, True)
    core.roles.set_role_active(role, True, by=admin)
    assert _reconnect(client, request_id, agent.id).status_code == 200


def test_an_app_that_connects_again_goes_on_as_the_agent_it_was(
    core: Core, client: TestClient
) -> None:
    """ADR 0028 decision 8: the who stays, the old sign-in stops."""
    got = _connected(core, client)
    [connection] = core.oauth.connections()
    agent = core.identities.get(connection.principal)
    assert agent is not None
    before = core.roles.live_roles_direct(agent)
    came_in = core.oauth.authenticate(got["access_token"], issuer=MVD)
    assert came_in is not None
    assert came_in.token == connection.id
    assert not core.way_in_revoked(connection.id)
    core.identities.issue_token(agent.id, "key")
    client.cookies.clear()
    request_id, verifier = _pending(client, got["admin"])
    shown = client.get(f"/api/core/oauth/requests/{request_id}").json()["existing"]
    assert [(e["id"], e["roles"], e["same_app"]) for e in shown] == [(agent.id, ["watcher"], True)]
    # Nothing beside it: what the agent is and may do does not change here.
    assert _reconnect(client, request_id, agent.id, name="other").status_code == 400
    decided = _reconnect(client, request_id, agent.id)
    assert decided.status_code == 200, decided.text
    client.cookies.clear()
    assert _tools(client, got["access_token"]).status_code == 401
    new = _exchange(client, _query(decided.json()["redirect"])["code"], verifier).json()
    assert _tools(client, new["access_token"]).status_code == 200
    assert core.roles.live_roles_direct(agent) == before
    [now] = core.oauth.connections()
    assert now.principal == agent.id
    assert core.way_in_revoked(connection.id)
    # The page said that its key goes on; the log says which sign-in took the place of which.
    assert [e["keys"] for e in shown] == [True]
    assert agent.id in {p.id for *_, p in core.identities.working_tokens()}
    said = [e.target for e in core.audit.entries() if "reconnect" in e.target]
    assert f"connection={now.id} ended={connection.id}" in said[-1]


def test_an_agent_without_a_sign_in_is_connected_again_with_its_role(
    core: Core, client: TestClient
) -> None:
    got = _connected(core, client)
    [connection] = core.oauth.connections()
    assert core.oauth.end_connection(connection.id)
    client.cookies.clear()
    request_id, verifier = _pending(client, got["admin"])
    decided = _reconnect(client, request_id, connection.principal)
    assert decided.status_code == 200, decided.text
    client.cookies.clear()
    new = _exchange(client, _query(decided.json()["redirect"])["code"], verifier).json()
    assert _tools(client, new["access_token"]).status_code == 200


def test_an_app_never_takes_the_place_of_who_it_may_not_be(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    admin = core.identities.by_name("admin")
    role = core.roles.role(got["role"])
    assert admin is not None
    assert role is not None
    other = core.identities.add("person-b", Kind.PERSON)
    # MVD's own (never had a key), somebody else's, a paused one, a person and nobody at all.
    own = core.identities.add("mvds-own", Kind.AGENT)
    core.roles.assign(role.id, by=admin, principal=own)
    theirs = core.identities.add("theirs", Kind.AGENT, created_by=other.id)
    core.roles.assign(role.id, by=admin, principal=theirs)
    core.identities.issue_token(theirs.id, "key")
    paused = core.identities.add("paused", Kind.AGENT)
    core.roles.assign(role.id, by=admin, principal=paused)
    core.identities.issue_token(paused.id, "key")
    core.identities.set_active(paused.id, False)
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    core.roles.assign(role.id, by=admin, principal=machine)
    core.identities.issue_token(machine.id, "key")
    client.cookies.clear()
    request_id, _ = _pending(client, got["admin"])
    shown = client.get(f"/api/core/oauth/requests/{request_id}").json()["existing"]
    [connection] = core.oauth.connections()
    assert [e["id"] for e in shown] == [connection.principal]
    for who, code in (
        (own.id, 404),
        (theirs.id, 400),
        (paused.id, 404),
        (machine.id, 404),
        (other.id, 404),
        ("p_0000000000000000", 404),
    ):
        assert _reconnect(client, request_id, who).status_code == code, who
    # A right that this person does not hold comes with the agent: refused as well.
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.audit.read")
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM grant_entry WHERE principal = ?", (admin.id,))
    refused = _reconnect(client, request_id, connection.principal)
    assert refused.status_code == 403
    assert [c.id for c in core.oauth.connections()] == [connection.id]


def test_an_app_sees_what_was_chosen_when_it_connected(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    request_id, verifier = _pending(client, admin)
    body = {
        "approve": True,
        "name": "helper",
        "days": 30,
        "grants": [{"pattern": "tasks.*"}, {"pattern": "monitoring.*"}],
        "places": ["part:tasks"],
    }
    url = f"/api/core/oauth/requests/{request_id}/decision"
    wrong = client.post(url, json={**body, "places": ["part:nothing"]}, headers=ORIGIN)
    assert wrong.status_code == 404
    code = _query(client.post(url, json=body, headers=ORIGIN).json()["redirect"])["code"]
    tokens = _exchange(client, code, verifier).json()

    def names(token: str) -> set[str]:
        return {t["name"] for t in _tools(client, token).json()["result"]["tools"]}

    first = names(tokens["access_token"])
    assert "task_list" in first
    assert "monitoring_status" not in first
    # A new token of the same connection sees the same.
    again = _token(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert names(again.json()["access_token"]) == first
    [connection] = core.oauth.connections()

    # The sign-in that takes its place as well, unless the person says something else.
    def reconnected(**more: Any) -> set[str]:
        client.cookies.clear()
        request_id, verifier = _pending(client, admin)
        done = _reconnect(client, request_id, connection.principal, **more)
        assert done.status_code == 200, done.text
        code = _query(done.json()["redirect"])["code"]
        return names(_exchange(client, code, verifier).json()["access_token"])

    assert reconnected() == first
    # Also when the last one had ended before.
    [last] = core.oauth.connections()
    core.oauth.end_connection(last.id)
    assert reconnected() == first
    assert "task_list" not in reconnected(places=["part:monitoring"])
    assert {"task_list", "monitoring_status"} <= reconnected(places=None)
    # And it is changed on the page of the agent.
    [now] = core.oauth.connections()
    changed = client.put(
        f"/api/core/oauth/connections/{now.id}/choice",
        json={"places": ["part:monitoring/monitoring_status"]},
        headers=ORIGIN,
    )
    assert changed.status_code == 200, changed.text
