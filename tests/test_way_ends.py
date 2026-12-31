"""Until when a key, a secret address or the sign-in of an app works (ADR 0028 part F).
Synthetic names."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong
from test_oauth import _connected, _pending, documents, fake_fetch  # noqa: F401 (a fixture)

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.ends import End, KeyEnd
from mvd.core.identity import IdentityError, Kind, Principal

MVD = "https://mvd.example.test"
API = "/api/core"
ORIGIN = {"Origin": MVD}
READ, WRITE = "tasks.task.read", "tasks.task.create"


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
def person(core: Core, client: TestClient) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for pattern in ("core.role.manage", "core.grant.manage", "core.token.issue"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    _browser(core, client, who)
    return who


def _browser(core: Core, client: TestClient, who: Principal) -> None:
    client.cookies.clear()
    token = core.identities.issue_token(who.id, "browser", 1)[1]
    assert client.post(f"{API}/session", json={"token": token}, headers=ORIGIN).status_code == 200
    make_strong(core, client)


def _connect(client: TestClient, name: str = "agent-a", **more: Any) -> Any:
    body = {"name": name, "sort": "ai", "grants": [{"pattern": READ}], **more}
    return client.post(f"{API}/estate/connections", json=body, headers=ORIGIN)


def _key(core: Core, principal: str) -> dict[str, Any]:
    [one] = core.identities.tokens(principal)
    return one


def _set(client: TestClient, where: str, **end: Any) -> Any:
    return client.put(f"{API}/{where}/end", json=end, headers=ORIGIN)


def _left(value: object) -> timedelta:
    return datetime.fromisoformat(str(value)) - datetime.now(UTC)


def _run_out(core: Core, table: str, which: str) -> None:
    with core.store.transaction() as conn:
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        conn.execute(f"UPDATE {table} SET expires_at = ? WHERE id = ?", (past, which))


def test_the_end_of_a_new_key_is_said_or_usual() -> None:
    assert (str(KeyEnd()), str(KeyEnd(no_end=True)), str(KeyEnd(hours=1))) == (
        "usual",
        "never",
        "hours=1",
    )
    assert str(KeyEnd().over(90)) == "days=90"
    assert KeyEnd(no_end=True).over(90).moment() is None
    with pytest.raises(ValueError, match="one end"):
        KeyEnd(no_end=True, days=3)


@pytest.mark.parametrize(
    ("asked", "days"),
    [
        ({}, 90),
        ({"via": "url"}, 30),
        ({"hours": 1}, 1 / 24),
        ({"days": 1}, 1),
        ({"days": 365}, 365),
    ],
)
def test_a_way_in_gets_the_end_that_was_chosen(
    core: Core, client: TestClient, person: Principal, asked: dict[str, Any], days: float
) -> None:
    made = _connect(client, **asked)
    assert made.status_code == 201, made.text
    left = _left(_key(core, made.json()["principal"])["expires_at"])
    assert timedelta(days=days) - timedelta(minutes=1) < left <= timedelta(days=days)


def test_a_key_can_have_no_end_and_an_address_never(
    core: Core, client: TestClient, person: Principal
) -> None:
    made = _connect(client, no_end=True)
    assert made.status_code == 201, made.text
    assert _key(core, made.json()["principal"])["expires_at"] is None
    assert core.identities.authenticate(made.json()["token"]) is not None
    refused = _connect(client, name="agent-b", via="url", no_end=True)
    assert (refused.status_code, "always has an end" in refused.text) == (400, True)
    assert core.identities.by_name("agent-b") is None
    for name, via, days in (("agent-c", "url", 400), ("agent-d", "bearer", 4000)):
        far = (datetime.now(UTC) + timedelta(days=days)).isoformat()
        assert _connect(client, name=name, via=via, ends_at=far).status_code == 400


def test_what_somebody_gets_has_an_end_of_its_own(
    core: Core, client: TestClient, person: Principal
) -> None:
    role = core.roles.create_role("writes-tasks", by=person)
    core.permissions.grant_holder(role.holder, by=person, pattern=WRITE)
    made = _connect(client, role=role.id, days=90, gets_end={"days": 1})
    assert made.status_code == 201, made.text
    agent = core.identities.get(made.json()["principal"])
    assert agent is not None
    given = core.roles.assignment(made.json()["assignment"])
    [single] = core.permissions.grants(agent)
    assert given is not None
    for ends_at in (given.ends_at, single.ends_at):
        assert timedelta(hours=23) < _left(ends_at) <= timedelta(days=1)
    assert _left(_key(core, agent.id)["expires_at"]) > timedelta(days=89)


def test_what_ran_out_works_again_when_it_is_extended(
    core: Core, client: TestClient, person: Principal
) -> None:
    made = _connect(client).json()
    key = _key(core, made["principal"])["id"]
    _run_out(core, "token", key)
    assert core.identities.authenticate(made["token"]) is None
    changed = _set(client, f"tokens/{key}", hours=1)
    assert changed.status_code == 200, changed.text
    assert timedelta(minutes=59) < _left(changed.json()["ends_at"]) <= timedelta(hours=1)
    assert core.identities.authenticate(made["token"]) is not None
    assert _set(client, f"tokens/{key}").json() == {"ends_at": None}
    assert _key(core, made["principal"])["expires_at"] is None


def test_a_revoked_or_replaced_key_never_comes_back(
    core: Core, client: TestClient, person: Principal
) -> None:
    made = _connect(client).json()
    key = _key(core, made["principal"])["id"]
    body = {"days": 1, "grace_hours": 24}
    assert client.post(f"{API}/tokens/{key}/replace", json=body, headers=ORIGIN).status_code == 201
    assert _set(client, f"tokens/{key}", days=1).status_code == 400
    [newer] = [t["id"] for t in core.identities.tokens(made["principal"]) if t["id"] != key]
    core.identities.revoke_token(str(newer))
    assert _set(client, f"tokens/{newer}", days=1).status_code == 400
    assert _set(client, "tokens/t_unknown", days=1).status_code == 404


def test_only_who_could_give_it_now_makes_it_longer(
    core: Core, client: TestClient, person: Principal
) -> None:
    core.permissions.grant(person, by=person, bootstrap=True, pattern="security.secret.read")
    role = core.roles.create_role("reads-secrets", by=person)
    core.permissions.grant_holder(role.holder, by=person, pattern="security.secret.read")
    in_a_role = _connect(client, role=role.id, grants=[]).json()
    alone = _connect(client, name="agent-b", grants=[{"pattern": "security.secret.read"}]).json()
    keys = [_key(core, made["principal"])["id"] for made in (in_a_role, alone)]
    [held] = [g for g in core.permissions.grants(person) if g.pattern == "security.secret.read"]
    core.permissions.revoke(held.id)
    for key in keys:
        assert _set(client, f"tokens/{key}", days=200).status_code == 400
        assert _set(client, f"tokens/{key}", days=1).status_code == 200  # shorter takes away
    # And only in a browser, by a person who may give keys.
    token = core.identities.issue_token(person.id, "script", 1)[1]
    client.cookies.clear()
    bearer = {"Authorization": f"Bearer {token}"}
    path = f"{API}/tokens/{keys[1]}/end"
    assert client.put(path, json={"days": 1}, headers=bearer).status_code in (401, 403)
    reader = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(reader, by=reader, bootstrap=True, pattern="core.principal.read")
    _browser(core, client, reader)
    for key in keys:
        assert _set(client, f"tokens/{key}", days=1).status_code == 403


def test_the_address_of_who_got_a_risky_right_is_not_extended(
    core: Core, client: TestClient, person: Principal
) -> None:
    made = _connect(client, via="url").json()
    key = _key(core, made["principal"])["id"]
    assert _set(client, f"tokens/{key}").status_code == 400  # no end
    _run_out(core, "token", key)
    agent = core.identities.get(made["principal"])
    assert agent is not None
    core.permissions.grant(agent, by=person, pattern="core.role.manage")
    assert _set(client, f"tokens/{key}", days=1).status_code == 400


def test_whose_key_does_not_change_here(core: Core, client: TestClient, person: Principal) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    for who in (other, machine):
        key = core.identities.issue_token(who.id, "key", 5)[0]
        assert _set(client, f"tokens/{key}", days=1).status_code == 409
    mine = core.identities.issue_token(person.id, "script", 5)[0]
    assert _set(client, f"tokens/{mine}", days=30).status_code == 200


def test_a_key_that_renews_itself_keeps_its_end(core: Core) -> None:
    admin = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.manage")
    role = core.roles.create_role("role-a", by=admin)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=End(hours=2))
    _, _, until = core.identities.rotate_token(
        str(_key(core, agent.id)["id"]), grace=timedelta(hours=1)
    )
    assert until is not None
    assert timedelta(minutes=119) < until - datetime.now(UTC) <= timedelta(hours=2)
    # The watch says nothing about who also has a key without an end.
    assert agent.id in {who for who, *_ in core.identities.agent_token_ends()}
    core.identities.issue_token(agent.id, "for good", End())
    assert agent.id not in {who for who, *_ in core.identities.agent_token_ends()}


def test_an_end_of_a_key_is_ahead_and_not_too_far(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    for wrong in (datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(days=4000)):
        with pytest.raises(IdentityError):
            core.identities.issue_token(agent.id, "key", End(ends_at=wrong))


def test_the_sign_in_of_an_app_ends_and_goes_on(core: Core, client: TestClient) -> None:
    got = _connected(core, client)
    [one] = core.oauth.connections()
    assert core.oauth.authenticate(got["access_token"], issuer=MVD) is not None
    _run_out(core, "oauth_grant", one.id)
    assert core.oauth.connections() == []
    [ended] = core.oauth.connections(ended=True)
    assert (ended.ended, ended.live) == (True, False)
    assert core.oauth.authenticate(got["access_token"], issuer=MVD) is None
    admin = core.identities.by_name("admin")
    assert admin is not None
    _browser(core, client, admin)
    shown = client.get(f"{API}/oauth/connections", headers=ORIGIN).json()
    assert [(c["id"], c["ended"]) for c in shown] == [(one.id, True)]
    where = f"oauth/connections/{one.id}"
    changed = _set(client, where)
    assert (changed.status_code, changed.json()) == (200, {"ends_at": None}), changed.text
    [again] = core.oauth.connections()
    assert (again.expires_at, again.live) == (None, True)
    assert core.oauth.authenticate(got["access_token"], issuer=MVD) is not None
    assert core.oauth.end_connection(one.id)
    assert _set(client, where, days=1).status_code == 404


def test_an_app_that_signs_in_gets_the_ends_that_were_chosen(
    core: Core, client: TestClient, person: Principal
) -> None:
    token = core.identities.issue_token(person.id, "sign-in", 1)[1]
    client.cookies.clear()
    request_id, _ = _pending(client, token)
    answer = client.post(
        f"{API}/oauth/requests/{request_id}/decision",
        json={
            "approve": True,
            "name": "agent-a",
            "grants": [{"pattern": READ}],
            "no_end": True,
            "gets_end": {"hours": 1},
        },
        headers=ORIGIN,
    )
    assert answer.status_code == 200, answer.text
    [one] = core.oauth.connections()
    assert one.expires_at is None
    agent = core.identities.get(one.principal)
    assert agent is not None
    [single] = core.permissions.grants(agent)
    assert _left(single.ends_at) <= timedelta(hours=1)


def test_a_key_is_only_extended_by_who_could_give_it(
    core: Core, client: TestClient, person: Principal
) -> None:
    """The key of an agent with a role that is bound to none does whatever the agent may, also
    what it got from somebody else later."""
    role = core.roles.create_role("role-a", by=person)
    core.roles.connect(role.id, "agent-a", by=person, days=30)
    agent = core.identities.by_name("agent-a")
    assert agent is not None
    key = core.identities.issue_token(agent.id, "second", 5)[0]
    assert _set(client, f"tokens/{key}", days=20).status_code == 200
    core.permissions.grant(agent, by=person, bootstrap=True, pattern="docs.page.write")
    keeper = core.identities.add("person-b", Kind.PERSON)
    for pattern in ("core.role.manage", "core.token.issue"):
        core.permissions.grant(keeper, by=person, bootstrap=True, pattern=pattern)
    _browser(core, client, keeper)
    assert _set(client, f"tokens/{key}", days=300).status_code == 400
    assert _set(client, f"tokens/{key}", days=1).status_code == 200  # shorter is no gift


def test_an_end_without_a_time_zone_is_refused(
    core: Core, client: TestClient, person: Principal
) -> None:
    made = _connect(client).json()
    key = str(_key(core, made["principal"])["id"])
    assert _set(client, f"tokens/{key}", ends_at="2031-06-01T00:00:00").status_code == 400
    got = _connected(core, client)
    assert got
    _browser(core, client, person)
    [one] = core.oauth.connections()
    answer = _set(client, f"oauth/connections/{one.id}", ends_at="2031-06-01T00:00:00")
    assert answer.status_code == 400


def test_a_shorter_end_also_holds_for_the_key_it_replaced(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    first, _ = core.identities.issue_token(agent.id, "key", 30)
    week = timedelta(days=7)
    second, _, _ = core.identities.rotate_token(first, grace=week, without_role=True)
    third, _, _ = core.identities.rotate_token(second, grace=week, without_role=True)
    core.identities.set_token_end(third, End(hours=1))
    for key in (first, second, third):
        info = core.identities.token_info(key)
        assert info is not None
        left = datetime.fromisoformat(str(info["expires_at"])) - datetime.now(UTC)
        assert left <= timedelta(hours=1)
    core.identities.set_token_end(third, End(days=20))  # longer only for the key itself
    info = core.identities.token_info(first)
    assert info is not None
    assert datetime.fromisoformat(str(info["expires_at"])) - datetime.now(UTC) < timedelta(hours=2)


def test_nobody_names_an_agent_as_a_machine(
    core: Core, client: TestClient, person: Principal
) -> None:
    assert _connect(client, "machine.fake").status_code == 400
    body = {"name": "machine.fake", "kind": "agent"}
    core.permissions.grant(person, by=person, bootstrap=True, pattern="core.principal.manage")
    assert client.post(f"{API}/principals", json=body, headers=ORIGIN).status_code == 400
    assert core.identities.by_name("machine.fake") is None
