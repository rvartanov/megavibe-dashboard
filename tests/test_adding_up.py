"""Roles and single rights count together (ADR 0028 decisions 3, 5 and 22). Synthetic names."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from older import as_before

from mvd.app import build_core
from mvd.core import own_rights
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction, Standing
from mvd.core.permissions import GrantError, Mode
from mvd.core.proposals import as_concierge
from mvd.core.roles import Role, RoleError

READ, WRITE, WIKI = "tasks.task.read", "tasks.task.create", "docs.page.write"
RISKY = "core.role.manage"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern=RISKY)
    return who


def _role(core: Core, admin: Principal, name: str, *patterns: str, mode: Mode = Mode.FREE) -> Role:
    role = core.roles.create_role(name, by=admin)
    for pattern in patterns:
        core.permissions.grant_holder(role.holder, by=admin, pattern=pattern, mode=mode)
    return role


def _came_in(core: Core, token: str | None) -> Principal:
    who = core.identities.authenticate(token or "")
    assert who is not None
    return who


def test_an_agent_has_its_roles_and_its_single_rights(core: Core, admin: Principal) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, _, token = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE, scope="board:a")
    who = _came_in(core, token)
    may = core.permissions
    assert may.mode(who, WIKI) is Mode.FREE
    assert may.mode(who, WRITE, "board:a") is Mode.FREE
    assert may.mode(who, WRITE, "board:b") is None
    # Where two cover the same the strictest wins.
    core.permissions.grant(agent, by=admin, pattern=WIKI, mode=Mode.APPROVE)
    assert may.mode(who, WIKI) is Mode.APPROVE
    # What it is told is what it has.
    told = own_rights.rights(core.permissions, who)["rights"]
    assert len(told) == len(may.effective_grants(who)) == 3
    # The right does not outlive its role's way in.
    [(held, _, _)] = core.roles.live_roles_direct(agent)
    core.roles.end_assignment(held, by=admin)
    assert core.identities.authenticate(token or "") is None
    assert may.effective_grants(who) == []


def test_a_key_without_a_role_and_a_person_have_their_roles_too(
    core: Core, admin: Principal
) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    maker = core.identities.add("person-b", Kind.PERSON)
    for who in (maker, core.identities.add("agent-a", Kind.AGENT)):
        core.permissions.grant(who, by=admin, pattern=READ)
        held = core.roles.assign(role.id, by=admin, principal=who)
        came = _came_in(core, core.identities.issue_token(who.id, "key")[1])
        assert core.permissions.mode(came, WIKI) is Mode.FREE
        assert core.permissions.mode(came, READ) is Mode.FREE
        limit = Restriction(("tasks.*",), None)
        narrow = _came_in(core, core.identities.issue_token(who.id, "less", restriction=limit)[1])
        assert core.permissions.mode(narrow, WIKI) is None
        core.roles.set_role_active(role.id, False, by=admin)
        assert core.permissions.mode(came, WIKI) is None
        core.roles.set_role_active(role.id, True, by=admin)
        core.roles.end_assignment(held.id, by=admin)
        assert core.permissions.mode(came, WIKI) is None


def test_what_came_through_a_role_is_not_handed_on(core: Core, admin: Principal) -> None:
    role = _role(core, admin, "manages", RISKY, WIKI)
    other = core.identities.add("person-b", Kind.PERSON)
    core.roles.assign(role.id, by=admin, principal=other)
    may = core.permissions
    # An action that a person decides still asks for approval when it comes through a role.
    assert may.mode(other, RISKY) is Mode.APPROVE
    assert may.mode(other, WIKI) is Mode.FREE
    assert not may.holds(other, WIKI, None)
    assert may.own_mode(other, WIKI, None) is None
    core.permissions.grant(other, by=admin, pattern=RISKY)
    assert may.mode(other, RISKY) is Mode.FREE


def test_who_is_narrowed_to_a_role_leans_on_nothing_else(core: Core, admin: Principal) -> None:
    role = _role(core, admin, "concierge", WIKI)
    agent, _, token = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    who = _came_in(core, token)
    assert core.permissions.mode(who, WRITE) is Mode.FREE
    with core.store.reading() as conn:
        deciding = as_concierge(conn, who)
    assert deciding is not None
    assert core.permissions.mode(deciding, WIKI) is Mode.FREE
    assert core.permissions.mode(deciding, WRITE) is None


def test_the_change_over_gives_nobody_anything(core: Core, admin: Principal) -> None:
    """Decision 22: a single right or a role that sleeps today stays asleep."""
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, _, token = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    plain = _came_in(core, core.identities.issue_token(agent.id, "plain")[1])
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, pattern=READ)
    core.roles.assign(role.id, by=admin, principal=person)
    as_before(core.store)
    who = _came_in(core, token)
    may = core.permissions
    assert (may.mode(who, WIKI), may.mode(who, WRITE)) == (Mode.FREE, None)
    assert (may.mode(plain, WIKI), may.mode(plain, WRITE)) == (None, Mode.FREE)
    assert (may.mode(person, WIKI), may.mode(person, READ)) == (None, Mode.FREE)
    assert len(own_rights.rights(core.permissions, who)["rights"]) == 1
    # What is given from now on counts, and only that.
    core.permissions.grant(agent, by=admin, pattern=READ)
    assert (may.mode(who, READ), may.mode(who, WRITE)) == (Mode.FREE, None)


def test_a_new_key_needs_the_single_rights_as_well(core: Core, admin: Principal) -> None:
    """Whoever renews a key sees it, and can use everything it acts with."""
    maker = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(maker, by=admin, pattern=WIKI)
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, given, _ = core.roles.connect(role.id, "agent-a", by=maker, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    as_before(core.store)  # one that sleeps gives nothing
    core.roles.check_credential(role.id, by=maker, assignment_id=given.id)
    core.permissions.grant(agent, by=admin, pattern=READ)
    with pytest.raises(RoleError) as refused:
        core.roles.check_credential(role.id, by=maker, assignment_id=given.id)
    assert refused.value.about == {"kind": "agent", "name": "agent-a", "rights": [READ]}


def test_the_concierge_works_within_a_stricter_single_right_too(
    core: Core, admin: Principal
) -> None:
    role = _role(core, admin, "keeps-the-tasks", WRITE)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE, mode=Mode.APPROVE)
    for_whom = core.all_of([(agent.id, role.name)])
    assert for_whom is not None
    assert core.permissions.mode(for_whom, WRITE) is Mode.APPROVE


def _held_back(core: Core, admin: Principal, who: Principal) -> tuple[Role, str]:
    """Free by a single right, and only after an approval through a role."""
    core.permissions.grant(who, by=admin, pattern=WRITE)
    role = _role(core, admin, "holds-back", WRITE, mode=Mode.APPROVE)
    given = core.roles.assign(role.id, by=admin, principal=who)
    assert core.permissions.mode(who, WRITE) is Mode.APPROVE
    return role, given.id


@pytest.mark.parametrize("off", [False, True])
def test_nobody_loosens_themselves_by_ending_a_role(
    core: Core, admin: Principal, off: bool
) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern=RISKY)
    role, given = _held_back(core, admin, other)

    def end(by: Principal) -> None:
        if off:
            core.roles.set_role_active(role.id, False, by=by)
        else:
            core.roles.end_assignment(given, by=by)

    with pytest.raises(RoleError, match="nobody loosens their own grant"):
        end(other)
    # Somebody who may not do it freely does not give that either.
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    with pytest.raises(RoleError, match="do not hold freely"):
        end(third)
    order = Standing("so_1", "p_1", "agent:a", (RISKY,))
    with pytest.raises(RoleError, match="standing order never ends"):
        end(replace(admin, standing=order))
    assert core.permissions.mode(other, WRITE) is Mode.APPROVE
    end(admin)
    assert core.permissions.mode(other, WRITE) is Mode.FREE


def test_a_role_that_holds_nothing_back_is_ended_by_whoever_manages_roles(
    core: Core, admin: Principal
) -> None:
    """Taking access away needs no right of your own."""
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern=WRITE, scope="board:a")
    role = _role(core, admin, "strict", WIKI, mode=Mode.APPROVE)
    core.permissions.grant_holder(
        role.holder, by=admin, pattern=WRITE, scope="board:b", mode=Mode.APPROVE
    )
    # Everywhere, except the one place where the right of their own is.
    core.permissions.grant_holder(
        role.holder, by=admin, pattern=WRITE, mode=Mode.APPROVE, excluded=("board:a",)
    )
    given = core.roles.assign(role.id, by=admin, principal=other)
    assert core.permissions.mode(other, WRITE, "board:a") is Mode.FREE
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    assert core.roles.end_assignment(given.id, by=third)


def test_only_what_is_really_loosened_takes_the_right_to_give_it(
    core: Core, admin: Principal
) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern=WRITE, scope="board:a")
    role = _role(core, admin, "strict", WRITE, WIKI, mode=Mode.APPROVE)
    given = core.roles.assign(role.id, by=admin, principal=other)
    elsewhere, there = (core.identities.add(f"person-{n}", Kind.PERSON) for n in ("c", "d"))
    for one, board in ((elsewhere, "board:b"), (there, "board:a")):
        core.permissions.grant(one, by=admin, pattern=RISKY)
        core.permissions.grant(one, by=admin, pattern=WRITE, scope=board)
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.end_assignment(given.id, by=elsewhere)
    # Not the whole role, which also holds back at places where nothing else gives it.
    assert core.roles.end_assignment(given.id, by=there)


def test_a_second_strict_role_does_not_make_the_first_one_free_to_end(
    core: Core, admin: Principal
) -> None:
    """The second may not count on every way in, so ending the first is still a decision."""
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern=WRITE)
    first, _ = (
        core.roles.assign(
            _role(core, admin, name, WRITE, mode=Mode.APPROVE).id, by=admin, principal=other
        )
        for name in ("strict", "strict-too")
    )
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.end_assignment(first.id, by=third)
    assert core.roles.end_assignment(first.id, by=admin)


def test_an_exception_beside_a_right_of_ones_own_still_holds_it_back(
    core: Core, admin: Principal
) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=admin, pattern=WRITE)
    role = core.roles.create_role("strict", by=admin)
    core.permissions.grant_holder(
        role.holder, by=admin, pattern=WRITE, mode=Mode.APPROVE, excluded=("board:a",)
    )
    given = core.roles.assign(role.id, by=admin, principal=other)
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.end_assignment(given.id, by=third)


def test_a_standing_order_does_not_skip_the_approval_of_its_person(
    core: Core, admin: Principal
) -> None:
    """What a person has through a role and always waits for an approval, no order does."""
    person = core.identities.add("person-b", Kind.PERSON)
    role = _role(core, admin, "manages-roles", RISKY)
    core.roles.assign(role.id, by=admin, principal=person)
    assert core.permissions.mode(person, RISKY) is Mode.APPROVE
    order = Standing("so_1", "p_1", "agent:a", (RISKY,))
    assert core.permissions.mode(replace(person, standing=order), RISKY) is None


def test_acting_in_one_role_is_never_freer_than_the_key_itself(
    core: Core, admin: Principal
) -> None:
    """What another role holds back counts, and what it gives does not come along."""
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, _, token = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    _held_back(core, admin, agent)
    other = _role(core, admin, "asks-first", "docs.page.meta", mode=Mode.APPROVE)
    core.roles.assign(other.id, by=admin, principal=agent)
    may, key = core.permissions, _came_in(core, token)
    assert may.mode(key, WRITE) is Mode.APPROVE
    alone = core.all_of([(agent.id, role.name)])
    assert alone is not None
    assert (may.mode(alone, WRITE), may.mode(alone, WIKI)) == (Mode.APPROVE, Mode.FREE)
    assert may.mode(key, "docs.page.meta") is Mode.APPROVE
    assert may.mode(alone, "docs.page.meta") is None


def test_a_role_that_sleeps_is_ended_by_whoever_manages_roles(core: Core, admin: Principal) -> None:
    """Decision 22: it holds nothing back, so taking it away gives nobody anything."""
    person = core.identities.add("person-b", Kind.PERSON)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.identities.issue_token(agent.id, "plain")
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    role = _role(core, admin, "holds-back", WRITE, mode=Mode.APPROVE)
    given = {}
    for who in (person, agent):
        core.permissions.grant(who, by=admin, pattern=WRITE)
        given[who.id] = core.roles.assign(role.id, by=admin, principal=who).id
    as_before(core.store)
    assert core.permissions.mode(person, WRITE) is Mode.FREE
    assert core.roles.end_assignment(given[person.id], by=third)
    # A key made for that role still acts with it: then it does hold something back.
    core.identities.issue_token(agent.id, "in-the-role", assignment=given[agent.id])
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.end_assignment(given[agent.id], by=third)
    [_, key] = core.identities.tokens(agent.id)
    core.identities.revoke_token(str(key["id"]))
    assert core.roles.end_assignment(given[agent.id], by=third)


def test_what_sleeps_counts_after_a_yes_of_who_may_give_it(core: Core, admin: Principal) -> None:
    """Decision 22: checked as giving it now."""
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, _, token = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    grant = core.permissions.grant(agent, by=admin, pattern=WRITE, scope="board:a")
    person = core.identities.add("person-b", Kind.PERSON)
    given = core.roles.assign(role.id, by=admin, principal=person)
    as_before(core.store)
    who = _came_in(core, token)
    third = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(third, by=admin, pattern=RISKY)
    with pytest.raises(GrantError, match="do not hold"):
        core.permissions.count(grant.id, by=third)
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.count(given.id, by=third)
    with pytest.raises(GrantError, match="themselves"):
        core.permissions.count(grant.id, by=agent)
    order = Standing("so_1", agent.id, "agent:agent-a", ("core.grant.manage", RISKY))
    with pytest.raises(GrantError, match="its own agent"):
        core.permissions.count(grant.id, by=replace(admin, standing=order))
    assert core.permissions.mode(who, WRITE, "board:a") is None
    assert core.permissions.mode(person, WIKI) is None
    assert core.permissions.count(grant.id, by=admin)
    assert core.roles.count(given.id, by=admin)
    assert core.permissions.mode(who, WRITE, "board:a") is Mode.FREE
    assert core.permissions.mode(person, WIKI) is Mode.FREE
    core.roles.end_assignment(given.id, by=admin)
    assert not core.roles.count(given.id, by=admin)
    assert not core.permissions.count("g_unknown", by=admin)


def test_a_risky_right_that_sleeps_stays_asleep_beside_a_secret_address(
    core: Core, admin: Principal
) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    grant = core.permissions.grant(agent, by=admin, pattern=RISKY)
    risky = _role(core, admin, "does-risky-things", RISKY)
    given = core.roles.assign(risky.id, by=admin, principal=agent)
    as_before(core.store)
    with core.store.transaction() as conn:  # an address from before the two were kept apart
        conn.execute("UPDATE token SET via = 'url' WHERE principal = ?", (agent.id,))
    with pytest.raises(GrantError, match="secret address"):
        core.permissions.count(grant.id, by=admin)
    with pytest.raises(GrantError, match="secret address"):
        core.roles.count(given.id, by=admin)
