"""The verify library against a real MVD (ADR 0007 step 3): a token from the token exchange
verifies offline at its own service only, and introspection follows the assignment live.
Synthetic data only."""

from __future__ import annotations

import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvd_verify import Introspector, InvalidToken, KeySet, Verifier
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.agent_tokens import ACCESS_TOKEN_TYPE, GRANT
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

MVD = "https://mvd.example.test"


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
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.service.manage")
    return who


def _service(core: Core, client: TestClient, name: str = "svc") -> dict[str, Any]:
    token = core.identities.issue_token(_admin(core).id, "t")[1]
    made = client.post(
        "/api/core/services",
        json={"name": name, "redirect_uris": [f"https://{name}.example.test/callback"]},
        headers=strong_headers(core, token),
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


def _token(core: Core, client: TestClient, audience: str = "service:svc") -> str:
    admin = _admin(core)
    role = core.roles.role_by_name("director") or core.roles.create_role("director", by=admin)
    agent = core.identities.by_name("agent-a") or core.identities.add("agent-a", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    credential = core.identities.issue_token(agent.id, "role", assignment=assignment.id)[1]
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.service.use", scope=audience)
    answer = client.post(
        "/oidc/token",
        data={
            "grant_type": GRANT,
            "subject_token": credential,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "audience": audience,
        },
    )
    assert answer.status_code == 200, answer.text
    return str(answer.json()["access_token"])


def _through(client: TestClient) -> Callable[[urllib.request.Request], bytes]:
    """A fetch for mvd_verify that sends the request to the test app."""

    def fetch(request: urllib.request.Request) -> bytes:
        path = urllib.parse.urlsplit(request.full_url).path
        headers = dict(request.header_items())
        if request.get_method() == "POST":
            data = request.data
            assert isinstance(data, bytes)
            answer = client.post(path, content=data, headers=headers)
        else:
            answer = client.get(path, headers=headers)
        assert answer.status_code == 200, answer.text
        return answer.content

    return fetch


def _verifier(client: TestClient, audience: str = "service:svc") -> Verifier:
    keys = KeySet(MVD + "/oidc/jwks", fetch=_through(client))
    return Verifier(MVD, audience, keys)


def test_an_exchanged_token_verifies_at_its_service(core: Core, client: TestClient) -> None:
    _service(core, client)
    agent = _verifier(client).verify(_token(core, client))
    assert agent.role == "director"
    assert agent.actor_name == "agent-a"
    assert agent.name == "director (agent-a)"
    assert agent.actor is not None
    assert agent.assignment is not None


def test_the_token_is_useless_at_another_service(core: Core, client: TestClient) -> None:
    _service(core, client)
    _service(core, client, "other")
    token = _token(core, client)
    with pytest.raises(InvalidToken, match="wrong audience"):
        _verifier(client, "service:other").verify(token)


def test_introspection_follows_the_assignment(core: Core, client: TestClient) -> None:
    service = _service(core, client)
    token = _token(core, client)
    live = Introspector(
        MVD + "/oidc/introspect",
        service["client_id"],
        service["client_secret"],
        issuer=MVD,
        audience="service:svc",
        fetch=_through(client),
    )
    assert live.check(token).role == "director"
    role = core.roles.role_by_name("director")
    admin = core.identities.by_name("admin")
    assert role is not None
    assert admin is not None
    for assignment in core.roles.assignments(role.id):
        core.roles.end_assignment(assignment.id, by=admin)
    with pytest.raises(InvalidToken, match="not active"):
        live.check(token)
    # Offline it still verifies until it expires: that is why risky steps ask MVD.
    assert _verifier(client).verify(token).role == "director"
