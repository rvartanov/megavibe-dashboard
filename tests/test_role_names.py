"""What a role is called, and the connections of an agent (ADR 0003 decision 19). Synthetic
names only."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from mvd.app import build_core
from mvd.cli import main
from mvd.core.context import Core
from mvd.core.identity import (
    IdentityError,
    Kind,
    Principal,
    Restriction,
    Standing,
    live_assignment,
)
from mvd.core.roles import Role, RoleError


@pytest.fixture
def core(tmp_path: Path) -> Core:
    return build_core(tmp_path)


@pytest.fixture
def admin(core: Core) -> Principal:
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, role="admin", bootstrap=True)
    for action in ("core.role.manage", "core.grant.manage", "core.service.use"):
        core.permissions.grant(person, by=person, pattern=action, bootstrap=True)
    return person


def _rename(core: Core, role: Role, by: Principal, name: str, alias: str | None = None) -> Role:
    return core.roles.describe_role(role.id, by=by, name=name, alias=alias, description="")


def test_a_renamed_role_keeps_its_rights_keys_and_old_name(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("agent-x", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.audit.read")
    _, assignment, token = core.roles.connect(role.id, "agent-x-one", by=admin, days=5)
    renamed = _rename(core, role, admin, "devops", "agent-x")
    assert (renamed.id, renamed.name, renamed.alias) == (role.id, "devops", "agent-x")
    who = core.identities.authenticate(str(token))
    assert who is not None
    assert who.role == "devops"
    assert who.actor.startswith("role:devops via agent:agent-x-one")
    assert core.permissions.allowed(who, "core.audit.read")
    for name in ("devops", "agent-x"):
        found = core.roles.role_by_name(name)
        assert found is not None
        assert found.id == role.id
    with core.store.reading() as conn:
        assert live_assignment(conn, assignment.id, who.id) == (role.id, "devops")
    # Names and aliases share one space, in both directions.
    with pytest.raises(RoleError, match="in use"):
        core.roles.create_role("agent-x", by=admin)
    other = core.roles.create_role("web", by=admin)
    with pytest.raises(RoleError, match="in use"):
        _rename(core, other, admin, "agent-x")
    with pytest.raises(RoleError, match="in use"):
        _rename(core, other, admin, "web", "devops")
    # The way back.
    assert _rename(core, renamed, admin, "agent-x").alias is None


def test_who_and_what_may_not_be_renamed(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("role-a", by=admin)
    core.roles.create_role("concierge", by=admin)
    concierge = core.roles.role_by_name("concierge")
    assert concierge is not None
    for one, name, alias in (
        (concierge, "helper", None),
        (role, "concierge", None),
        (role, "role-a", "concierge"),
        (role, "role-a", "role-a"),
        (role, "Role A", None),
        (role, "r_0123456789abcdef", None),
    ):
        with pytest.raises(RoleError):
            _rename(core, one, admin, name, alias)
    # MVD finds the Concierge by its name; an alias is fine.
    assert _rename(core, concierge, admin, "concierge", "helper").alias == "helper"
    # Whoever fills a role, or acts as one, does not rename it.
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, role="admin")
    core.roles.assign(role.id, by=admin, principal=person)
    with pytest.raises(RoleError, match="fill"):
        _rename(core, role, person, "role-b")
    _, _, token = core.roles.connect(concierge.id, "agent-a", by=admin, days=5)
    agent = core.identities.authenticate(str(token))
    assert agent is not None
    with pytest.raises(RoleError):
        _rename(core, role, agent, "role-b")


def test_a_right_limited_to_the_old_name_stops_the_rename(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("role-a", by=admin)
    other = core.roles.create_role("role-b", by=admin)
    grant = core.permissions.grant_holder(
        other.holder, by=admin, pattern="core.service.use", scope="role:role-a"
    )
    with pytest.raises(RoleError, match="limited to role:role-a"):
        _rename(core, role, admin, "role-c", "role-a")
    core.permissions.revoke(grant.id, by=admin)
    assert _rename(core, role, admin, "role-c", "role-a").name == "role-c"


def test_a_former_name_stays_with_its_role(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("role-a", by=admin)
    other = core.roles.create_role("role-b", by=admin)
    _rename(core, role, admin, "role-c")
    with pytest.raises(RoleError, match="was called"):
        core.roles.create_role("role-a", by=admin)
    for name, alias in (("role-a", None), ("role-b", "role-a")):
        with pytest.raises(RoleError, match="was called"):
            _rename(core, other, admin, name, alias)
    assert _rename(core, role, admin, "role-a").name == "role-a"


def test_adding_a_connection_needs_the_right_on_that_agent(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("role-a", by=admin)
    head = core.identities.add("agent-a", Kind.AGENT)
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern="core.role.manage")
    for unknown in (head.id, "p_unknown"):
        with pytest.raises(RoleError, match="cannot add a connection"):
            core.roles.connect(role.id, "agent-a-two", by=person, days=5, agent=unknown)
    assert core.identities.by_name("agent-a-two") is None
    core.permissions.grant(
        person, by=admin, pattern="core.principal.manage", scope=f"principal:{head.id}"
    )
    made, _, _ = core.roles.connect(role.id, "agent-a-two", by=person, days=5, agent=head.id)
    assert core.identities.connected() == {made.id: head.id}


def test_connections_are_one_level_deep(core: Core, admin: Principal) -> None:
    ids = core.identities
    head, one, two = (ids.add(f"agent-{x}", Kind.AGENT) for x in "abc")
    ids.set_connection_of(one.id, head.id)
    assert ids.party(one.id) == ids.party(head.id) == [head.id, one.id]
    assert ids.party(two.id) == [two.id]
    for child, parent in ((two, one), (head, two), (two, two), (two, admin), (admin, head)):
        with pytest.raises(IdentityError):
            ids.set_connection_of(child.id, parent.id)
    machine = ids.add("machine.server-a", Kind.AGENT)
    paused = ids.add("agent-d", Kind.AGENT)
    ids.set_active(paused.id, False)
    for child, parent in ((two, machine), (two, paused), (machine, head)):
        with pytest.raises(IdentityError):
            ids.set_connection_of(child.id, parent.id)
    # Moving a connection, and taking it off.
    ids.set_connection_of(one.id, two.id)
    assert ids.connected() == {one.id: two.id}
    ids.set_connection_of(one.id, None)
    assert ids.connected() == {}


def test_the_command_line_renames_and_links(
    tmp_path: Path, core: Core, admin: Principal, capsys: pytest.CaptureFixture[str]
) -> None:
    role = core.roles.create_role("agent-x", by=admin)
    core.identities.add("agent-x", Kind.AGENT)
    core.roles.connect(role.id, "agent-x-one", by=admin, days=5)
    base = ["--data", str(tmp_path), "--admin", "person-a"]
    call = ["operator", "role", *base, "--name", "agent-x", "--rename", "devops"]
    assert main([*call, "--alias", "agent-x"]) == 0
    # Again by its old name, now an alias: the same role, nothing new made.
    assert main(["operator", "role", *base, "--name", "agent-x"]) == 0
    assert [(r.name, r.alias) for r in core.roles.roles()] == [("devops", "agent-x")]
    # The rename can run again, also without an alias, and never makes a role.
    assert main([*call, "--alias", ""]) == 0
    assert main(call) == 0
    assert main(["operator", "role", *base, "--name", "nobody", "--rename", "role-z"]) == 1
    assert [(r.name, r.alias) for r in core.roles.roles()] == [("devops", None)]
    assert main([*call, "--alias", "agent-x"]) == 0
    say = ["operator", "sort", *base, "--agent", "agent-x-one", "--as", "program"]
    assert main(say) == 0
    assert list(core.identities.sorts().values()) == ["program"]
    assert main([*say, "--agent", "nobody"]) == 1
    core.identities.add("machine.server-a", Kind.AGENT)
    say[-1] = "ai"
    capsys.readouterr()
    for lang, said in (("en", "is no AI or program"), ("nl", "is geen AI of programma")):
        assert main([*say, "--agent", "machine.server-a"], {"MVD_LANG": lang}) == 1
        assert f"machine.server-a {said}" in capsys.readouterr().err
    assert list(core.identities.sorts().values()) == ["program"]
    link = ["operator", "connection", *base, "--agent", "agent-x-one"]
    assert main([*link, "--of", "agent-x"]) == 0
    assert len(core.identities.connected()) == 1
    assert main([*link, "--of", "nobody"]) == 1
    assert main([*link, "--of", ""]) == 0
    assert core.identities.connected() == {}
    # The database itself refuses two roles with one alias.
    core.roles.create_role("role-b", by=admin)
    with pytest.raises(sqlite3.IntegrityError), core.store.unit() as conn:
        conn.execute("UPDATE role SET alias = 'agent-x'")


def test_a_role_has_a_briefing_written_by_who_holds_the_right(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("developer", by=admin)
    assert role.briefing == ""
    briefed = core.roles.brief_role(role.id, by=admin, briefing="Tests run on server-a.\n")
    assert briefed.briefing == "Tests run on server-a."
    assert core.roles.role(role.id).briefing == "Tests run on server-a."  # type: ignore[union-attr]
    # A rename keeps it.
    assert _rename(core, role, admin, "builder").briefing == "Tests run on server-a."
    with pytest.raises(RoleError, match="too long"):
        core.roles.brief_role(role.id, by=admin, briefing="x" * 8001)
    with pytest.raises(RoleError, match="unknown role"):
        core.roles.brief_role("r_none", by=admin, briefing="")
    # The route checks the right; here an agent may write it too, also for a role it fills.
    agent, _, _ = core.roles.connect(role.id, "agent-x-one", by=admin, days=5)
    acting = core.identities.get(agent.id)
    assert acting is not None
    with pytest.raises(RoleError, match="not active"):
        core.roles.brief_role(role.id, by=replace(acting, active=False), briefing="x")
    assert core.roles.brief_role(role.id, by=acting, briefing="Own.").briefing == "Own."
    other = core.roles.create_role("writer", by=admin)
    assert core.roles.brief_role(other.id, by=acting, briefing="Other.").briefing == "Other."
    # A narrowed key or a standing order does not.
    order = Standing(order="o", agent=agent.id, agent_actor="agent-x", actions=("core.role.brief",))
    with pytest.raises(RoleError, match="standing order"):
        core.roles.brief_role(role.id, by=replace(admin, standing=order), briefing="x")
    with pytest.raises(RoleError, match="narrowed key"):
        core.roles.brief_role(
            role.id, by=replace(acting, restriction=Restriction(("core.*",))), briefing="x"
        )
    # The Concierge inside MVD is told by MVD itself.
    fixed = core.roles.create_role("concierge", by=admin)
    with pytest.raises(RoleError, match="no briefing"):
        core.roles.brief_role(fixed.id, by=admin, briefing="x")
