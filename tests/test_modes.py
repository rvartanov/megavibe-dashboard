"""Grant modes and approvals (ADR 0003 decisions 6 and 7)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import GrantError, Mode

MVD = "https://mvd.example.test"
SESSION = "/api/core/session"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=MVD)


def _admin(core: Core, name: str = "admin") -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, core.identities.issue_token(who.id, "test")[1]


def _browser(core: Core, token: str) -> TestClient:
    client = _client(core)
    assert client.post(SESSION, json={"token": token}, headers={"Origin": MVD}).status_code == 200
    return client


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _agent_with(core: Core, admin: Principal, pattern: str, mode: Mode) -> tuple[Principal, str]:
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern=pattern, mode=mode)
    return agent, core.identities.issue_token(agent.id, "t")[1]


def test_the_strictest_mode_wins(core: Core) -> None:
    admin, _ = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage")
    assert core.permissions.mode(agent, "core.principal.manage") is Mode.FREE
    core.permissions.grant(agent, by=admin, pattern="core.*", mode=Mode.REPORT)
    assert core.permissions.mode(agent, "core.principal.manage") is Mode.REPORT
    # Reads are always free.
    assert core.permissions.mode(agent, "core.principal.read") is Mode.FREE


def test_report_mode_runs_and_queues_a_report(core: Core) -> None:
    admin, admin_token = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.REPORT)
    client = _client(core)
    made = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(token)
    )
    assert made.status_code == 201
    reports = client.get("/api/core/reports", headers=_auth(admin_token)).json()
    assert [(r["actor"], r["action"]) for r in reports] == [
        ("agent:agent-a", "core.principal.manage")
    ]


def test_approve_mode_waits_for_a_person_and_runs_that_exact_request(core: Core) -> None:
    admin, admin_token = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    client = _client(core)
    body = {"name": "agent-x", "kind": "agent"}
    asked = client.post("/api/core/principals", json=body, headers=_auth(token))
    assert asked.status_code == 202
    approval = asked.json()["detail"]["approval"]
    assert core.identities.by_name("agent-x") is None

    # Not approved yet: sending the id does not help.
    early = client.post(
        "/api/core/principals", json=body, headers={**_auth(token), "MVD-Approval": approval}
    )
    assert early.status_code == 403

    browser = _browser(core, admin_token)
    open_ = browser.get("/api/core/approvals").json()["to_decide"]
    assert [a["id"] for a in open_] == [approval]
    assert '"agent-x"' in open_[0]["summary"]  # the approver sees the real request
    decided = browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers={"Origin": MVD}
    )
    assert decided.status_code == 200

    # Another request does not match the approval.
    other = client.post(
        "/api/core/principals",
        json={"name": "agent-y", "kind": "agent"},
        headers={**_auth(token), "MVD-Approval": approval},
    )
    assert other.status_code == 403
    done = client.post(
        "/api/core/principals", json=body, headers={**_auth(token), "MVD-Approval": approval}
    )
    assert done.status_code == 201
    # Used once.
    again = client.post(
        "/api/core/principals",
        json={"name": "agent-x2", "kind": "agent"},
        headers={**_auth(token), "MVD-Approval": approval},
    )
    assert again.status_code == 403
    outcomes = [e.outcome for e in core.audit.entries() if e.action == "core.principal.manage"]
    assert outcomes[:1] == ["pending"]
    assert "ok" in outcomes


def test_a_rejected_request_never_runs(core: Core) -> None:
    admin, admin_token = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    client = _client(core)
    body = {"name": "agent-x", "kind": "agent"}
    approval = client.post("/api/core/principals", json=body, headers=_auth(token)).json()[
        "detail"
    ]["approval"]
    browser = _browser(core, admin_token)
    browser.post(
        f"/api/core/approvals/{approval}/decision",
        json={"approve": False, "reason": "not now"},
        headers={"Origin": MVD},
    )
    done = client.post(
        "/api/core/principals", json=body, headers={**_auth(token), "MVD-Approval": approval}
    )
    assert done.status_code == 403


def test_only_a_signed_in_person_holding_the_action_decides(core: Core) -> None:
    admin, admin_token = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    client = _client(core)
    approval = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(token)
    ).json()["detail"]["approval"]
    # A bearer token cannot decide; it needs a fresh browser session.
    bearer = client.post(
        f"/api/core/approvals/{approval}/decision",
        json={"approve": True},
        headers=_auth(admin_token),
    )
    assert bearer.status_code in (401, 403)
    # A person without the action cannot decide.
    viewer = core.identities.add("person-v", Kind.PERSON)
    core.permissions.grant(viewer, by=admin, role="viewer")
    viewer_browser = _browser(core, core.identities.issue_token(viewer.id, "t")[1])
    assert viewer_browser.get("/api/core/approvals").json()["to_decide"] == []
    refused = viewer_browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers={"Origin": MVD}
    )
    assert refused.status_code == 400


def test_an_agent_changing_rights_always_needs_approval(core: Core) -> None:
    admin, _ = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.grant.manage")
    assert core.permissions.mode(agent, "core.grant.manage") is Mode.APPROVE
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.grant.manage")
    assert core.permissions.mode(person, "core.grant.manage") is Mode.FREE


def test_nobody_hands_on_a_looser_mode_than_they_hold(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    core.permissions.grant(person, by=admin, pattern="core.grant.manage")
    other = core.identities.add("agent-c", Kind.AGENT)
    with pytest.raises(GrantError):
        core.permissions.grant(other, by=person, pattern="core.principal.manage")
    core.permissions.grant(other, by=person, pattern="core.principal.manage", mode=Mode.APPROVE)


def test_modes_change_only_by_someone_who_holds_the_grant(core: Core) -> None:
    admin, _ = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    grant = core.permissions.grant(agent, by=admin, pattern="core.principal.manage")
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    with pytest.raises(GrantError):
        core.permissions.set_mode(grant.id, Mode.FREE, by=person)
    assert core.permissions.set_mode(grant.id, Mode.APPROVE, by=person)
    assert core.permissions.mode(agent, "core.principal.manage") is Mode.APPROVE
    own = core.permissions.grants(person)[0]
    with pytest.raises(GrantError):
        core.permissions.set_mode(own.id, Mode.FREE, by=person)


def test_without_a_request_digest_approve_mode_refuses(core: Core) -> None:
    from mvd.core.approvals import ApprovalRequired

    admin, _ = _admin(core)
    agent, _ = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    with pytest.raises(ApprovalRequired) as caught:
        core.perform(agent, "core.principal.manage", lambda: None)
    assert caught.value.approval is None
