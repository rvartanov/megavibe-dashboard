"""What stops after days without use, and the one notice beforehand (ADR 0028 part F).
Synthetic names."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong
from test_oauth import _connected, documents, fake_fetch  # noqa: F401 (a fixture)

from mvd.app import build_core, create_app
from mvd.core import moves
from mvd.core.context import Core, Forbidden
from mvd.core.ending import soon
from mvd.core.ends import End, KeyEnd
from mvd.core.identity import IdentityError, Kind, Principal
from mvd.core.permissions import Grant, GrantError, Mode
from mvd.core.roles import RoleError
from mvd.system.watch import watch

MVD = "https://mvd.example.test"
API = "/api/core"
ORIGIN = {"Origin": MVD}
READ, WRITE, WIKI = "tasks.task.read", "tasks.task.create", "docs.page.write"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], oauth_fetch=fake_fetch)
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        yield c


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for pattern in ("core.role.manage", "core.grant.manage", "core.token.issue"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return who


@pytest.fixture
def agent(core: Core) -> Principal:
    maker = core.identities.add("person-m", Kind.PERSON)
    return core.identities.add("agent-a", Kind.AGENT, created_by=maker.id)


def _right(core: Core, admin: Principal, agent: Principal, days: int, **more: Any) -> Grant:
    made = core.permissions.grant(agent, by=admin, **{"pattern": READ, **more})
    return core.permissions.stop_unused(made, days)


def _end(core: Core, which: str) -> datetime | None:
    column = {"t": ("token", "expires_at"), "a": ("assignment", "ends_at")}
    column |= {"o": ("oauth_grant", "expires_at"), "g": ("grant_entry", "ends_at")}
    table, name = column[which[0]]
    with core.store.reading() as conn:
        row = conn.execute(f"SELECT {name} FROM {table} WHERE id = ?", (which,)).fetchone()
    return datetime.fromisoformat(row[0]) if row[0] is not None else None


def _left(core: Core, which: str) -> int:
    """In how many whole days it stops."""
    end = _end(core, which)
    assert end is not None
    return round((end - datetime.now(UTC)) / timedelta(days=1))


def _wait(core: Core, which: str, days: float) -> None:
    """As if nobody used it for so long."""
    end = _end(core, which)
    assert end is not None
    table, name = {"t": ("token", "expires_at"), "a": ("assignment", "ends_at")}.get(
        which[0], ("grant_entry", "ends_at")
    )
    with core.store.transaction() as conn:
        conn.execute(
            f"UPDATE {table} SET {name} = ? WHERE id = ?",
            ((end - timedelta(days=days)).isoformat(timespec="seconds"), which),
        )


def _do(core: Core, who: Principal, action: str = READ) -> None:
    core.perform(who, action, lambda: None)


def test_a_right_goes_on_while_it_is_used(core: Core, admin: Principal, agent: Principal) -> None:
    right = _right(core, admin, agent, 30)
    assert _left(core, right.id) == 30
    _wait(core, right.id, 20)
    _do(core, agent)
    assert _left(core, right.id) == 30
    _wait(core, right.id, 31)
    with pytest.raises(Forbidden):
        _do(core, agent)
    assert _left(core, right.id) == -1  # asking is no use, and nothing comes back by itself


def test_only_what_an_action_needed_goes_on(core: Core, admin: Principal, agent: Principal) -> None:
    read, wiki = _right(core, admin, agent, 30), _right(core, admin, agent, 30, pattern=WIKI)
    role = core.roles.create_role("reads", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    given = core.roles.assign(role.id, by=admin, principal=agent, unused_days=10)
    for which in (read.id, wiki.id, given.id):
        _wait(core, which, 5)
    _do(core, agent)
    # Both the right and the role gave it, so it counts for each.
    assert [_left(core, x) for x in (read.id, given.id, wiki.id)] == [30, 10, 25]

    def fails() -> None:
        raise RuntimeError

    with pytest.raises(RuntimeError):
        core.perform(agent, WIKI, fails)
    assert _left(core, wiki.id) == 25


def test_a_key_goes_on_by_what_is_done_with_it(
    core: Core, admin: Principal, agent: Principal
) -> None:
    core.permissions.grant(agent, by=admin, pattern=READ)
    used, token = core.identities.issue_token(agent.id, "one", End(unused_days=30))
    other, _ = core.identities.issue_token(agent.id, "two", End(unused_days=30))
    for which in (used, other):
        _wait(core, which, 12)
    who = core.identities.authenticate(token)
    assert who is not None
    assert _left(core, used) == 18  # signing in is no use
    _do(core, who)
    assert (_left(core, used), _left(core, other)) == (30, 18)


def test_use_never_moves_the_end_a_person_chose(
    core: Core, admin: Principal, agent: Principal
) -> None:
    last = (datetime.now(UTC) + timedelta(days=12)).isoformat()
    right = _right(core, admin, agent, 10, ends_at=last)
    assert _left(core, right.id) == 10
    _wait(core, right.id, 5)
    _do(core, agent)
    assert _left(core, right.id) == 10
    sooner = (datetime.now(UTC) + timedelta(days=4)).isoformat()
    assert core.permissions.set_end(right.id, sooner, by=admin, unused_days=10)
    _do(core, agent)
    assert _left(core, right.id) == 4


def test_a_replaced_key_is_not_kept_alive_by_use(
    core: Core, admin: Principal, agent: Principal
) -> None:
    core.permissions.grant(agent, by=admin, pattern=READ)
    old, token = core.identities.issue_token(agent.id, "one", End(unused_days=30))
    who = core.identities.authenticate(token)
    assert who is not None
    new, _, _ = core.identities.rotate_token(old, grace=timedelta(hours=1), without_role=True)
    _wait(core, new, 5)
    _do(core, who)
    assert (_left(core, old), _left(core, new)) == (0, 25)
    # The new one goes on by the same rule.
    assert core.identities.unused(agent.id)[new].days == 30
    newest, _, _ = core.identities.rotate_token(
        new, days=End(days=5), grace=timedelta(hours=1), without_role=True
    )
    assert core.identities.unused(agent.id) == {}
    assert _left(core, newest) == 5


def test_longer_is_only_for_who_could_give_it_now(
    core: Core, admin: Principal, agent: Principal
) -> None:
    right = _right(core, admin, agent, 30, pattern="docs.page.read")
    other = core.identities.add("person-b", Kind.PERSON)
    for pattern in ("core.grant.manage", "core.role.manage"):
        core.permissions.grant(other, by=other, bootstrap=True, pattern=pattern)
    may = core.permissions
    _wait(core, right.id, 10)
    # Also the same days again would let it go on for longer.
    for days in (30, 60, None):
        with pytest.raises(GrantError, match="hold"):
            may.set_end(right.id, None, by=other, unused_days=days)
    assert _left(core, right.id) == 20
    assert may.set_end(right.id, None, by=other, unused_days=7)
    assert _left(core, right.id) == 7
    assert may.set_end(right.id, None, by=admin)
    assert _end(core, right.id) is None


def test_what_holds_back_does_not_stop_while_something_freer_stays(
    core: Core, admin: Principal, agent: Principal
) -> None:
    may = core.permissions
    strict = may.grant(agent, by=admin, pattern=WRITE, mode=Mode.APPROVE)
    free = may.grant(agent, by=admin, pattern=WRITE)
    with pytest.raises(GrantError):
        may.stop_unused(strict, 30)
    # Nor when the freer one stops without use as well: it may be used.
    may.stop_unused(free, 30)
    with pytest.raises(GrantError):
        may.set_end(strict.id, None, by=admin, unused_days=60)
    until = (datetime.now(UTC) + timedelta(days=5)).isoformat()
    assert may.set_end(free.id, until, by=admin)
    assert may.set_end(strict.id, None, by=admin, unused_days=60)


def test_nothing_of_a_machine_stops_for_not_being_used(core: Core, admin: Principal) -> None:
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    role = core.roles.create_role("reads", by=admin)
    given = core.roles.assign(role.id, by=admin, principal=machine)
    right = core.permissions.grant(machine, by=admin, pattern=READ)
    with pytest.raises(GrantError, match="machine"):
        core.permissions.set_end(right.id, None, by=admin, unused_days=30)
    with pytest.raises(RoleError, match="machine"):
        core.roles.set_end(given.id, None, by=admin, unused_days=30)
    with pytest.raises(IdentityError, match="machine"):
        core.identities.issue_token(machine.id, "m", End(unused_days=30))


def test_nothing_of_mvd_itself_stops_for_not_being_used(core: Core, admin: Principal) -> None:
    """MVD's own agent: nobody made it, and it never had a way in."""
    own = core.identities.add("agent-own", Kind.AGENT)
    role = core.roles.create_role("role-a", by=admin)
    given = core.roles.assign(role.id, by=admin, principal=own)
    with pytest.raises(RoleError, match="MVD itself"):
        core.roles.set_end(given.id, None, by=admin, unused_days=7)
    with pytest.raises(GrantError, match="MVD itself"):
        _right(core, admin, own, 7)


def test_a_right_that_is_taken_away_leaves_no_rule(
    core: Core, admin: Principal, agent: Principal
) -> None:
    right = _right(core, admin, agent, 7)
    assert core.permissions.revoke(right.id, by=admin)
    with core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM idle").fetchone()[0] == 0


def test_a_use_does_not_look_like_a_change(core: Core, admin: Principal, agent: Principal) -> None:
    right = _right(core, admin, agent, 7)
    with core.store.transaction() as conn:
        soon_ = (datetime.now(UTC) + timedelta(days=2)).isoformat(timespec="seconds")
        conn.execute("UPDATE grant_entry SET ends_at = ? WHERE id = ?", (soon_, right.id))
    mark = core.store.change_mark()
    core.perform(agent, READ, lambda: None)
    assert _left(core, right.id) == 7
    assert core.store.change_mark() == mark


def test_nobody_is_told_of_the_key_of_their_own_sign_in(core: Core, admin: Principal) -> None:
    mine, _ = core.identities.issue_token(admin.id, "sign-in", 20)
    key, _ = core.identities.issue_token(admin.id, "script", 20)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES ('pk_1', ?, 'cred', x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (admin.id, mine),
        )
    assert key != mine
    assert [e.what for e in soon(core.store, datetime.now(UTC) + timedelta(days=15))] == [
        ("script",)
    ]


def test_what_was_chosen_reads_back() -> None:
    assert str(End(unused_days=30)) == "never unused=30"
    assert str(KeyEnd(unused_days=30)) == "usual unused=30"
    assert str(KeyEnd(unused_days=30).over(90)) == "days=90 unused=30"
    assert str(KeyEnd(no_end=True, unused_days=30).over(90)) == "never unused=30"


def test_it_is_chosen_and_changed_on_the_page(
    core: Core, client: TestClient, admin: Principal
) -> None:
    token = core.identities.issue_token(admin.id, "browser", 1)[1]
    assert client.post(f"{API}/session", json={"token": token}, headers=ORIGIN).status_code == 200
    make_strong(core, client)
    made = client.post(
        f"{API}/estate/connections",
        json={
            "name": "agent-b",
            "sort": "ai",
            "grants": [{"pattern": READ}],
            "days": 90,
            "unused_days": 30,
            "gets_end": {"unused_days": 7},
        },
        headers=ORIGIN,
    )
    assert made.status_code == 201, made.text
    who = made.json()["principal"]
    [key] = client.get(f"{API}/principals/{who}/tokens").json()
    assert (key["unused_days"], _left(core, key["id"])) == (30, 30)
    assert key["last_end"] is not None
    [right] = client.get(f"{API}/principals/{who}/grants").json()
    assert (right["unused_days"], right["last_end"], right["ended"]) == (7, None, False)
    for where, what in (("grants", right["id"]), ("tokens", key["id"])):
        path = f"{API}/{where}/{what}/end"
        done = client.put(path, json={"days": 50, "unused_days": 60}, headers=ORIGIN)
        assert done.status_code == 200, done.text
        assert _left(core, what) == 50
        for wrong in (0, 366):
            bad = client.put(path, json={"unused_days": wrong}, headers=ORIGIN)
            assert bad.status_code == 422
    role = core.roles.create_role("writes", by=admin)
    path = f"{API}/estate/roles/{role.id}/assignments"
    given = client.post(path, json={"principal": who, "unused_days": 9}, headers=ORIGIN)
    assert given.status_code == 201, given.text
    path = f"{API}/estate/assignments/{given.json()['id']}/end"
    assert client.put(path, json={"unused_days": 11}, headers=ORIGIN).status_code == 200
    [shown] = client.get(f"{API}/principals/{who}").json()["roles"]
    assert shown["unused_days"] == 11
    assert _left(core, shown["assignment"]) == 11


def test_the_sign_in_of_an_app_goes_on_while_it_is_used(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    [(connection, who)] = core.oauth.working_grants()
    assert core.oauth.set_end(connection, End(unused_days=20)) is not None
    with core.store.transaction() as conn:
        early = (datetime.now(UTC) + timedelta(days=3)).isoformat(timespec="microseconds")
        conn.execute("UPDATE oauth_grant SET expires_at = ? WHERE id = ?", (early, connection))
    assert who.token == connection
    admin = core.identities.by_name("admin")
    assert admin is not None
    core.permissions.grant(who, by=admin, bootstrap=True, pattern=READ)
    _do(core, who)
    assert _left(core, connection) == 20
    assert core.oauth.set_end(connection, End()) is None
    assert got["access_token"]


def _soon(core: Core, days: float = 0) -> dict[str, tuple[str, ...]]:
    return {e.who: e.what for e in soon(core.store, datetime.now(UTC) + timedelta(days=days))}


def test_one_notice_a_week_before_or_a_day_when_it_is_short(
    core: Core, admin: Principal, agent: Principal
) -> None:
    other = core.identities.add("agent-b", Kind.AGENT)
    core.identities.issue_token(agent.id, "long", 30)
    core.identities.issue_token(other.id, "short", 10)
    core.identities.issue_token(other.id, "an hour", End(hours=1))
    core.identities.issue_token(other.id, "a day", 1)
    core.identities.issue_token(admin.id, "for good", End())
    assert _soon(core) == {}
    assert _soon(core, 22.9) == {}
    assert _soon(core, 23.1) == {"agent-a": ("long",)}
    assert _soon(core, 8.9) == {}
    assert _soon(core, 9.1) == {"agent-b": ("short",)}


def test_what_stops_together_is_told_together(
    core: Core, admin: Principal, agent: Principal
) -> None:
    last = datetime.now(UTC) + timedelta(days=30)
    core.identities.issue_token(agent.id, "key", 30)
    role = core.roles.create_role("reads", by=admin)
    given = core.roles.assign(role.id, by=admin, principal=agent, ends_at=last)
    _right(core, admin, agent, 40, pattern=WIKI)
    assert set(_soon(core, 25)["agent-a"]) == {"key", "reads"}
    assert set(_soon(core, 34)["agent-a"]) == {WIKI}
    core.roles.end_assignment(given.id, by=admin)
    core.identities.set_active(agent.id, False)
    assert _soon(core, 25) == {}


def test_the_notice_comes_once_and_goes_when_it_goes_on(
    core: Core, admin: Principal, agent: Principal
) -> None:
    def cases() -> list[tuple[str, str]]:
        with core.store.reading() as conn:
            return conn.execute(
                "SELECT subject, coalesce(closed_at, '') FROM concierge_case"
                " WHERE kind = 'core.ending'"
            ).fetchall()

    right = _right(core, admin, agent, 30)
    watch(core)
    assert cases() == []
    _wait(core, right.id, 25)
    watch(core)
    [(subject, closed)] = [tuple(c) for c in cases()]
    assert (subject, closed) == ("agent:agent-a", "")
    with core.store.transaction() as conn:
        conn.execute("UPDATE concierge_case SET closed_at = ?", (datetime.now(UTC).isoformat(),))
    _do(core, agent)
    watch(core)
    assert len(cases()) == 1


def test_an_app_that_never_ends_is_no_news(core: Core, client: TestClient) -> None:
    _connected(core, client)
    [(connection, _)] = core.oauth.working_grants()
    core.oauth.set_end(connection, End())
    assert _soon(core, 300) == {}


OLD, NEW = "vault:demo/%2F00000000000000aa", "vault:shared/%2F00000000000000bb"
SECRET = "security.secret.write"


def _carry(core: Core, **more: Any) -> moves.Carried:
    return moves.carry(core.permissions, OLD, NEW, [SECRET], by="person:person-a", **more)


def test_a_move_counts_how_long_use_can_keep_it(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """It ends for good at the old place; at the new one it goes on for as long as it is used."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    last = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    may.grant(agent, by=admin, pattern=SECRET, scope="vault:demo", ends_at=last)
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:shared")
    with pytest.raises(moves.Widens) as stopped:
        _carry(core)
    assert [(c.before, c.after) for c in stopped.value.changes] == [(None, Mode.FREE)]
    done = _carry(core, keep_out=True)
    assert (done.changes, len(done.kept_out)) == ((), 1)
    [there] = [g for g in may.grants(agent) if g.scope == NEW]
    assert _left(core, there.id) == 30


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("mode", list(Mode))
def test_a_move_between_places_with_the_same_rule_is_no_news(
    core: Core, admin: Principal, agent: Principal, mode: Mode, which: int
) -> None:
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    both = [
        _right(core, admin, agent, 30, pattern=SECRET, scope=place, mode=mode)
        for place in ("vault:demo", "vault:shared")
    ]
    _wait(core, both[which].id, 10)
    assert _carry(core).changes == ()


@pytest.mark.parametrize("mode", [Mode.FREE, Mode.APPROVE])
@pytest.mark.parametrize("days", [None, 3, 365])
def test_a_move_tells_that_it_no_longer_stops_so_soon(
    core: Core, admin: Principal, agent: Principal, mode: Mode, days: int | None
) -> None:
    """Free there: without a rule, with more days, or with fewer."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo", mode=mode)
    new = may.grant(agent, by=admin, pattern=SECRET, scope="vault:shared")
    if days is not None:
        may.stop_unused(new, days)
    if days != 3 or mode is Mode.APPROVE:
        with pytest.raises(moves.Widens):
            _carry(core)
    assert _carry(core, keep_out=True).changes == ()
    assert may.mode(agent, SECRET, NEW) is mode
    [there] = [g for g in may.grants(agent) if g.scope == NEW]
    assert _left(core, there.id) == 7


@pytest.mark.parametrize("mode", list(Mode))
@pytest.mark.parametrize("ends_here", [None, 60])
def test_a_move_keeps_out_what_lasts_longer_unused(
    core: Core, admin: Principal, agent: Principal, mode: Mode, ends_here: int | None
) -> None:
    """Use could keep it for longer here; without use it goes on for longer there."""

    def day(after: int) -> str:
        return (datetime.now(UTC) + timedelta(days=after)).isoformat()

    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    until = {} if ends_here is None else {"ends_at": day(ends_here)}
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo", mode=mode, **until)
    may.grant(agent, by=admin, pattern=SECRET, scope="vault:shared", mode=mode, ends_at=day(30))
    with pytest.raises(moves.Widens):
        _carry(core)
    assert _carry(core, keep_out=True).changes == ()
    [there] = [g for g in may.grants(agent) if g.scope == NEW]
    assert (there.mode, _left(core, there.id)) == (mode, 7)


def test_a_move_leaves_alone_what_lasted_as_long_before(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """Of two rights one goes on by use and the other until a day; that one holds there too."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo")
    last = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    for place in ("vault:demo", "vault:shared"):
        may.grant(agent, by=admin, pattern=SECRET, scope=place, ends_at=last)
    done = _carry(core, keep_out=True)
    assert (done.changes, done.kept_out) == ((), ())


@pytest.mark.parametrize("mode", list(Mode))
def test_a_move_keeps_both_what_use_keeps_and_what_lasts_without(
    core: Core, admin: Principal, agent: Principal, mode: Mode
) -> None:
    """Who comes back after ten days still gets in, and who uses it goes on past the thirty."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo", mode=mode)
    for place, days in (("vault:demo", 30), ("vault:shared", 40)):
        last = (datetime.now(UTC) + timedelta(days=days)).isoformat()
        may.grant(agent, by=admin, pattern=SECRET, scope=place, mode=mode, ends_at=last)
    done = _carry(core, keep_out=True)
    assert (done.changes, len(done.kept_out)) == ((), 1)
    there = [g for g in may.grants(agent) if g.scope == NEW]
    assert sorted((_left(core, g.id), g.mode) for g in there) == [(7, mode), (30, mode)]


def _three(core: Core, admin: Principal, agent: Principal, place: str, which: str = "abc") -> None:
    """(a) 7 days without use, (b) until day 30, (c) 20 days without use, at most until day 60: who
    uses it every 15 days has it until day 60 by the last one alone."""
    may = core.permissions

    def day(after: int) -> str:
        return (datetime.now(UTC) + timedelta(days=after)).isoformat()

    scope = f"vault:{place}"
    if "a" in which:
        _right(core, admin, agent, 7, pattern=SECRET, scope=scope)
    if "b" in which:
        may.grant(agent, by=admin, pattern=SECRET, scope=scope, ends_at=day(30))
    if "c" in which:
        _right(core, admin, agent, 20, pattern=SECRET, scope=scope, ends_at=day(60))


def test_a_move_takes_every_right_along_that_no_other_covers(
    core: Core, admin: Principal, agent: Principal
) -> None:
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    _three(core, admin, agent, "demo")
    assert _carry(core).changes == ()
    there = [g for g in may.grants(agent) if g.scope == NEW]
    assert sorted(_left(core, g.id) for g in there) == [7, 20, 30]


def test_a_move_tells_of_a_right_that_lasts_longer_when_used_now_and_then(
    core: Core, admin: Principal, agent: Principal
) -> None:
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    _three(core, admin, agent, "demo", "ab")
    _three(core, admin, agent, "shared", "c")
    with pytest.raises(moves.Widens) as stopped:
        _carry(core)
    assert [(c.before, c.after) for c in stopped.value.changes] == [(None, Mode.FREE)]
    done = _carry(core, keep_out=True)
    assert (done.changes, len(done.kept_out)) == ((), 1)
    there = [g for g in may.grants(agent) if g.scope == NEW]
    assert sorted(_left(core, g.id) for g in there) == [7, 30]


def _asks_first(core: Core, right: Grant) -> None:
    """In the database itself: nobody can give a strict right now that ends before a free one."""
    with core.store.transaction() as conn:
        conn.execute("UPDATE grant_entry SET mode = 'approve' WHERE id = ?", (right.id,))


@pytest.mark.parametrize("place", ["vault:demo", None])
def test_a_move_keeps_what_comes_free_when_a_stricter_right_ends(
    core: Core, admin: Principal, agent: Principal, place: str | None
) -> None:
    """Asks first for 7 days without use, free until day 30: after a week it is free again. With
    rights everywhere a move adds nothing; with rights on the folder each goes in its own mode."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    strict = _right(core, admin, agent, 7, pattern=SECRET, scope=place)
    last = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    may.grant(agent, by=admin, pattern=SECRET, scope=place, ends_at=last)
    _asks_first(core, strict)
    done = _carry(core)
    assert done.changes == ()
    there = [g for g in may.grants(agent) if g.scope == (NEW if place else None)]
    assert sorted((_left(core, g.id), g.mode) for g in there) == [
        (7, Mode.APPROVE),
        (30, Mode.FREE),
    ]
    assert len(may.grants(agent)) == (4 if place else 2)


def test_a_move_tells_of_a_free_right_that_can_outlast_the_strict_one(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """The free right there goes on by the use of other things; the one that asks first does not."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    last = (datetime.now(UTC) + timedelta(days=60)).isoformat()
    _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo")
    strict = _right(core, admin, agent, 20, pattern=SECRET, scope="vault:demo", ends_at=last)
    _right(core, admin, agent, 20, pattern=SECRET, scope="vault:shared", ends_at=last)
    _asks_first(core, strict)
    with pytest.raises(moves.Widens):
        _carry(core)
    assert _carry(core, keep_out=True).changes == ()


def test_a_move_counts_the_days_that_nobody_used_it(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """One more day without use here, and another right for three: both go along."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    unused = _right(core, admin, agent, 7, pattern=SECRET, scope="vault:demo")
    _wait(core, unused.id, 6)
    last = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    may.grant(agent, by=admin, pattern=SECRET, scope="vault:demo", ends_at=last)
    assert _carry(core).changes == ()
    there = [g for g in may.grants(agent) if g.scope == NEW]
    assert sorted(_left(core, g.id) for g in there) == [1, 3]


def test_what_goes_on_by_use_does_so_after_a_move(
    core: Core, admin: Principal, agent: Principal
) -> None:
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    here = _right(core, admin, agent, 30, pattern=SECRET, scope="vault:demo")
    _wait(core, here.id, 10)
    _carry(core)
    [there] = [g for g in may.grants(agent) if g.scope == NEW]
    assert _left(core, there.id) == 20
    core.perform(agent, SECRET, lambda: None, scope=NEW)
    assert _left(core, there.id) == 30


def test_a_stricter_right_that_stops_first_hides_nothing(
    core: Core, admin: Principal, agent: Principal
) -> None:
    """There it asks first until nobody uses that; here it asks first always."""
    may = core.permissions
    may.grant(admin, by=admin, bootstrap=True, pattern=SECRET)
    may.grant(agent, by=admin, pattern=SECRET, scope="vault:demo", mode=Mode.APPROVE)
    strict = may.grant(agent, by=admin, pattern=SECRET, scope="vault:shared", mode=Mode.APPROVE)
    strict = may.stop_unused(strict, 7)
    may_free = may.grant(agent, by=admin, pattern=SECRET, scope="vault:other")
    with core.store.transaction() as conn:
        conn.execute("UPDATE grant_entry SET scope = 'vault:shared' WHERE id = ?", (may_free.id,))
    assert _carry(core).changes == ()
    _wait(core, strict.id, 8)
    assert may.mode(agent, SECRET, NEW) is Mode.APPROVE


def test_ending_a_role_also_ends_the_times_before(
    core: Core, admin: Principal, agent: Principal
) -> None:
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=WIKI)
    first = core.roles.assign(role.id, by=admin, principal=agent, unused_days=7)
    _wait(core, first.id, 8)
    assert [a.id for a, _ in core.roles.expired(agent)] == [first.id]
    second = core.roles.assign(role.id, by=admin, principal=agent)
    assert core.roles.end_assignment(second.id, by=admin)
    assert core.roles.expired(agent) == []
    assert core.roles.set_end(first.id, None, by=admin) is None
