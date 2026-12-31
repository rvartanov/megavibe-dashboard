"""Until when a role and a single right last (ADR 0028 part F). Synthetic names."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core import moves
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import GrantError, Holder, Mode
from mvd.core.roles import Role, RoleError

MVD = "https://mvd.example.test"
API = "/api/core"
ORIGIN = {"Origin": MVD}
READ, WRITE, WIKI = "tasks.task.read", "tasks.task.create", "docs.page.write"
RISKY = "core.role.manage"


def _in(**ahead: float) -> str:
    return (datetime.now(UTC) + timedelta(**ahead)).isoformat()


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for pattern in (RISKY, "core.grant.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return who


@pytest.fixture
def agent(core: Core) -> Principal:
    return core.identities.add("agent-a", Kind.AGENT)


def _role(core: Core, admin: Principal, name: str, pattern: str, mode: Mode = Mode.FREE) -> Role:
    role = core.roles.create_role(name, by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=pattern, mode=mode)
    return role


def _past(core: Core, table: str, which: str) -> None:
    """As if its end has come."""
    with core.store.transaction() as conn:
        conn.execute(f"UPDATE {table} SET ends_at = ? WHERE id = ?", (_in(minutes=-1), which))


def test_what_ended_gives_nothing_and_can_be_extended(
    core: Core, admin: Principal, agent: Principal
) -> None:
    may = core.permissions
    grant = may.grant(agent, by=admin, pattern=WRITE, ends_at=_in(hours=1), note=" for the move ")
    assert may.allowed(agent, WRITE)
    assert [g.note for g in may.grants(agent)] == ["for the move"]
    _past(core, "grant_entry", grant.id)
    assert not may.allowed(agent, WRITE)
    assert may.grants(agent) == []
    assert [g.id for g in may.grants_of(agent.id, ended=True)] == [grant.id]
    assert not may.count(grant.id, by=admin)
    assert may.set_end(grant.id, _in(days=1), by=admin)
    assert may.allowed(agent, WRITE)
    assert may.set_end(grant.id, None, by=admin)
    assert [g.ends_at for g in may.grants(agent)] == [None]
    assert may.set_end("g_unknown", None, by=admin) is None


def test_a_role_that_ended_can_be_extended_until_somebody_takes_it_away(
    core: Core, admin: Principal, agent: Principal
) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    soon = datetime.now(UTC) + timedelta(hours=1)
    given = core.roles.assign(role.id, by=admin, principal=agent, ends_at=soon)
    assert core.roles.expired(agent) == []
    _past(core, "assignment", given.id)
    assert not core.permissions.allowed(agent, WIKI)
    assert [a.id for a, _ in core.roles.expired(agent)] == [given.id]
    assert core.roles.set_end(given.id, None, by=admin)
    assert core.permissions.allowed(agent, WIKI)
    assert core.roles.expired(agent) == []
    assert core.roles.end_assignment(given.id, by=admin)
    assert core.roles.set_end(given.id, None, by=admin) is None
    assert not core.permissions.allowed(agent, WIKI)


def test_an_end_is_in_the_future(core: Core, admin: Principal, agent: Principal) -> None:
    for wrong in (_in(minutes=-1), "2030-01-01T00:00:00"):
        with pytest.raises(GrantError, match="future time"):
            core.permissions.grant(agent, by=admin, pattern=WRITE, ends_at=wrong)
    with pytest.raises(GrantError, match="note"):
        core.permissions.grant(agent, by=admin, pattern=WRITE, note="x" * 201)


def test_nobody_gives_for_longer_than_they_hold_it(
    core: Core, admin: Principal, agent: Principal
) -> None:
    helper = core.identities.add("person-b", Kind.PERSON)
    may = core.permissions
    may.grant(helper, by=admin, pattern=WRITE, ends_at=_in(days=10))
    for longer in (None, _in(days=11)):
        with pytest.raises(GrantError, match="for longer"):
            may.grant(agent, by=helper, pattern=WRITE, ends_at=longer)
    grant = may.grant(agent, by=helper, pattern=WRITE, ends_at=_in(days=9))
    with pytest.raises(GrantError, match="for longer"):
        may.set_end(grant.id, _in(days=11), by=helper)
    # A role goes on for whoever has it, so its rights are given without an end.
    role = _role(core, admin, "makes-tasks", WRITE)
    with pytest.raises(GrantError, match="for longer"):
        may.grant_holder(Holder("role", role.id), by=helper, pattern=WRITE)
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.assign(role.id, by=helper, principal=agent)
    soon = datetime.now(UTC) + timedelta(days=9)
    given = core.roles.assign(role.id, by=helper, principal=agent, ends_at=soon)
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.set_end(given.id, None, by=helper)
    # Sooner is no gift.
    assert core.roles.set_end(given.id, datetime.now(UTC) + timedelta(days=1), by=helper)
    # A right that ends itself is needed only until then.
    assert may.holds_all(helper, [g for g in may.grants(agent) if g.ends_at])


def test_nobody_changes_their_own_end(core: Core, admin: Principal) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=other, bootstrap=True, role="admin")
    first = next(g for g in core.permissions.grants(admin) if g.role == "admin")
    with pytest.raises(GrantError, match="themselves"):
        core.permissions.set_end(first.id, None, by=admin)
    with pytest.raises(GrantError, match="first administrator"):
        core.permissions.set_end(first.id, _in(days=1), by=other)
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    given = core.roles.assign(role.id, by=admin, principal=other)
    with pytest.raises(RoleError, match="themselves"):
        core.roles.set_end(given.id, datetime.now(UTC) + timedelta(days=1), by=other)


def test_an_end_never_leaves_something_freer(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """Decision 32, for every way in which it could come about."""
    may, day, week = core.permissions, _in(days=1), _in(days=7)
    free = may.grant(agent, by=admin, pattern="tasks.*", ends_at=week)
    with pytest.raises(GrantError, match="freer right"):
        may.grant(agent, by=admin, pattern=WRITE, mode="approve", ends_at=day)
    strict = may.grant(agent, by=admin, pattern=WRITE, mode="approve", ends_at=week)
    with pytest.raises(GrantError, match="freer right"):
        may.set_end(strict.id, day, by=admin)
    with pytest.raises(GrantError, match="freer right"):
        may.set_end(free.id, None, by=admin)
    # Sooner while it holds nothing back; then it can no longer start to.
    may.set_mode(strict.id, "free", by=admin)
    may.set_end(strict.id, day, by=admin)
    with pytest.raises(GrantError, match="freer right"):
        may.set_mode(strict.id, "approve", by=admin)
    may.set_end(strict.id, week, by=admin)
    role = _role(core, admin, "makes-tasks", WRITE)
    may.set_mode(strict.id, "approve", by=admin)
    with pytest.raises(GrantError, match="freer right"):
        core.roles.assign(role.id, by=admin, principal=agent)
    # Reading is never held back, and another place is something else.
    core.roles.assign(_role(core, admin, "reads-tasks", READ).id, by=admin, principal=agent)
    may.grant(agent, by=admin, pattern=WIKI)


def test_a_role_that_holds_back_ends_no_sooner_than_what_it_holds_back(
    core: Core, admin: Principal, agent: Principal
) -> None:
    role = _role(core, admin, "asks-first", WRITE, Mode.APPROVE)
    given = core.roles.assign(role.id, by=admin, principal=agent)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    soon = datetime.now(UTC) + timedelta(days=1)
    with pytest.raises(GrantError, match="freer right"):
        core.roles.set_end(given.id, soon, by=admin)
    other = _role(core, admin, "does-more", WIKI)
    core.roles.assign(other.id, by=admin, principal=agent, ends_at=soon)
    core.permissions.grant(agent, by=admin, pattern=WIKI)
    # A right that is added to a role counts for everybody who has it until an end.
    with pytest.raises(GrantError, match="freer right"):
        core.permissions.grant_holder(other.holder, by=admin, pattern=WIKI, mode="approve")


def test_a_move_carries_the_end_along(core: Core, admin: Principal, agent: Principal) -> None:
    may, last = core.permissions, _in(days=5)
    old, new = "vault:demo/%2F00000000000000aa", "vault:shared/%2F00000000000000bb"
    read = "security.secret.read"
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=read)
    may.grant(agent, by=admin, pattern=read, scope="vault:demo", ends_at=_in(days=1))
    may.grant(agent, by=admin, pattern=read, scope="vault:demo", ends_at=last)
    moves.carry(may, old, new, [read], by="person:person-a")
    [there] = [g for g in may.grants(agent) if g.scope == new]
    assert there.ends_at is not None
    assert datetime.fromisoformat(there.ends_at) == datetime.fromisoformat(last).replace(
        microsecond=0
    )


@pytest.mark.parametrize("mode", [Mode.FREE, Mode.APPROVE])
def test_a_move_to_where_it_ends_sooner_takes_no_time_away(
    core: Core, admin: Principal, agent: Principal, mode: Mode
) -> None:
    may = core.permissions
    old, new = "vault:demo/%2F00000000000000aa", "vault:shared/%2F00000000000000bb"
    write = "security.secret.write"
    may.grant(admin, by=admin, bootstrap=True, pattern=write)
    may.grant(agent, by=admin, pattern=write, scope="vault:demo", mode=mode)
    may.grant(agent, by=admin, pattern=write, scope="vault:shared", mode=mode, ends_at=_in(days=1))
    moves.carry(may, old, new, [write], by="person:person-a")
    [there] = [g for g in may.grants(agent) if g.scope == new]
    assert (there.mode, there.ends_at) == (mode, None)
    # And back at a place where it goes on as long, nothing is added.
    moves.carry(may, new, old, [write], by="person:person-a")
    count = len(may.grants(agent))
    moves.carry(may, old, "vault:demo/%2F00000000000000cc", [write], by="person:person-a")
    assert len(may.grants(agent)) == count


def test_whoever_connected_an_agent_extends_its_only_role_after_its_end(
    core: Core, admin: Principal
) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    made, given, _ = core.roles.connect(role.id, "agent-b", by=admin, days=5)
    assert core.identities.created_by(made.id) == admin.id
    _past(core, "assignment", given.id)
    assert core.roles.set_end(given.id, None, by=admin)
    assert core.permissions.allowed(made, WIKI)
    # What somebody took away stays away, also with an older role that ended by itself.
    other = _role(core, admin, "does-tasks", WRITE)
    assert core.roles.assign(other.id, by=admin, principal=made)
    _past(core, "assignment", given.id)
    [task] = [a for a, r in core.roles.live_roles(made) if r.id == other.id]
    assert core.roles.end_assignment(task.id, by=admin)
    with pytest.raises(RoleError, match="they created"):
        core.roles.assign(other.id, by=admin, principal=made)
    core.roles.set_role_active(role.id, False, by=admin)
    with pytest.raises(RoleError, match="they created"):
        core.roles.set_end(given.id, None, by=admin)
    # An agent that never had anything stays out of reach for who made it.
    bare = core.identities.add("agent-c", Kind.AGENT, created_by=admin.id)
    with pytest.raises(RoleError, match="they created"):
        core.roles.assign(other.id, by=admin, principal=bare)


@pytest.mark.parametrize("mode", [Mode.FREE, Mode.APPROVE])
def test_a_move_tells_who_would_have_it_after_an_end(
    core: Core, admin: Principal, agent: Principal, mode: Mode
) -> None:
    may, last = core.permissions, _in(days=2)
    old, new = "vault:demo/%2F00000000000000aa", "vault:shared/%2F00000000000000bb"
    write = "security.secret.write"
    may.grant(admin, by=admin, bootstrap=True, pattern=write)
    may.grant(agent, by=admin, pattern=write, scope="vault:demo", mode=mode, ends_at=last)
    may.grant(agent, by=admin, pattern=write, scope="vault:shared")
    who = f"principal:{agent.id}"
    with pytest.raises(moves.Widens) as stopped:
        moves.carry(may, old, new, [write], by="person:person-a")
    assert stopped.value.changes == (moves.Change(who, write, None, Mode.FREE),)
    # Kept out, it has there what it had, until the same moment.
    done = moves.carry(may, old, new, [write], by="person:person-a", keep_out=True)
    assert (done.changes, len(done.kept_out)) == ((), 1)
    assert may.mode(agent, write, new) is mode
    [there] = [g for g in may.grants(agent) if g.scope == new]
    assert (there.mode, there.ends_at is None) == (mode, False)
    _past(core, "grant_entry", there.id)
    assert may.mode(agent, write, new) is None


def test_the_page_sets_an_end(core: Core, admin: Principal, agent: Principal) -> None:
    role = _role(core, admin, "keeps-the-wiki", WIKI)
    client = TestClient(create_app(core), base_url=MVD)
    key = core.identities.issue_token(admin.id, "own")[1]
    assert client.post(f"{API}/session", json={"token": key}, headers=ORIGIN).status_code == 200
    make_strong(core, client)
    at = f"{API}/principals/{agent.id}"
    body = {"pattern": WRITE, "days": 1, "note": "for a day"}
    made = client.post(f"{at}/grants", json=body, headers=ORIGIN)
    assert made.status_code == 201, made.text
    given = client.post(
        f"{API}/estate/roles/{role.id}/assignments",
        json={"principal": agent.id, "hours": 1},
        headers=ORIGIN,
    )
    assert given.status_code == 201, given.text
    assert given.json()["ends_at"] is not None
    _past(core, "grant_entry", made.json()["id"])
    _past(core, "assignment", given.json()["id"])
    [shown] = client.get(f"{at}/grants").json()
    assert (shown["ended"], shown["note"]) == (True, "for a day")
    seen = client.get(at).json()
    assert seen["roles"] == []
    assert [r["assignment"] for r in seen["expired_roles"]] == [given.json()["id"]]
    for what in (f"grants/{made.json()['id']}", f"estate/assignments/{given.json()['id']}"):
        two = client.put(f"{API}/{what}/end", json={"days": 1, "hours": 1}, headers=ORIGIN)
        assert two.status_code == 422
        by_key = {"Authorization": f"Bearer {key}"}
        other = TestClient(client.app, base_url=MVD)
        assert other.put(f"{API}/{what}/end", json={}, headers=by_key).status_code == 403
        assert client.put(f"{API}/{what}/end", json={}, headers=ORIGIN).json() == {"ends_at": None}
    assert core.permissions.allowed(agent, WRITE)
    assert core.permissions.allowed(agent, WIKI)
    assert client.put(f"{API}/grants/g_unknown/end", json={}, headers=ORIGIN).status_code == 404
