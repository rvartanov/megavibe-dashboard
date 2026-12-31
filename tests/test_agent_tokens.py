"""Agents prove who they are to estate services (ADR 0007 step 1): token exchange at the
OpenID Connect token endpoint gives a short, signed access token for one audience that names
the role and the entity. Synthetic data only."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.agent_tokens import ACCESS_TOKEN_TYPE, GRANT, TOKEN_SECONDS
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.web import RISKY_ACTIONS

MVD = "https://mvd.example.test"
CALLBACK = "https://svc.example.test/callback"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        yield c


def _admin(core: Core) -> Principal:
    found = core.identities.by_name("admin")
    if found is not None:
        return found
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for name in RISKY_ACTIONS:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=name)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.service.manage")
    return who


def _service(core: Core, client: TestClient, name: str = "svc") -> dict[str, Any]:
    admin = _admin(core)
    token = core.identities.issue_token(admin.id, "t")[1]
    made = client.post(
        "/api/core/services",
        json={"name": name, "redirect_uris": [CALLBACK]},
        headers=strong_headers(core, token),
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


def _role_token(core: Core, role_name: str = "director", agent_name: str = "agent-a") -> str:
    admin = _admin(core)
    role = core.roles.role_by_name(role_name) or core.roles.create_role(role_name, by=admin)
    agent = core.identities.by_name(agent_name) or core.identities.add(agent_name, Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    return core.identities.issue_token(agent.id, "role", assignment=assignment.id)[1]


def _allow(core: Core, role_name: str, scope: str) -> None:
    role = core.roles.role_by_name(role_name)
    assert role is not None
    core.permissions.grant_holder(
        role.holder, by=_admin(core), pattern="core.service.use", scope=scope
    )


def _ask(client: TestClient, token: str, audience: str, **extra: str) -> Any:
    body = {
        "grant_type": GRANT,
        "subject_token": token,
        "subject_token_type": ACCESS_TOKEN_TYPE,
        "audience": audience,
        **extra,
    }
    return client.post("/oidc/token", data=body)


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _verified(client: TestClient, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    header_b64, payload_b64, signature_b64 = token.split(".")
    header = json.loads(_b64d(header_b64))
    keys = {k["kid"]: k for k in client.get("/oidc/jwks").json()["keys"]}
    public = Ed25519PublicKey.from_public_bytes(_b64d(keys[header["kid"]]["x"]))
    public.verify(_b64d(signature_b64), f"{header_b64}.{payload_b64}".encode())
    return header, json.loads(_b64d(payload_b64))


def test_discovery_offers_token_exchange(client: TestClient) -> None:
    found = client.get("/.well-known/openid-configuration").json()
    assert GRANT in found["grant_types_supported"]


def test_a_role_gets_a_signed_token_for_a_service_it_may_use(
    core: Core, client: TestClient
) -> None:
    _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    answer = _ask(client, token, "service:svc")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["token_type"] == "Bearer"
    assert body["expires_in"] == TOKEN_SECONDS
    assert body["issued_token_type"] == ACCESS_TOKEN_TYPE
    assert answer.headers["cache-control"] == "no-store"
    header, claims = _verified(client, body["access_token"])
    assert header["typ"] == "at+jwt"
    assert header["alg"] == "EdDSA"
    assert claims["iss"] == MVD
    assert claims["aud"] == "service:svc"
    assert claims["exp"] - claims["iat"] == TOKEN_SECONDS
    assert claims["mvd_role"] == "director"
    assert claims["act"]["name"] == "agent-a"
    assert claims["client_id"] == claims["act"]["sub"]
    assert claims["sub"] != claims["act"]["sub"]
    assert claims["name"] == "director (agent-a)"
    assert claims["jti"]
    # No internal ids leave MVD.
    agent = core.identities.by_name("agent-a")
    assert agent is not None
    assert agent.id not in json.dumps(claims)


def test_the_role_id_is_stable_and_pairwise_per_audience(core: Core, client: TestClient) -> None:
    _service(core, client, "svc")
    _service(core, client, "other")
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    _allow(core, "director", "service:other")
    first = _verified(client, _ask(client, token, "service:svc").json()["access_token"])[1]
    again = _verified(client, _ask(client, token, "service:svc").json()["access_token"])[1]
    other = _verified(client, _ask(client, token, "service:other").json()["access_token"])[1]
    assert first["sub"] == again["sub"]
    assert first["jti"] != again["jti"]
    assert first["sub"] != other["sub"]
    assert first["act"]["sub"] != other["act"]["sub"]
    # Another entity filling the same role is the same subject with another actor.
    second = _role_token(core, agent_name="agent-b")
    by_b = _verified(client, _ask(client, second, "service:svc").json()["access_token"])[1]
    assert by_b["sub"] == first["sub"]
    assert by_b["act"]["sub"] != first["act"]["sub"]


def test_another_role_can_be_the_audience(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    core.roles.create_role("finance", by=admin)
    token = _role_token(core)
    assert _ask(client, token, "role:finance").json()["error"] == "invalid_target"
    _allow(core, "director", "role:finance")
    answer = _ask(client, token, "role:finance")
    assert answer.status_code == 200, answer.text
    claims = _verified(client, answer.json()["access_token"])[1]
    assert claims["aud"] == "role:finance"
    assert claims["mvd_role"] == "director"


def test_without_the_grant_or_for_an_unknown_audience_it_is_refused(
    core: Core, client: TestClient
) -> None:
    _service(core, client)
    token = _role_token(core)
    for audience in ("service:svc", "service:nope", "role:nope", "svc", "machine:x", ""):
        answer = _ask(client, token, audience)
        assert answer.status_code == 400, audience
        assert answer.json()["error"] in ("invalid_target", "invalid_request"), audience
    refused = [e for e in core.audit.entries() if e.action == "core.service.use"]
    assert refused
    assert all(e.outcome != "ok" for e in refused)


def test_a_disabled_service_or_role_gets_no_token(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    assert _ask(client, token, "service:svc").status_code == 200
    core.oidc.disable("svc")
    assert _ask(client, token, "service:svc").json()["error"] == "invalid_target"
    finance = core.roles.create_role("finance", by=admin)
    _allow(core, "director", "role:finance")
    assert _ask(client, token, "role:finance").status_code == 200
    core.roles.set_role_active(finance.id, False, by=admin)
    assert _ask(client, token, "role:finance").json()["error"] == "invalid_target"


def test_ending_the_assignment_stops_new_tokens(core: Core, client: TestClient) -> None:
    _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    assert _ask(client, token, "service:svc").status_code == 200
    agent = core.identities.by_name("agent-a")
    assert agent is not None
    role = core.roles.role_by_name("director")
    assert role is not None
    for assignment in core.roles.assignments(role.id):
        core.roles.end_assignment(assignment.id, by=_admin(core))
    assert _ask(client, token, "service:svc").json()["error"] == "invalid_grant"


def test_people_bad_tokens_and_narrowed_tokens(core: Core, client: TestClient) -> None:
    _service(core, client)
    admin = _admin(core)
    person_token = core.identities.issue_token(admin.id, "p")[1]
    assert _ask(client, person_token, "service:svc").json()["error"] == "invalid_grant"
    assert _ask(client, "mvd_wrong", "service:svc").json()["error"] == "invalid_grant"
    assert _ask(client, "", "service:svc").json()["error"] == "invalid_grant"
    # An agent acting as itself with its own grant gets a token without an actor.
    agent = core.identities.add("agent-own", Kind.AGENT)
    core.permissions.grant(
        agent, by=admin, bootstrap=True, pattern="core.service.use", scope="service:svc"
    )
    own = core.identities.issue_token(agent.id, "own")[1]
    claims = _verified(client, _ask(client, own, "service:svc").json()["access_token"])[1]
    assert "act" not in claims
    assert "mvd_role" not in claims
    assert claims["name"] == "agent-own"
    # A token narrowed to other actions stays narrowed.
    narrow = core.identities.issue_token(
        agent.id, "narrow", restriction=Restriction(("core.me.read",))
    )[1]
    assert _ask(client, narrow, "service:svc").json()["error"] == "invalid_target"


def test_the_request_must_be_well_formed(core: Core, client: TestClient) -> None:
    _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    wrong_type = _ask(client, token, "service:svc", subject_token_type="urn:x")
    assert wrong_type.json()["error"] == "invalid_request"
    wrong_out = _ask(client, token, "service:svc", requested_token_type="urn:x")
    assert wrong_out.json()["error"] == "invalid_request"
    with_client = _ask(client, token, "service:svc", client_id="mvdsvc_x")
    assert with_client.json()["error"] == "invalid_request"


# -- introspection (ADR 0007 step 2) --------------------------------------------------


def _introspect(client: TestClient, service: dict[str, Any], token: str) -> Any:
    auth = base64.b64encode(f"{service['client_id']}:{service['client_secret']}".encode())
    return client.post(
        "/oidc/introspect",
        data={"token": token},
        headers={"Authorization": f"Basic {auth.decode()}"},
    )


def test_discovery_names_the_introspection_endpoint(client: TestClient) -> None:
    found = client.get("/.well-known/openid-configuration").json()
    assert found["introspection_endpoint"] == MVD + "/oidc/introspect"


def test_introspection_says_active_while_everything_still_stands(
    core: Core, client: TestClient
) -> None:
    service = _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    access = _ask(client, token, "service:svc").json()["access_token"]
    answer = _introspect(client, service, access)
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["active"] is True
    assert body["aud"] == "service:svc"
    assert body["mvd_role"] == "director"
    assert body["act"]["name"] == "agent-a"
    # Ending the assignment makes the same token inactive at once.
    role = core.roles.role_by_name("director")
    assert role is not None
    for assignment in core.roles.assignments(role.id):
        core.roles.end_assignment(assignment.id, by=_admin(core))
    assert _introspect(client, service, access).json() == {"active": False}


def test_removing_the_grant_makes_it_inactive(core: Core, client: TestClient) -> None:
    service = _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    access = _ask(client, token, "service:svc").json()["access_token"]
    role = core.roles.role_by_name("director")
    assert role is not None
    for grant in core.permissions.holder_grants(role.holder):
        core.permissions.revoke(grant.id, by=_admin(core))
    assert _introspect(client, service, access).json() == {"active": False}


def test_a_service_only_learns_about_its_own_tokens(core: Core, client: TestClient) -> None:
    svc = _service(core, client, "svc")
    other = _service(core, client, "other")
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    access = _ask(client, token, "service:svc").json()["access_token"]
    assert _introspect(client, other, access).json() == {"active": False}
    assert _introspect(client, svc, access).json()["active"] is True
    # A tampered or foreign token is inactive.
    head, payload, sig = access.split(".")
    # Change a character in the middle: the last ones carry padding bits and may decode the same.
    flipped = sig[:10] + ("B" if sig[10] == "A" else "A") + sig[11:]
    assert _introspect(client, svc, f"{head}.{payload}.{flipped}").json() == {"active": False}
    assert _introspect(client, svc, "not-a-token").json() == {"active": False}


def test_introspection_needs_a_confidential_service(core: Core, client: TestClient) -> None:
    service = _service(core, client)
    wrong = dict(service, client_secret="mvdss_wrong")
    assert _introspect(client, wrong, "x").status_code == 401
    public = client.post("/oidc/introspect", data={"token": "x", "client_id": service["client_id"]})
    assert public.status_code == 401


def test_introspection_counts_only_the_token_s_own_role(core: Core, client: TestClient) -> None:
    """A signed token speaks for its own role: another role of the same entity that still
    holds the right does not keep it active (plan step 0c review)."""
    service = _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    _role_token(core, "helper")  # the same agent also fills helper
    _allow(core, "helper", "service:svc")
    access = _ask(client, token, "service:svc").json()["access_token"]
    assert _introspect(client, service, access).json()["active"] is True
    role = core.roles.role_by_name("director")
    assert role is not None
    for grant in core.permissions.holder_grants(role.holder):
        core.permissions.revoke(grant.id, by=_admin(core))
    assert _introspect(client, service, access).json() == {"active": False}


def test_a_token_never_leans_on_a_role_it_does_not_name(core: Core, client: TestClient) -> None:
    service = _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    agent = core.identities.by_name("agent-a")
    assert agent is not None
    plain = core.identities.issue_token(agent.id, "plain")[1]
    assert core.permissions.allowed(agent, "core.service.use", "service:svc")
    assert _ask(client, plain, "service:svc").json()["error"] == "invalid_target"
    # With a right of its own it does, for as long as it has that.
    own = core.permissions.grant(
        agent, by=_admin(core), bootstrap=True, pattern="core.service.use", scope="service:svc"
    )
    access = _ask(client, plain, "service:svc").json()["access_token"]
    assert _introspect(client, service, access).json()["active"] is True
    core.permissions.revoke(own.id)
    assert _introspect(client, service, access).json() == {"active": False}
    # And a stricter single right counts for the key with the role.
    stricter = core.permissions.grant(
        agent,
        by=_admin(core),
        bootstrap=True,
        pattern="core.service.use",
        scope="service:svc",
        mode="report",
    )
    told = len(core.approvals.reports())
    assert "access_token" in _ask(client, token, "service:svc").json()
    assert len(core.approvals.reports()) == told + 1
    core.permissions.set_mode(stricter.id, "approve", by=_admin(core))
    assert _ask(client, token, "service:svc").json()["error"] == "invalid_target"


def test_a_role_that_asks_first_also_stops_an_earlier_token(core: Core, client: TestClient) -> None:
    """Of an agent that came in without a role, with a free right of its own."""
    svc = _service(core, client)
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    scope = "service:svc"
    core.permissions.grant(agent, by=admin, bootstrap=True, pattern="core.service.use", scope=scope)
    _, key = core.identities.issue_token(agent.id, "plain", 1)
    token = _ask(client, key, scope).json()["access_token"]
    assert _introspect(client, svc, token).json()["active"] is True
    role = core.roles.create_role("strict", by=admin)
    core.permissions.grant_holder(
        role.holder, by=admin, pattern="core.service.use", scope=scope, mode="approve"
    )
    given = core.roles.assign(role.id, by=admin, principal=agent)
    assert _ask(client, key, scope).status_code == 400
    assert _introspect(client, svc, token).json() == {"active": False}
    assert core.roles.end_assignment(given.id, by=admin)
    assert _introspect(client, svc, token).json()["active"] is True
