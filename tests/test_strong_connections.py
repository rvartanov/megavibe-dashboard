"""Connecting an AI service asks a strong sign-in: a token or a one-time link is not enough.
Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.role.manage")
    return who


def weak(core: Core, who: Principal, how: str) -> TestClient:
    client = TestClient(create_app(core), base_url=MVD)
    if how == "token":
        body = {"token": core.identities.issue_token(who.id, "t")[1]}
        path = "/api/core/session"
    else:
        body = {"secret": core.sessions.new_link(who.id)}
        path = "/api/core/session/link"
    assert client.post(path, json=body, headers=ORIGIN).status_code == 200
    return client


@pytest.mark.parametrize("how", ["token", "link"])
def test_connecting_asks_a_strong_sign_in(core: Core, how: str) -> None:
    who = admin(core)
    client = weak(core, who, how)
    role = core.roles.create_role("watcher", by=who).id
    connect = f"/api/core/estate/roles/{role}/connections"
    body = {"name": "agent-a", "via": "bearer", "days": 30}
    decision = "/api/core/oauth/requests/req_a/decision"
    answers = [
        client.post(connect, json=body, headers=ORIGIN),
        client.get("/api/core/oauth/requests/req_a"),
        client.post(decision, json={"approve": True, "name": "a", "role": role}, headers=ORIGIN),
    ]
    for answer in answers:
        assert answer.status_code == 403
        assert answer.json()["detail"]["code"] == "strong_sign_in"
    assert core.identities.by_name("agent-a") is None
    assert [e.outcome for e in core.audit.entries()][-3:] == ["denied"] * 3
    make_strong(core, client)
    assert client.post(connect, json=body, headers=ORIGIN).status_code == 201
    assert client.get("/api/core/oauth/requests/req_a").status_code == 404


def test_a_refusal_keeps_the_audit_target_short_and_printable(core: Core) -> None:
    client = weak(core, admin(core), "token")
    for path in ["x%0Ay%09z", "x" * 3000]:
        assert client.get(f"/api/core/oauth/requests/{path}").status_code == 403
    targets = [e.target for e in core.audit.entries()][-2:]
    assert targets[0] == "oauth request=x?y?z"
    assert len(targets[1]) == 200
