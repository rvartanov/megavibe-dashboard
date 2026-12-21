"""Several roles per agent (plan step 0c): one connection acts as every role its entity
fills directly; their grants add up and each ends with its own assignment. Synthetic data."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mvd.app import build_core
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
