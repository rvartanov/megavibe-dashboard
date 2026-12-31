"""Connecting an AI service as a role, and the roles API (ADR 0003 decisions 1-5 and 9)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import RedactFilter, redact

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _admin(core: Core) -> tuple[Principal, str]:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, core.identities.issue_token(who.id, "test")[1]


def _signed_in(client: TestClient, token: str) -> None:
    assert (
        client.post("/api/core/session", json={"token": token}, headers=ORIGIN).status_code == 200
    )
    make_strong(client.app.state.core, client)  # type: ignore[attr-defined]


def _role(client: TestClient, name: str = "watcher", right: str = "monitoring.status.read") -> str:
    made = client.post("/api/core/estate/roles", json={"name": name}, headers=ORIGIN)
    assert made.status_code == 201, made.text
    role_id = str(made.json()["id"])
    granted = client.post(
        f"/api/core/estate/roles/{role_id}/grants",
        json={"pattern": right},
        headers=ORIGIN,
    )
    assert granted.status_code == 201, granted.text
    return role_id


def _connect(client: TestClient, role_id: str, via: str = "bearer", **more: Any) -> Any:
    return client.post(
        f"/api/core/estate/roles/{role_id}/connections",
        json={"name": "claude-one", "via": via, "days": 30, **more},
        headers=ORIGIN,
    )


def _tools(client: TestClient, path: str = "/mcp", token: str | None = None) -> Any:
    headers = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers
    )


def test_a_person_connects_a_service_as_a_role(core: Core, client: TestClient) -> None:
    _, token = _admin(core)
    _signed_in(client, token)
    role_id = _role(client)
    made = _connect(client, role_id)
    assert made.status_code == 201, made.text
    secret = made.json()["token"]
    entity = core.identities.get(made.json()["principal"])
    assert entity is not None
    assert entity.kind is Kind.AGENT
    client.cookies.clear()
    listed = _tools(client, token=secret)
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert "monitoring_status" in names
    assert "core_audit_read" not in names  # the role, not the admin who connected it
    roles = client.get("/api/core/estate/roles", headers={"Authorization": f"Bearer {token}"})
    [role] = [r for r in roles.json() if r["id"] == role_id]
    assert role["assignments"][0]["principal"] == entity.id


def test_a_secret_url_works_only_as_a_url(core: Core, client: TestClient) -> None:
    _, token = _admin(core)
    _signed_in(client, token)
    role_id = _role(client)
    made = _connect(client, role_id, via="url")
    assert made.status_code == 201, made.text
    path = made.json()["path"]
    assert path.startswith("/mcp/u/")
    assert "token" not in made.json()
    secret = path.removeprefix("/mcp/u/")
    client.cookies.clear()
    assert _tools(client, path).status_code == 200
    # The URL secret is no bearer token, and a bearer token is no URL secret.
    assert _tools(client, token=secret).status_code == 401
    assert _tools(client, f"/mcp/u/{token}").status_code == 401
    assert _tools(client, "/mcp/u/nothing-here").status_code == 401
    # Nor does it open a browser session.
    assert (
        client.post("/api/core/session", json={"token": secret}, headers=ORIGIN).status_code == 401
    )


def test_only_a_signed_in_person_connects(core: Core, client: TestClient) -> None:
    _, token = _admin(core)
    _signed_in(client, token)
    role_id = _role(client)
    client.cookies.clear()
    with_token = client.post(
        f"/api/core/estate/roles/{role_id}/connections",
        json={"name": "claude-one"},
        headers={"Authorization": f"Bearer {token}", **ORIGIN},
    )
    assert with_token.status_code in (401, 403)
    assert core.identities.by_name("claude-one") is None


def test_ending_the_assignment_stops_the_connection(core: Core, client: TestClient) -> None:
    _, token = _admin(core)
    _signed_in(client, token)
    role_id = _role(client)
    made = _connect(client, role_id).json()
    ended = client.delete(f"/api/core/estate/assignments/{made['assignment']}", headers=ORIGIN)
    assert ended.status_code == 200, ended.text
    client.cookies.clear()
    assert _tools(client, token=made["token"]).status_code == 401


def test_nobody_connects_a_role_with_more_than_they_hold(core: Core, client: TestClient) -> None:
    admin, token = _admin(core)
    other = core.identities.add("other-person", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern="core.role.manage")
    core.permissions.grant(other, by=admin, pattern="core.role.read")
    other_token = core.identities.issue_token(other.id, "t")[1]
    _signed_in(client, token)
    role_id = _role(client)
    client.cookies.clear()
    _signed_in(client, other_token)
    refused = _connect(client, role_id)
    assert refused.status_code == 400
    assert core.identities.by_name("claude-one") is None


def test_roles_are_read_with_the_right_only(core: Core, client: TestClient) -> None:
    _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    agent_token = core.identities.issue_token(agent.id, "t")[1]
    answer = client.get(
        "/api/core/estate/roles", headers={"Authorization": f"Bearer {agent_token}"}
    )
    assert answer.status_code == 403


def test_the_access_log_never_shows_a_secret_url() -> None:
    assert redact('"POST /mcp/u/abc123 HTTP/1.1"') == '"POST /mcp/u/••• HTTP/1.1"'
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s"', ("1.2.3.4", "POST", "/mcp/u/x"), None
    )
    RedactFilter().filter(record)
    assert "/mcp/u/x" not in record.getMessage()


def test_the_access_log_never_shows_what_someone_searched_for() -> None:
    line = '"GET /api/core/search?q=lamp&person=keeper-a HTTP/1.1"'
    assert redact(line) == '"GET /api/core/search?••• HTTP/1.1"'
    assert redact("/api/docs/pages?x=1") == "/api/docs/pages?x=1"
    line = '"GET /api/ai/muse/back?code=made-up&state=x HTTP/1.1"'
    assert redact(line) == '"GET /api/ai/muse/back?••• HTTP/1.1"'
    assert redact("/_mvd/callback?code=made-up") == "/_mvd/callback?•••"


def test_a_key_or_address_can_have_several_roles(core: Core, client: TestClient) -> None:
    """As an app that signs in can (ADR 0028 decision 7): their rights add up."""
    _, token = _admin(core)
    _signed_in(client, token)
    first = _role(client, "reader", "core.audit.read")
    second = _role(client, "looker")
    risky = _role(client, "keeper", "core.token.issue")
    made = _connect(client, first, also=[second, first])
    assert made.status_code == 201, made.text
    who = core.identities.authenticate(made.json()["token"])
    assert who is not None
    assert set(who.roles) == {"reader", "looker"}
    for right in ("core.audit.read", "monitoring.status.read"):
        assert core.permissions.allowed(who, right)
    # All or nothing: a role that is not there, and a risky one with a secret address.
    for name, also, via, code in (
        ("agent-x", ["r_none"], "bearer", 404),
        ("agent-y", [risky], "url", 400),
    ):
        refused = _connect(client, first, name=name, also=also, via=via)
        assert refused.status_code == code, refused.text
        assert core.identities.by_name(name) is None
