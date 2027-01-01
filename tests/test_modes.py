"""Grant modes and approvals (ADR 0003 decisions 6 and 7)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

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
    make_strong(core, client)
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
    refused = browser.post(
        f"/api/core/approvals/{approval}/decision",
        json={"approve": False, "reason": "not now"},
        headers={"Origin": MVD},
    )
    assert refused.status_code == 200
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


def _ask(core: Core, token: str, body: object, approval: str | None = None) -> Any:
    headers = _auth(token) if approval is None else {**_auth(token), "MVD-Approval": approval}
    return _client(core).post("/api/core/principals", json=body, headers=headers)


def test_a_body_that_cannot_be_shown_whole_cannot_be_approved(core: Core) -> None:
    admin, _ = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    raw = '{"name": "agent-x", "kind": "agent", "name": "agent-evil"}'
    sent = _client(core).post(
        "/api/core/principals",
        content=raw,
        headers={**_auth(token), "Content-Type": "application/json"},
    )
    assert sent.status_code == 409  # a repeated key is never shown, so never approved


def test_long_bodies_are_shown_whole_and_secrets_masked(core: Core) -> None:
    admin, _ = _admin(core)
    agent, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    body = {"name": "agent-x", "kind": "agent", "note": " " * 5000, "token": "s3cret"}
    asked = _ask(core, token, body)
    approval = core.approvals.get(asked.json()["detail"]["approval"])
    assert approval is not None
    assert len(approval.summary) > 5000
    assert "s3cret" not in approval.summary
    # The same request again does not file a second request.
    again = _ask(core, token, body)
    assert again.json()["detail"]["approval"] == approval.id
    assert len(core.approvals.requested_by(agent)) == 1


def test_nobody_approves_what_they_would_need_approval_for(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-p", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    core.permissions.grant(person, by=admin, pattern="core.grant.manage")
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=person, pattern="core.principal.manage", mode=Mode.APPROVE)
    token = core.identities.issue_token(agent.id, "t")[1]
    approval = _ask(core, token, {"name": "agent-x", "kind": "agent"}).json()["detail"]["approval"]
    browser = _browser(core, core.identities.issue_token(person.id, "t")[1])
    assert browser.get("/api/core/approvals").json()["to_decide"] == []
    refused = browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers={"Origin": MVD}
    )
    assert refused.status_code == 400


def test_an_approval_stops_working_when_the_decider_loses_the_right(core: Core) -> None:
    admin, _ = _admin(core)
    decider = core.identities.add("person-d", Kind.PERSON)
    grant = core.permissions.grant(decider, by=admin, pattern="core.principal.manage")
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    body = {"name": "agent-x", "kind": "agent"}
    approval = _ask(core, token, body).json()["detail"]["approval"]
    browser = _browser(core, core.identities.issue_token(decider.id, "t")[1])
    assert (
        browser.post(
            f"/api/core/approvals/{approval}/decision",
            json={"approve": True},
            headers={"Origin": MVD},
        ).status_code
        == 200
    )
    core.permissions.revoke(grant.id)
    assert _ask(core, token, body, approval).status_code == 403


def test_removing_a_strict_grant_is_checked_like_loosening_it(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-p", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage")
    strict = core.permissions.grant(person, by=admin, pattern="core.*", mode=Mode.APPROVE)
    with pytest.raises(GrantError):
        core.permissions.revoke(strict.id, by=person)
    assert core.permissions.revoke(strict.id, by=admin)


def test_a_streamed_body_gets_no_approval(core: Core) -> None:
    admin, _ = _admin(core)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)

    def chunks() -> Iterator[bytes]:
        yield b'{"name": "agent-x", "kind": "agent"}'

    sent = _client(core).post(
        "/api/core/principals",
        content=chunks(),
        headers={**_auth(token), "Content-Type": "application/json"},
    )
    assert sent.status_code == 409


def test_a_role_rule_that_needs_approval_also_binds_the_decider(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-p", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage")
    role = core.roles.create_role("careful", by=admin)
    core.permissions.grant_holder(
        role.holder, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE
    )
    core.roles.assign(role.id, by=admin, principal=person)
    _, token = _agent_with(core, admin, "core.principal.manage", Mode.APPROVE)
    _ask(core, token, {"name": "agent-x", "kind": "agent"})
    assert core.approvals.pending_for(person) == []


def test_nobody_approves_a_change_to_their_own_grant(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-p", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.grant.manage")
    strict = core.permissions.grant(
        person, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE
    )
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.grant.manage")
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage")
    token = core.identities.issue_token(agent.id, "t")[1]
    asked = _client(core).put(
        f"/api/core/grants/{strict.id}/mode", json={"mode": "free"}, headers=_auth(token)
    )
    assert asked.status_code == 202
    approval = core.approvals.get(asked.json()["detail"]["approval"])
    assert approval is not None
    assert approval.scope == f"principal:{person.id}"
    assert core.approvals.pending_for(person) == []
    assert [a.id for a in core.approvals.pending_for(admin)] == [approval.id]


def test_a_role_rule_that_needs_approval_is_handed_on_with_it(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-p", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.principal.manage")
    core.permissions.grant(person, by=admin, pattern="core.grant.manage")
    role = core.roles.create_role("careful", by=admin)
    core.permissions.grant_holder(
        role.holder, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE
    )
    core.roles.assign(role.id, by=admin, principal=person)
    agent = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(GrantError):
        core.permissions.grant(agent, by=person, pattern="core.principal.manage")
    assert not core.permissions.covers_all(person, _with_free(core, admin))


def _with_free(core: Core, admin: Principal) -> Principal:
    other = core.identities.add("agent-f", Kind.AGENT)
    core.permissions.grant(other, by=admin, pattern="core.principal.manage")
    return other
