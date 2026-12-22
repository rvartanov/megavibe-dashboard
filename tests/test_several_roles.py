"""Several roles per agent (plan step 0c): one connection acts as every role its entity
fills directly; their grants add up and each ends with its own assignment. Synthetic data."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.proposals import CONCIERGE, is_concierge
from mvd.core.roles import RoleError

MVD = "https://mvd.example.test"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _person(core: Core, name: str = "person-a") -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _role(core: Core, by: Principal, name: str, pattern: str) -> str:
    role = core.roles.create_role(name, by=by)
    core.permissions.grant_holder(role.holder, by=by, pattern=pattern)
    return role.id


def test_a_connection_acts_as_all_its_roles_at_once(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert acting.roles == ("watcher",)
    assert core.permissions.mode(acting, "core.role.read") is None
    # The person who connected it adds a second role to the same connection.
    second = core.roles.assign(reader, by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert acting.role == "watcher"
    assert acting.roles == ("watcher", "reader")
    assert core.permissions.mode(acting, "core.role.read") is not None
    assert core.permissions.mode(acting, "monitoring.status.read") is not None
    # Each role ends with its own assignment.
    core.roles.end_assignment(second.id, by=person)
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert acting.roles == ("watcher",)
    assert core.permissions.mode(acting, "core.role.read") is None


def test_ending_the_connection_s_own_role_ends_the_token(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, first, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    core.roles.assign(reader, by=person, principal=agent)
    core.roles.end_assignment(first.id, by=person)
    assert core.identities.authenticate(token) is None


def test_several_roles_never_hand_on_rights(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    manager = _role(core, person, "manager", "core.role.manage")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    core.roles.assign(manager, by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    other = core.identities.add("agent-b", Kind.AGENT)
    with pytest.raises(RoleError):
        core.roles.assign(watcher, by=acting, principal=other)


def test_only_a_person_adds_a_role_to_a_connection_they_made(core: Core) -> None:
    person = _person(core)
    other = _person(core, "person-b")
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    # Someone else may give it a role too, as with any principal they did not make.
    core.roles.assign(reader, by=other, principal=agent)
    # A plain agent the person made (not a connection) still gets no role from them.
    plain = core.identities.add("agent-p", Kind.AGENT, created_by=person.id)
    with pytest.raises(RoleError, match="created"):
        core.roles.assign(reader, by=person, principal=plain)


def test_the_concierge_role_counts_as_a_second_role(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    concierge = _role(core, person, CONCIERGE, "core.role.read")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert not is_concierge(acting)
    core.roles.assign(concierge, by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert is_concierge(acting)


def test_a_signed_agent_token_uses_its_own_role_only(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    core.roles.assign(reader, by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    narrowed = replace(acting, roles=(acting.role or "",))
    assert core.permissions.mode(narrowed, "core.role.read") is None
    assert core.permissions.mode(acting, "core.role.read") is not None


def test_adding_a_role_to_your_connection_needs_a_fresh_browser_session(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, _, _ = core.roles.connect(watcher, "agent-a", by=person, days=30)
    token = core.identities.issue_token(person.id, "test")[1]
    client = TestClient(create_app(core), base_url=MVD)
    path = f"/api/core/estate/roles/{reader}/assignments"
    by_token = client.post(
        path, json={"principal": agent.id}, headers={"Authorization": f"Bearer {token}"}
    )
    assert by_token.status_code == 403
    origin = {"Origin": MVD}
    assert (
        client.post("/api/core/session", json={"token": token}, headers=origin).status_code == 200
    )
    weak = client.post(path, json={"principal": agent.id}, headers=origin)
    assert weak.status_code == 403
    assert weak.json()["detail"]["code"] == "strong_sign_in"
    make_strong(core, client)
    in_browser = client.post(path, json={"principal": agent.id}, headers=origin)
    assert in_browser.status_code == 201, in_browser.text


# -- review of 77c2cd0 ------------------------------------------------------------------


def test_a_concierge_decision_rests_on_the_concierge_role_alone(core: Core) -> None:
    """Concierge (without the right) plus helper (with it) on one connection: the
    connection may not approve another agent's proposal with the helper's right."""
    person = _person(core)
    concierge = _role(core, person, CONCIERGE, "core.role.read")
    helper = _role(core, person, "helper", "core.principal.manage")
    agent, _, token = core.roles.connect(helper, "agent-a", by=person, days=30)
    assert token is not None
    core.roles.assign(concierge, by=person, principal=agent)
    proposer = core.identities.add("agent-p", Kind.AGENT)
    proposer_token = core.identities.issue_token(proposer.id, "t")[1]
    client = TestClient(create_app(core), base_url=MVD)
    body = {"name": "agent-x", "kind": "agent"}
    asked = client.post(
        "/api/core/principals",
        json=body,
        headers={"Authorization": f"Bearer {proposer_token}", "MVD-Propose": "1"},
    )
    assert asked.status_code == 202, asked.text
    proposal = asked.json()["detail"]["proposal"]
    decided = client.post(
        f"/api/core/proposals/{proposal}/concierge-decision",
        json={"decision": "approve", "reason": ""},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert decided.status_code != 200
    ran = client.post(
        "/api/core/principals",
        json=body,
        headers={"Authorization": f"Bearer {proposer_token}", "MVD-Proposal": proposal},
    )
    assert ran.status_code == 403
    assert core.identities.by_name("agent-x") is None
    # Escalating is still the concierge's to do, recorded as the concierge role.
    escalated = client.post(
        f"/api/core/proposals/{proposal}/concierge-decision",
        json={"decision": "escalate", "reason": ""},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert escalated.status_code == 200, escalated.text
    found = core.proposals.get(proposal)
    assert found is not None
    assert found.decided_by is not None
    assert found.decided_by.startswith(f"role:{CONCIERGE} via ")
    assert "helper" not in found.decided_by


def test_the_audit_names_every_role_a_connection_acts_with(core: Core) -> None:
    person = _person(core)
    watcher = _role(core, person, "watcher", "monitoring.status.read")
    reader = _role(core, person, "reader", "core.role.read")
    agent, _, token = core.roles.connect(watcher, "agent-a", by=person, days=30)
    assert token is not None
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert acting.actor == "role:watcher via agent:agent-a"
    core.roles.assign(reader, by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert acting.actor == "role:watcher via agent:agent-a with role:reader"


def test_the_audit_actor_stays_short_with_many_roles(core: Core) -> None:
    person = _person(core)
    first = _role(core, person, "w" * 48, "monitoring.status.read")
    agent, _, token = core.roles.connect(first, "agent-a", by=person, days=30)
    assert token is not None
    for n in range(24):
        name = f"{n:02d}" + "r" * 46
        core.roles.assign(_role(core, person, name, "core.role.read"), by=person, principal=agent)
    acting = core.identities.authenticate(token)
    assert acting is not None
    assert len(acting.actor) <= 1000
    assert acting.actor.endswith(" more")
    # An audited action still goes through.
    core.audit.append(actor=acting.actor, action="test.many", target="role:x", outcome="ok")
