"""Roles, groups and assignments (ADR 0003 decisions 1 to 5)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from older import as_before

from mvd.core import identity, permissions
from mvd.core.actions import Action, ActionRegistry, Risk
from mvd.core.identity import Identities, IdentityError, Kind, Principal
from mvd.core.permissions import GrantError, Holder, Permissions
from mvd.core.roles import RoleError, Roles
from mvd.core.storage import Store

ACTIONS = (
    Action("monitoring.incident.read", Risk.READ, "x"),
    Action("monitoring.incident.close", Risk.WRITE, "x"),
    Action("system.machine.root", Risk.RISKY, "x"),
)


@dataclass
class Env:
    perms: Permissions
    ids: Identities
    roles: Roles
    admin: Principal


@pytest.fixture
def env(tmp_path: Path) -> Env:
    store = Store(tmp_path / "s" / "mvd.db", [identity.SCHEMA, permissions.SCHEMA])
    registry = ActionRegistry()
    registry.register(ACTIONS[:2], domain="monitoring")
    registry.register(ACTIONS[2:], domain="system")
    perms = Permissions(store, registry)
    ids = Identities(store)
    admin = ids.add("admin", Kind.PERSON)
    perms.grant(admin, by=admin, bootstrap=True, pattern="*")
    perms.grant(admin, by=admin, bootstrap=True, pattern="system.machine.root")
    return Env(perms, ids, Roles(store, ids, perms), admin)


def _acting(env: Env, who: Principal, assignment: str) -> Principal:
    _, token = env.ids.issue_token(who.id, "t", assignment=assignment)
    found = env.ids.authenticate(token)
    assert found is not None
    return found


def test_what_was_given_before_rights_added_up_stays_apart(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.incident.close")
    agent = env.ids.add("service-a", Kind.AGENT)
    env.perms.grant(agent, by=env.admin, pattern="monitoring.incident.read")
    assignment = env.roles.assign(role.id, by=env.admin, principal=agent)
    as_before(env.perms.store)

    acting = _acting(env, agent, assignment.id)
    assert acting.role == "director"
    assert acting.actor == "role:director via agent:service-a"
    assert env.perms.allowed(acting, "monitoring.incident.close")
    # Its own grant does not come along when it acts as the role.
    assert not env.perms.allowed(acting, "monitoring.incident.read")
    # And acting as itself, the role's grant is not there.
    assert env.perms.allowed(agent, "monitoring.incident.read")
    assert not env.perms.allowed(agent, "monitoring.incident.close")


def test_ending_the_assignment_or_disabling_the_role_stops_the_token(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.incident.read")
    agent = env.ids.add("service-a", Kind.AGENT)
    first = env.roles.assign(role.id, by=env.admin, principal=agent)
    _, token = env.ids.issue_token(agent.id, "t", assignment=first.id)
    acting = env.ids.authenticate(token)
    assert acting is not None

    env.roles.set_role_active(role.id, False, by=env.admin)
    assert env.ids.authenticate(token) is None
    assert not env.perms.allowed(acting, "monitoring.incident.read")
    env.roles.set_role_active(role.id, True, by=env.admin)
    assert env.ids.authenticate(token) is not None

    assert env.roles.end_assignment(first.id, by=env.admin)
    assert env.ids.authenticate(token) is None
    assert not env.perms.allowed(acting, "monitoring.incident.read")


def test_an_assignment_with_an_end_stops_after_it(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    agent = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.assign(
            role.id, by=env.admin, principal=agent, ends_at=datetime.now(UTC) - timedelta(1)
        )
    later = env.roles.assign(
        role.id, by=env.admin, principal=agent, ends_at=datetime.now(UTC) + timedelta(hours=1)
    )
    assert later.ends_at is not None
    assert [a.id for a, _ in env.roles.live_roles(agent)] == [later.id]


def test_a_token_cannot_bind_an_assignment_of_someone_else(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    a = env.ids.add("service-a", Kind.AGENT)
    b = env.ids.add("service-b", Kind.AGENT)
    assignment = env.roles.assign(role.id, by=env.admin, principal=a)
    with pytest.raises(IdentityError):
        env.ids.issue_token(b.id, "t", assignment=assignment.id)


def test_role_rights_are_never_granted_onward(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.*")
    agent = env.ids.add("service-a", Kind.AGENT)
    other = env.ids.add("service-b", Kind.AGENT)
    acting = _acting(env, agent, env.roles.assign(role.id, by=env.admin, principal=agent).id)
    assert not env.perms.holds(acting, "monitoring.incident.read", None)
    with pytest.raises(GrantError):
        env.perms.grant(other, by=acting, pattern="monitoring.incident.read")
    with pytest.raises(RoleError):
        env.roles.assign(role.id, by=acting, principal=other)


def test_assigning_needs_every_grant_of_the_role(env: Env) -> None:
    role = env.roles.create_role("root-role", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="system.machine.root")
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="monitoring.*")
    agent = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.assign(role.id, by=manager, principal=agent)


def test_nobody_assigns_to_themselves_or_their_own_creation(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    with pytest.raises(RoleError):
        env.roles.assign(role.id, by=env.admin, principal=env.admin)
    made = env.ids.add("helper", Kind.AGENT, created_by=env.admin.id)
    with pytest.raises(RoleError):
        env.roles.assign(role.id, by=env.admin, principal=made)
    group = env.roles.create_group("crew", by=env.admin)
    with pytest.raises(RoleError):
        env.roles.add_member(group.id, made, by=env.admin)


def test_nobody_widens_a_role_they_fill(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    person = env.ids.add("person-b", Kind.PERSON)
    env.perms.grant(person, by=env.admin, pattern="monitoring.*")
    env.roles.assign(role.id, by=env.admin, principal=person)
    with pytest.raises(GrantError):
        env.perms.grant_holder(role.holder, by=person, pattern="monitoring.incident.read")
    other = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.assign(role.id, by=person, principal=other)


def test_group_members_get_the_groups_grants_acting_as_themselves(env: Env) -> None:
    group = env.roles.create_group("household", by=env.admin)
    env.perms.grant_holder(group.holder, by=env.admin, pattern="monitoring.incident.read")
    member = env.ids.add("person-b", Kind.PERSON)
    assert not env.perms.allowed(member, "monitoring.incident.read")
    env.roles.add_member(group.id, member, by=env.admin)
    assert env.perms.allowed(member, "monitoring.incident.read")
    assert env.roles.remove_member(group.id, member.id, by=env.admin)
    assert not env.perms.allowed(member, "monitoring.incident.read")


def test_umbrella_groups_pass_their_grants_one_level_down(env: Env) -> None:
    umbrella = env.roles.create_group("everyone", by=env.admin, umbrella=True)
    group = env.roles.create_group("household", by=env.admin)
    env.perms.grant_holder(umbrella.holder, by=env.admin, pattern="monitoring.incident.read")
    member = env.ids.add("person-b", Kind.PERSON)
    env.roles.add_member(group.id, member, by=env.admin)
    env.roles.add_to_umbrella(umbrella.id, group.id, by=env.admin)
    assert env.perms.allowed(member, "monitoring.incident.read")
    # No nesting: umbrellas hold plain groups only, groups hold principals only.
    other = env.roles.create_group("other-umbrella", by=env.admin, umbrella=True)
    with pytest.raises(RoleError):
        env.roles.add_to_umbrella(other.id, umbrella.id, by=env.admin)
    with pytest.raises(RoleError):
        env.roles.add_member(umbrella.id, member, by=env.admin)


def test_a_role_assigned_to_a_group_reaches_each_member(env: Env) -> None:
    role = env.roles.create_role("assistant", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.incident.read")
    group = env.roles.create_group("agents", by=env.admin)
    a = env.ids.add("service-a", Kind.AGENT)
    env.roles.add_member(group.id, a, by=env.admin)
    assignment = env.roles.assign(role.id, by=env.admin, group_id=group.id)
    acting = _acting(env, a, assignment.id)
    assert env.perms.allowed(acting, "monitoring.incident.read")
    # Leaving the group ends acting as the group's role.
    env.roles.remove_member(group.id, a.id, by=env.admin)
    assert not env.perms.allowed(acting, "monitoring.incident.read")


def test_adding_a_member_needs_the_groups_and_its_roles_grants(env: Env) -> None:
    role = env.roles.create_role("root-role", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="system.machine.root")
    group = env.roles.create_group("ops", by=env.admin)
    env.roles.assign(role.id, by=env.admin, group_id=group.id)
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="monitoring.*")
    agent = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.add_member(group.id, agent, by=manager)
    env.roles.add_member(group.id, agent, by=env.admin)


def test_nobody_widens_a_group_they_are_in(env: Env) -> None:
    group = env.roles.create_group("household", by=env.admin)
    person = env.ids.add("person-b", Kind.PERSON)
    env.perms.grant(person, by=env.admin, pattern="monitoring.*")
    env.roles.add_member(group.id, person, by=env.admin)
    with pytest.raises(GrantError):
        env.perms.grant_holder(group.holder, by=person, pattern="monitoring.incident.read")


def test_names_are_checked_and_unique(env: Env) -> None:
    env.roles.create_role("director", by=env.admin)
    with pytest.raises(RoleError):
        env.roles.create_role("director", by=env.admin)
    with pytest.raises(RoleError):
        env.roles.create_role("Bad Name", by=env.admin)
    assert env.roles.role_by_name("director") is not None
    assert [r.name for r in env.roles.roles()] == ["director"]
    assert env.perms.holder_grants(Holder("role", "r_missing")) == []
    with pytest.raises(GrantError):
        env.perms.grant_holder(Holder("role", "r_missing"), by=env.admin, pattern="*")


def test_a_bound_token_stops_when_its_principal_is_blocked(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    agent = env.ids.add("service-a", Kind.AGENT)
    assignment = env.roles.assign(role.id, by=env.admin, principal=agent)
    _, token = env.ids.issue_token(agent.id, "t", assignment=assignment.id)
    env.ids.set_active(agent.id, False)
    assert env.ids.authenticate(token) is None


def test_an_assignment_past_its_end_gives_nothing(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.incident.read")
    agent = env.ids.add("service-a", Kind.AGENT)
    assignment = env.roles.assign(
        role.id, by=env.admin, principal=agent, ends_at=datetime.now(UTC) + timedelta(hours=1)
    )
    _, token = env.ids.issue_token(agent.id, "t", assignment=assignment.id)
    acting = env.ids.authenticate(token)
    assert acting is not None
    with env.ids._store.transaction() as conn:
        conn.execute(
            "UPDATE assignment SET ends_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), assignment.id),
        )
    assert env.ids.authenticate(token) is None
    assert not env.perms.allowed(acting, "monitoring.incident.read")
    assert env.roles.live_roles(agent) == []


def test_a_member_cannot_add_members_with_the_groups_rights(env: Env) -> None:
    group = env.roles.create_group("ops", by=env.admin)
    env.perms.grant_holder(group.holder, by=env.admin, pattern="system.machine.root")
    member = env.ids.add("person-b", Kind.PERSON)
    env.roles.add_member(group.id, member, by=env.admin)
    assert env.perms.allowed(member, "system.machine.root")
    # Rights that come with a group are used, never handed on.
    assert not env.perms.holds(member, "system.machine.root", None)
    outsider = env.ids.add("service-x", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.add_member(group.id, outsider, by=member)
    with pytest.raises(GrantError):
        env.perms.grant(outsider, by=member, pattern="system.machine.root")


def test_an_umbrella_never_reaches_a_principal_the_giver_created(env: Env) -> None:
    umbrella = env.roles.create_group("everyone", by=env.admin, umbrella=True)
    env.perms.grant_holder(umbrella.holder, by=env.admin, pattern="system.machine.root")
    group = env.roles.create_group("helpers", by=env.admin)
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="system.machine.root")
    helper = env.ids.add("helper", Kind.AGENT, created_by=manager.id)
    env.roles.add_member(group.id, helper, by=env.admin)
    with pytest.raises(RoleError):
        env.roles.add_to_umbrella(umbrella.id, group.id, by=manager)


def test_an_umbrella_with_a_role_needs_the_roles_grants(env: Env) -> None:
    umbrella = env.roles.create_group("everyone", by=env.admin, umbrella=True)
    role = env.roles.create_role("root-role", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="system.machine.root")
    env.roles.assign(role.id, by=env.admin, group_id=umbrella.id)
    group = env.roles.create_group("helpers", by=env.admin)
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="monitoring.*")
    with pytest.raises(RoleError):
        env.roles.add_to_umbrella(umbrella.id, group.id, by=manager)
    agent = env.ids.add("service-a", Kind.AGENT)
    env.roles.add_member(group.id, agent, by=env.admin)
    env.roles.add_to_umbrella(umbrella.id, group.id, by=env.admin)
    assignment = env.roles.live_roles(agent)[0][0]
    assert env.perms.allowed(_acting(env, agent, assignment.id), "system.machine.root")


def test_enabling_a_role_again_is_checked_like_handing_it_out(env: Env) -> None:
    role = env.roles.create_role("root-role", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="system.machine.root")
    env.roles.set_role_active(role.id, False, by=env.admin)
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="monitoring.*")
    with pytest.raises(RoleError):
        env.roles.set_role_active(role.id, True, by=manager)
    env.roles.set_role_active(role.id, False, by=manager)  # switching off is always allowed
    env.roles.set_role_active(role.id, True, by=env.admin)


def test_a_risky_action_through_a_role_needs_its_exact_name(env: Env) -> None:
    role = env.roles.create_role("everything", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, role="admin")
    agent = env.ids.add("service-a", Kind.AGENT)
    acting = _acting(env, agent, env.roles.assign(role.id, by=env.admin, principal=agent).id)
    assert env.perms.allowed(acting, "monitoring.incident.close")
    assert not env.perms.allowed(acting, "system.machine.root")


def test_the_store_refuses_nesting_also_outside_the_code(env: Env) -> None:
    umbrella = env.roles.create_group("everyone", by=env.admin, umbrella=True)
    other = env.roles.create_group("all", by=env.admin, umbrella=True)
    with pytest.raises(sqlite3.IntegrityError), env.ids._store.transaction() as conn:
        conn.execute("INSERT INTO umbrella_member VALUES (?, ?, 'x', 'x')", (other.id, umbrella.id))
    with pytest.raises(sqlite3.IntegrityError), env.ids._store.transaction() as conn:
        conn.execute(
            "INSERT INTO group_member VALUES (?, ?, 'x', 'x')", (umbrella.id, env.admin.id)
        )


def test_giving_out_a_roles_credential_needs_what_connecting_needs(env: Env) -> None:
    role = env.roles.create_role("root-role", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="system.machine.root")
    env.roles.check_credential(role.id, by=env.admin)
    manager = env.ids.add("manager", Kind.PERSON)
    env.perms.grant(manager, by=env.admin, pattern="monitoring.*")
    with pytest.raises(RoleError):
        env.roles.check_credential(role.id, by=manager)
    agent = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError):
        env.roles.check_credential(role.id, by=agent)
    env.roles.assign(role.id, by=env.admin, principal=manager)
    with pytest.raises(RoleError):
        env.roles.check_credential(role.id, by=manager)


def test_the_live_assignment_skips_one_past_its_end(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    agent = env.ids.add("service-a", Kind.AGENT)
    first = env.roles.assign(
        role.id, by=env.admin, principal=agent, ends_at=datetime.now(UTC) + timedelta(hours=1)
    )
    with env.ids._store.transaction() as conn:
        conn.execute(
            "UPDATE assignment SET ends_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), first.id),
        )
    assert env.roles.live_assignment_of(role.id, agent) is None
    second = env.roles.assign(role.id, by=env.admin, principal=agent)
    found = env.roles.live_assignment_of(role.id, agent)
    assert found is not None
    assert found.id == second.id


def test_a_token_in_its_grace_period_is_not_renewable(env: Env) -> None:
    role = env.roles.create_role("director", by=env.admin)
    agent = env.ids.add("service-a", Kind.AGENT)
    assignment = env.roles.assign(role.id, by=env.admin, principal=agent)
    old, _ = env.ids.issue_token(agent.id, "t", assignment=assignment.id)
    assert env.ids.renewable_token(assignment.id) == old
    new, _, _ = env.ids.rotate_token(old, grace=timedelta(hours=1))
    assert env.ids.renewable_token(assignment.id) == new
    env.ids.revoke_token(new)
    # The old token still works for its grace period, but cannot be renewed again.
    assert env.ids.token_principal(old) is not None
    assert env.ids.renewable_token(assignment.id) is None


def test_what_a_role_or_group_holds_is_known_while_nobody_fills_it(env: Env) -> None:
    read, close = "monitoring.incident.read", "monitoring.incident.close"
    role = env.roles.create_role("director", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern=read, scope="monitor:web-a")
    assert env.perms.holder_allowed(role.holder, read, "monitor:web-a")
    assert not env.perms.holder_allowed(role.holder, read, "monitor:web-b")
    assert not env.perms.holder_allowed(role.holder, read)
    assert not env.perms.holder_allowed(role.holder, close, "monitor:web-a")
    assert not env.perms.holder_allowed(role.holder, "monitoring.no.such")
    env.roles.set_role_active(role.id, False, by=env.admin)
    assert not env.perms.holder_allowed(role.holder, read, "monitor:web-a")

    group = env.roles.create_group("household", by=env.admin)
    assert not env.perms.holder_allowed(group.holder, close)
    umbrella = env.roles.create_group("everyone", by=env.admin, umbrella=True)
    env.perms.grant_holder(umbrella.holder, by=env.admin, pattern=close)
    env.roles.add_to_umbrella(umbrella.id, group.id, by=env.admin)
    assert env.perms.holder_allowed(group.holder, close)
    assert not env.perms.holder_allowed(Holder("role", "r_unknown"), read)


def _old_right(env: Env, role_id: str, pattern: str) -> None:
    """A right on an action MVD had when it was given."""
    with env.perms.store.transaction() as conn:
        conn.execute(
            "INSERT INTO holder_grant (id, role, pattern, mode, granted_by, granted_at)"
            " VALUES ('hg_old', ?, ?, 'free', 'person:admin', '2026-01-01T00:00:00+00:00')",
            (role_id, pattern),
        )


def test_a_right_mvd_no_longer_has_does_not_stop_a_role(env: Env) -> None:
    role = env.roles.create_role("helper", by=env.admin)
    env.perms.grant_holder(role.holder, by=env.admin, pattern="monitoring.incident.read")
    _old_right(env, role.id, "docs.overview.read")
    agent, assignment, _ = env.roles.connect(role.id, "service-a", by=env.admin, days=1)
    acting = _acting(env, agent, assignment.id)
    assert env.perms.allowed(acting, "monitoring.incident.read")
    assert not env.perms.allowed(acting, "docs.overview.read")


def test_any_other_unknown_right_still_stops_a_role(env: Env) -> None:
    # Its part of MVD may be off and come back: then it would give something.
    role = env.roles.create_role("helper", by=env.admin)
    _old_right(env, role.id, "docs.page.erase")
    with pytest.raises(RoleError, match=r"docs\.page\.erase"):
        env.roles.connect(role.id, "service-a", by=env.admin, days=1)


def test_a_retired_name_never_comes_back() -> None:
    registry = ActionRegistry()
    with pytest.raises(ValueError, match="retired"):
        registry.register([Action("docs.overview.read", Risk.READ, "x")], domain="docs")


def test_a_refusal_names_the_role_and_only_the_missing_rights(env: Env) -> None:
    role = env.roles.create_role("root-keeper", by=env.admin)
    for pattern in ("monitoring.incident.read", "system.machine.root"):
        env.perms.grant_holder(role.holder, by=env.admin, pattern=pattern)
    other = env.ids.add("other", Kind.PERSON)
    env.perms.grant(other, by=env.admin, pattern="monitoring.*")
    agent = env.ids.add("service-a", Kind.AGENT)
    with pytest.raises(RoleError) as refused:
        env.roles.assign(role.id, by=other, principal=agent)
    assert refused.value.code == "not_held"
    assert refused.value.about == {
        "kind": "role",
        "name": "root-keeper",
        "rights": ["system.machine.root"],
    }


def test_a_free_name_avoids_agents_and_roles(env: Env) -> None:
    assert env.roles.free_name("helper") == "helper"
    env.ids.add("helper", Kind.AGENT)
    env.roles.create_role("helper-2", by=env.admin)
    assert env.roles.free_name("helper") == "helper-3"


def test_a_used_role_name_is_said_with_a_code(env: Env) -> None:
    env.roles.create_role("helper", by=env.admin)
    with pytest.raises(RoleError) as refused:
        env.roles.create_role("helper", by=env.admin)
    assert (refused.value.code, refused.value.about) == ("name_used", {"name": "helper"})
