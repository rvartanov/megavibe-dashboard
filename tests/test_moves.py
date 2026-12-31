"""Moving an object to another scope keeps who reaches it (ADR 0012 decision 5)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from older import as_before

from mvd.app import build_core
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.moves import Widens, carry, forget, reach
from mvd.core.permissions import MAX_EXCLUDED, GrantError, Mode

LIST, READ, WRITE = "security.folder.read", "security.secret.read", "security.secret.write"
ACTIONS = (LIST, READ, WRITE)
OLD, NEW = "vault:demo/%2F00000000000000aa", "vault:shared/%2F00000000000000bb"
OTHER = "vault:shared/%2F00000000000000cc"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    built.identities.add("boss", Kind.PERSON)
    yield built
    built.store.close()


def boss(core: Core) -> Principal:
    found = core.identities.by_name("boss")
    assert found is not None
    return found


def agent(core: Core, name: str, *grants: tuple[str, str | None, str]) -> Principal:
    who = core.identities.add(name, Kind.AGENT)
    for pattern, scope, mode in grants:
        core.permissions.grant(
            who, by=boss(core), pattern=pattern, scope=scope, mode=mode, bootstrap=True
        )
    return who


def modes(core: Core, who: Principal, scope: str) -> list[Mode | None]:
    return [core.permissions.mode(who, a, scope) for a in ACTIONS]


def test_whoever_reached_it_keeps_exactly_that_and_no_more(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo", "free"), (WRITE, "vault:demo", "approve"))
    done = carry(core.permissions, OLD, NEW, ACTIONS, by="person:boss")
    assert modes(core, a, NEW) == [None, Mode.FREE, Mode.APPROVE]
    assert modes(core, a, OTHER) == [None, None, None]  # not the folder around it
    assert (done.kept, done.kept_out, done.changes) == (2, (), ())


def test_a_right_on_the_object_itself_goes_along(core: Core) -> None:
    a = agent(core, "agent-a", (READ, OLD, "report"))
    carry(core.permissions, OLD, NEW, ACTIONS, by="person:boss")
    (grant,) = core.permissions.grants(a)
    assert (grant.scope, grant.mode) == (NEW, Mode.REPORT)
    assert modes(core, a, OLD) == [None, None, None]


def test_who_would_gain_it_stops_the_move(core: Core) -> None:
    b = agent(core, "agent-b", (READ, "vault:shared", "free"))
    with pytest.raises(Widens) as stopped:
        carry(core.permissions, OLD, NEW, ACTIONS, by="person:boss")
    (change,) = stopped.value.changes
    assert (change.holder, change.action, change.before) == (f"principal:{b.id}", READ, None)
    # Accepting someone else does not cover it; naming it does.
    with pytest.raises(Widens):
        carry(core.permissions, OLD, NEW, ACTIONS, by="x", accept={"principal:p_other"})
    done = carry(core.permissions, OLD, NEW, ACTIONS, by="x", accept={change.holder})
    assert len(done.changes) == 1


def test_a_refused_move_changes_nothing(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo", "free"))
    agent(core, "agent-b", (READ, "vault:shared", "free"))
    with pytest.raises(Widens):
        carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    assert len(core.permissions.grants(a)) == 1


def test_keeping_out_is_an_exception_for_the_object_only(core: Core) -> None:
    b = agent(core, "agent-b", (READ, "vault:shared", "free"))
    carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=True)
    assert modes(core, b, NEW) == [None, None, None]
    assert modes(core, b, OTHER) == [None, Mode.FREE, None]


def test_keeping_out_leaves_what_the_same_grant_gave_before(core: Core) -> None:
    # The pattern gives names everywhere in the new place, and this agent saw the name before.
    b = agent(core, "agent-b", (LIST, "vault:demo", "free"), ("security.*", "vault:shared", "free"))
    c = agent(core, "agent-c", ("security.*", "vault:shared", "free"))
    carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=True)
    assert modes(core, b, NEW) == [Mode.FREE, None, None]
    assert modes(core, c, NEW) == [None, None, None]


def test_an_exception_at_the_old_place_still_holds(core: Core) -> None:
    c = core.identities.add("agent-c", Kind.AGENT)
    core.permissions.grant(
        c, by=boss(core), pattern=READ, scope=None, excluded=["vault:demo"], bootstrap=True
    )
    with pytest.raises(Widens):
        carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=True)
    assert modes(core, c, NEW) == [None, None, None]
    assert modes(core, c, OTHER)[1] is Mode.FREE


def test_a_looser_place_keeps_the_stricter_mode_and_a_stricter_one_is_told(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo", "approve"), (READ, "vault:shared", "free"))
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    assert modes(core, a, NEW)[1] is Mode.APPROVE
    b = agent(core, "agent-b", (READ, "vault:shared", "free"), (READ, "vault:infra", "approve"))
    with pytest.raises(Widens) as stopped:
        carry(core.permissions, OTHER, "vault:infra/%2F00000000000000dd", ACTIONS, by="x")
    told = [c for c in stopped.value.changes if c.holder == f"principal:{b.id}"]
    assert [(c.before, c.after) for c in told] == [(Mode.FREE, Mode.APPROVE)]


def test_roles_and_groups_are_carried_too(core: Core) -> None:
    core.permissions.grant(boss(core), by=boss(core), pattern=READ, bootstrap=True)
    core.permissions.grant(boss(core), by=boss(core), pattern=LIST, bootstrap=True)
    maker = agent(core, "maker")
    role = core.roles.create_role("concierge", by=maker)
    group = core.roles.create_group("helpers", by=maker)
    core.permissions.grant_holder(role.holder, by=boss(core), pattern=READ, scope="vault:demo")
    core.permissions.grant_holder(group.holder, by=boss(core), pattern=LIST, scope="vault:demo")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    found = reach(core.permissions, NEW, ACTIONS)
    assert found[f"role:{role.id}"] == {READ: Mode.FREE}
    assert found[f"group:{group.id}"] == {LIST: Mode.FREE}


def _limited(core: Core, who: Principal, scope: str) -> tuple[str, str]:
    return core.identities.issue_token(who.id, "t", restriction=Restriction((READ,), scope))


def test_a_token_limited_to_the_old_place_keeps_it(core: Core) -> None:
    a = agent(core, "agent-a", (READ, None, "free"))
    _, token = _limited(core, a, "vault:demo")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    who = core.identities.authenticate(token)
    assert who is not None
    assert who.restriction is not None
    assert who.restriction.also == (NEW,)
    assert core.permissions.allowed(who, READ, NEW)
    assert not core.permissions.allowed(who, READ, OTHER)
    # Moving it once more leaves no old place behind.
    carry(core.permissions, NEW, "vault:infra/%2F00000000000000dd", ACTIONS, by="x")
    who = core.identities.authenticate(token)
    assert who is not None
    assert who.restriction is not None
    assert who.restriction.also == ("vault:infra/%2F00000000000000dd",)


@pytest.mark.parametrize("disabled", [False, True])
def test_a_token_limited_to_the_new_place_would_gain_it(core: Core, disabled: bool) -> None:
    a = agent(core, "agent-a", (READ, None, "free"))
    token_id, _ = _limited(core, a, "vault:shared")
    if disabled:
        core.identities.set_active(a.id, False)
    for keep_out in (False, True):
        with pytest.raises(Widens) as stopped:
            carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=keep_out)
        assert {c.holder for c in stopped.value.changes} == {f"token:{token_id}"}
    carry(core.permissions, OLD, NEW, ACTIONS, by="x", accept={f"token:{token_id}"})


def _with_a_role(core: Core, who: Principal) -> Principal:
    role = core.roles.create_role("does-nothing", by=boss(core))
    held = core.roles.assign(role.id, by=boss(core), principal=who)
    _, key = core.identities.issue_token(who.id, "key", assignment=held.id)
    found = core.identities.authenticate(key)
    assert found is not None
    return found


@pytest.mark.parametrize("keep_out", [False, True])
def test_a_right_that_sleeps_stays_asleep(core: Core, keep_out: bool) -> None:
    """From before rights added up it does not count for a key with a role (ADR 0028)."""
    a = agent(core, "agent-a", (READ, "vault:demo", "free"))
    as_before(core.store)
    acting = _with_a_role(core, a)
    if keep_out:
        core.permissions.grant(a, by=boss(core), pattern=READ, scope="vault:shared", bootstrap=True)
        # At the new place one that counts would reach it: the key with the role gains.
        with pytest.raises(Widens):
            carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=keep_out)
    assert modes(core, a, NEW)[1] is Mode.FREE
    assert modes(core, acting, NEW) == [None, None, None]


def test_a_right_that_counts_keeps_counting(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:shared", "free"))
    as_before(core.store)
    core.permissions.grant(a, by=boss(core), pattern=READ, scope="vault:demo", bootstrap=True)
    acting = _with_a_role(core, a)
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    assert modes(core, acting, NEW)[1] is Mode.FREE
    assert modes(core, acting, OTHER)[1] is None


def test_a_key_with_a_role_that_gains_is_told_as_that(core: Core) -> None:
    """Without a role only the mode changes; for the key with one the object is new."""
    a = agent(core, "agent-a", (READ, "vault:demo", "free"))
    as_before(core.store)
    core.permissions.grant(
        a, by=boss(core), pattern=READ, scope="vault:shared", mode=Mode.APPROVE, bootstrap=True
    )
    with pytest.raises(Widens) as stopped:
        carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    [change] = [c for c in stopped.value.changes if c.action == READ]
    assert (change.holder, change.before, change.after) == (f"principal:{a.id}", None, Mode.APPROVE)


def test_too_many_exceptions_stop_the_move(core: Core) -> None:
    b = core.identities.add("agent-b", Kind.AGENT)
    cut = [f"vault:shared/{n}" for n in range(MAX_EXCLUDED)]
    core.permissions.grant(
        b, by=boss(core), pattern=READ, scope="vault:shared", excluded=cut, bootstrap=True
    )
    with pytest.raises(GrantError):
        carry(core.permissions, OLD, NEW, ACTIONS, by="x", keep_out=True)


def test_a_token_moved_there_and_back_keeps_nothing_of_the_place_between(core: Core) -> None:
    a = agent(core, "agent-a", (READ, None, "free"))
    _, token = _limited(core, a, "vault:demo")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    carry(core.permissions, NEW, OLD, ACTIONS, by="x")
    who = core.identities.authenticate(token)
    assert who is not None
    assert core.permissions.allowed(who, READ, OLD)
    assert not core.permissions.allowed(who, READ, NEW)


def test_a_token_that_gains_with_its_owner_is_told_too(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:shared", "free"))
    token_id, _ = _limited(core, a, "vault:demo")
    with pytest.raises(Widens) as stopped:
        carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    assert {c.holder for c in stopped.value.changes} == {f"principal:{a.id}", f"token:{token_id}"}


def test_an_object_that_left_leaves_nothing_for_what_comes_there(core: Core) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo", "free"), (READ, "vault:shared", "free"))
    b = agent(core, "agent-b", (READ, "vault:shared", "free"), (READ, None, "free"))
    _, token = _limited(core, b, "vault:demo")
    carry(core.permissions, OLD, NEW, ACTIONS, by="x")
    c = agent(core, "agent-c", (READ, "vault:shared", "free"), (WRITE, NEW, "free"))
    core.permissions.grant(
        c, by=boss(core), pattern=WRITE, scope="vault:shared", excluded=[NEW], bootstrap=True
    )
    forget(core.permissions, NEW)
    assert modes(core, a, NEW) == [None, Mode.FREE, None]  # by the folder, as anything there
    assert modes(core, c, NEW) == [None, Mode.FREE, Mode.FREE]
    who = core.identities.authenticate(token)
    assert who is not None
    assert not core.permissions.allowed(who, READ, NEW)
