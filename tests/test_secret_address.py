"""A secret address and a risky right never go together (ADR 0028 decision 9). Synthetic
names only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import AddressError
from mvd.core.roles import Role

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
RISKY = "core.token.issue"
CALM = "core.audit.read"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in (RISKY, "core.role.manage", "core.grant.manage", "core.principal.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _role(core: Core, admin: Principal, name: str, *patterns: str) -> Role:
    role = core.roles.create_role(name, by=admin)
    for pattern in patterns:
        core.permissions.grant_holder(role.holder, by=admin, pattern=pattern)
    return role


def _by_address(core: Core, admin: Principal) -> tuple[Principal, Role]:
    role = _role(core, admin, "reader", CALM)
    agent = core.identities.add("agent-a", Kind.AGENT)  # by nobody: who makes it gives it no group
    held = core.roles.assign(role.id, by=admin, principal=agent)
    core.identities.issue_token(agent.id, "address", 5, assignment=held.id, via="url")
    return agent, role


def test_no_address_for_who_has_a_risky_right(core: Core, admin: Principal) -> None:
    role = _role(core, admin, "keeper", CALM, RISKY)
    with pytest.raises(AddressError) as refused:
        core.roles.connect(role.id, "agent-a", by=admin, days=5, via="url")
    assert core.identities.by_name("agent-a") is None
    assert "together: agent-a" in str(refused.value)
    core.roles.connect(role.id, "agent-a", by=admin, days=5)


def test_no_risky_right_reaches_who_has_an_address(core: Core, admin: Principal) -> None:
    agent, role = _by_address(core, admin)
    keeper = _role(core, admin, "keeper", RISKY)
    before = core.permissions.effective_grants(agent), core.roles.live_roles_direct(agent)
    plain = core.roles.create_group("group-a", by=admin)
    with pytest.raises(AddressError):
        core.permissions.grant(agent, by=admin, pattern=RISKY)
    with pytest.raises(AddressError):
        core.permissions.grant_holder(role.holder, by=admin, pattern=RISKY)
    with pytest.raises(AddressError):
        core.roles.assign(keeper.id, by=admin, principal=agent)
    # A role that is off counts: it could be switched on again.
    core.roles.set_role_active(keeper.id, False, by=admin)
    with pytest.raises(AddressError):
        core.roles.assign(keeper.id, by=admin, principal=agent)
    core.roles.set_role_active(keeper.id, True, by=admin)
    # Through a group: the right first, then the member; and the member first.
    core.permissions.grant_holder(plain.holder, by=admin, pattern=RISKY)
    with pytest.raises(AddressError):
        core.roles.add_member(plain.id, agent, by=admin)
    other = core.roles.create_group("group-b", by=admin)
    core.roles.add_member(other.id, agent, by=admin)
    with pytest.raises(AddressError):
        core.roles.assign(keeper.id, by=admin, group_id=other.id)
    with pytest.raises(AddressError):
        core.permissions.grant_holder(other.holder, by=admin, pattern=RISKY)
    after = core.permissions.effective_grants(agent), core.roles.live_roles_direct(agent)
    assert after == before
    # What is not risky, and somebody without an address, go on as they did.
    core.permissions.grant(agent, by=admin, pattern="monitoring.status.read")
    third, _, _ = core.roles.connect(role.id, "agent-b", by=admin, days=5)
    core.roles.assign(keeper.id, by=admin, principal=third)
    # An address that was revoked does not count.
    [address] = core.identities.tokens(agent.id)
    core.identities.revoke_token(str(address["id"]))
    core.permissions.grant(agent, by=admin, pattern=RISKY)


def test_what_exists_keeps_working_and_gets_no_successor(
    core: Core, admin: Principal, client: TestClient
) -> None:
    role = _role(core, admin, "keeper", CALM, RISKY)
    agent, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=5)
    # As an address from before this rule.
    _, secret = core.identities.issue_token(agent.id, "old", 5, assignment=assignment.id, via="url")
    assert core.identities.authenticate(secret, via="url") is not None
    # Nothing risky comes to it, also not the same right once more.
    with pytest.raises(AddressError):
        core.permissions.grant(agent, by=admin, pattern=RISKY)
    core.permissions.grant(agent, by=admin, pattern="monitoring.status.read")
    path = f"/api/core/estate/assignments/{assignment.id}/token"
    refused = client.post(path, json={"grace_hours": 0}, headers=ORIGIN)
    assert refused.status_code == 400
    assert "secret address" in refused.json()["detail"]
    assert core.identities.authenticate(secret, via="url") is not None
    # Once that role is ended for good, its address never works again and stands in nobody's way.
    core.roles.end_assignment(assignment.id, by=admin)
    assert core.identities.authenticate(secret, via="url") is None
    core.permissions.grant(agent, by=admin, pattern=RISKY)


@pytest.fixture
def client(core: Core, admin: Principal) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        token = core.identities.issue_token(admin.id, "test")[1]
        assert c.post("/api/core/session", json={"token": token}, headers=ORIGIN).status_code == 200
        make_strong(core, c)
        yield c


def _at(text: object) -> datetime:
    return datetime.fromisoformat(str(text))


def test_an_address_lasts_thirty_days_unless_said(
    core: Core, admin: Principal, client: TestClient
) -> None:
    role = _role(core, admin, "reader", CALM)
    path = f"/api/core/estate/roles/{role.id}/connections"
    ends = {}
    asked: dict[str, dict[str, Any]] = {
        "agent-a": {"via": "url"},
        "agent-b": {"via": "url", "days": 200},
        "agent-c": {},
    }
    for name, more in asked.items():
        made = client.post(path, json={"name": name, **more}, headers=ORIGIN)
        assert made.status_code == 201, made.text
        [token] = core.identities.tokens(made.json()["principal"])
        ends[name] = round(
            (_at(token["expires_at"]) - _at(token["created_at"])) / timedelta(days=1)
        )
        assert ("path" in made.json()) is ("via" in more)
    assert ends == {"agent-a": 30, "agent-b": 200, "agent-c": 90}
    too_long = client.post(path, json={"name": "x", "via": "url", "days": 366}, headers=ORIGIN)
    assert too_long.status_code == 400
    shown = {r["name"]: r["risky"] for r in client.get("/api/core/estate/roles").json()}
    assert shown["reader"] is False
    _role(core, admin, "keeper", RISKY)
    shown = {r["name"]: r["risky"] for r in client.get("/api/core/estate/roles").json()}
    assert shown["keeper"] is True
