"""Making access that lasts asks a strong sign-in: a token or a one-time link is not enough.
Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import make_strong, strong_headers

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


def makes_access(core: Core, who: Principal) -> list[tuple[str, str, dict[str, object], int]]:
    """Every request that makes access that lasts, and its answer after a strong sign-in."""
    for action in (
        "core.token.issue",
        "core.grant.manage",
        "core.service.manage",
        "core.wake.manage",
        "system.machine.manage",
        "system.machine.resume",
        "monitoring.status.read",
    ):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    agent = core.identities.add("agent-a", Kind.AGENT).id
    role = core.roles.create_role("watcher", by=who).id
    given = core.permissions.grant(
        core.identities.add("agent-b", Kind.AGENT), by=who, pattern="monitoring.status.read"
    ).id
    api = "/api/core"
    right = {"pattern": "monitoring.status.read"}
    service = {"name": "svc", "redirect_uris": ["https://svc.example.test/callback"]}
    return [
        ("POST", f"{api}/principals/{agent}/tokens", {"label": "t"}, 201),
        ("POST", f"{api}/principals/{agent}/grants", dict(right), 201),
        ("PUT", f"{api}/principals/{agent}/active", {"active": True}, 200),
        ("PUT", f"{api}/grants/{given}/mode", {"mode": "report"}, 200),
        ("PUT", f"{api}/wake/{agent}", {"kind": "schedule", "every_minutes": 30}, 200),
        ("POST", f"{api}/estate/roles/{role}/grants", dict(right), 201),
        ("POST", f"{api}/estate/roles/{role}/assignments", {"principal": agent}, 201),
        ("PUT", f"{api}/estate/roles/{role}/active", {"active": True}, 200),
        ("POST", f"{api}/services", dict(service), 201),
        ("POST", f"{api}/services/svc/secret", {}, 200),
        ("PUT", f"{api}/services/svc", {"label": "Notes"}, 200),
        ("POST", f"{api}/services/svc/enable", {}, 200),
        ("POST", "/api/system/machines", {"name": "server-a"}, 201),
        ("POST", "/api/system/machines/server-a/code", {}, 200),
        ("DELETE", "/api/system/stop-all", {}, 200),
    ]


@pytest.mark.parametrize("how", ["token", "link", "bearer"])
def test_a_person_makes_lasting_access_only_after_a_strong_sign_in(core: Core, how: str) -> None:
    who = admin(core)
    calls = makes_access(core, who)
    if how == "bearer":
        client = TestClient(create_app(core), base_url=MVD)
        headers = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    else:
        client, headers = weak(core, who, how), ORIGIN
    for method, path, body, _ in calls:
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code == 403, path
        assert answer.json()["detail"]["code"] == "strong_sign_in", path
        assert core.audit.entries()[-1].outcome == "denied", path


def test_a_strong_sign_in_makes_lasting_access(core: Core) -> None:
    who = admin(core)
    calls = makes_access(core, who)
    client = TestClient(create_app(core), base_url=MVD)
    headers = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    for method, path, body, status in calls:
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code == status, f"{path}: {answer.text}"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("expected", {"items": [{"kind": "service", "name": "app.service"}]}),
        ("routes/resume", {}),
    ],
)
def test_a_machine_is_let_go_on_only_after_a_strong_sign_in(
    core: Core, path: str, body: dict[str, object]
) -> None:
    who = admin(core)
    for action in ("system.machine.manage", "system.inventory.expect", "system.route.apply"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    token = core.identities.issue_token(who.id, "t")[1]
    strong = TestClient(create_app(core), base_url=MVD)
    headers = strong_headers(core, token)
    made = strong.post("/api/system/machines", json={"name": "server-a"}, headers=headers)
    assert made.status_code == 201
    answer = weak(core, who, "token").post(
        f"/api/system/machines/server-a/{path}", json=body, headers=ORIGIN
    )
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "strong_sign_in"


def test_blocking_stays_possible_with_any_session(core: Core) -> None:
    who = admin(core)
    client = weak(core, who, "token")
    agent = core.identities.add("agent-a", Kind.AGENT).id
    role = core.roles.create_role("watcher", by=who).id
    for path in (f"/api/core/principals/{agent}/active", f"/api/core/estate/roles/{role}/active"):
        assert client.put(path, json={"active": False}, headers=ORIGIN).status_code == 200


def test_an_agent_is_held_by_its_grants(core: Core) -> None:
    who = admin(core)
    keeper = core.identities.add("keeper", Kind.AGENT)
    core.permissions.grant(keeper, by=who, bootstrap=True, pattern="core.service.manage")
    client = TestClient(create_app(core), base_url=MVD)
    answer = client.post(
        "/api/core/services",
        json={"name": "svc", "redirect_uris": ["https://svc.example.test/callback"]},
        headers={"Authorization": f"Bearer {core.identities.issue_token(keeper.id, 't')[1]}"},
    )
    assert answer.status_code == 201, answer.text


def test_a_strong_sign_in_that_is_too_old_is_asked_again(core: Core) -> None:
    who = admin(core)
    calls = makes_access(core, who)
    client = TestClient(create_app(core), base_url=MVD)
    headers = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE web_session SET created_at = ?",
            ((datetime.now(UTC) - timedelta(minutes=16)).isoformat(),),
        )
    for method, path, body, _ in calls:
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code == 403, path
        assert answer.json()["detail"]["code"] == "strong_sign_in", path
        assert core.audit.entries()[-1].outcome == "denied", path
