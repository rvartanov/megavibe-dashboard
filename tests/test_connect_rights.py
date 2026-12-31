"""Connecting with single rights, with or without a role (ADR 0028 decisions 3, 7 and 9)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from older import as_before
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.roles import RoleError

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
API = "/api/core"
READ, WRITE, RISKY = "tasks.task.read", "tasks.task.create", "core.role.brief"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _person(core: Core, client: TestClient, *more: str, mode: Mode = Mode.FREE) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.role.manage", "core.token.issue", *more):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.grant.manage", mode=mode)
    token = core.identities.issue_token(who.id, "test")[1]
    answer = client.post(f"{API}/session", json={"token": token}, headers=ORIGIN)
    assert answer.status_code == 200, answer.text
    make_strong(core, client)
    return who


def _connect(client: TestClient, name: str = "agent-a", **body: Any) -> Any:
    return client.post(f"{API}/estate/connections", json={"name": name, **body}, headers=ORIGIN)


def _role(core: Core, by: Principal, name: str, *patterns: str) -> str:
    role = core.roles.create_role(name, by=by)
    for pattern in patterns:
        core.permissions.grant_holder(role.holder, by=by, pattern=pattern)
    return role.id


def test_a_key_with_single_rights_only(core: Core, client: TestClient) -> None:
    person = _person(core, client)
    made = _connect(
        client, sort="ai", grants=[{"pattern": READ}, {"pattern": WRITE, "mode": "report"}]
    )
    assert made.status_code == 201, made.text
    who = core.identities.authenticate(made.json()["token"])
    assert who is not None
    assert (who.assignment, made.json()["assignment"]) == (None, "")
    assert core.permissions.mode(who, READ) is Mode.FREE
    assert core.permissions.mode(who, WRITE) is Mode.REPORT
    assert core.permissions.mode(who, "docs.page.write") is None
    assert [r.name for r in core.roles.roles() if r.name.startswith("agent-a")] == []
    # A role that comes later counts for the same key.
    role = _role(core, person, "keeps-the-wiki", "docs.page.write")
    core.roles.assign(role, by=person, principal=who)
    assert core.permissions.mode(who, "docs.page.write") is Mode.FREE
    told = f"rights=2: {READ}@*:free {WRITE}@*:report"
    assert any(told in e.target for e in core.audit.entries() if e.action == "core.role.manage")


def test_a_role_and_a_single_right(core: Core, client: TestClient) -> None:
    person = _person(core, client)
    role = _role(core, person, "keeps-the-wiki", "docs.page.write")
    made = _connect(client, role=role, grants=[{"pattern": READ}])
    assert made.status_code == 201, made.text
    who = core.identities.authenticate(made.json()["token"])
    assert who is not None
    assert who.role == "keeps-the-wiki"
    assert core.permissions.allowed(who, READ)
    assert core.permissions.allowed(who, "docs.page.write")


def test_nothing_is_not_a_choice(core: Core, client: TestClient) -> None:
    _person(core, client)
    assert _connect(client).status_code == 400
    assert core.identities.by_name("agent-a") is None


def test_nobody_gives_what_they_do_not_hold_and_nothing_is_left(
    core: Core, client: TestClient
) -> None:
    _person(core, client)
    refused = _connect(client, grants=[{"pattern": READ}, {"pattern": "security.secret.read"}])
    assert refused.status_code == 400, refused.text
    assert core.identities.by_name("agent-a") is None


def test_a_secret_address_gets_no_risky_single_right(core: Core, client: TestClient) -> None:
    _person(core, client, RISKY)
    refused = _connect(client, via="url", grants=[{"pattern": RISKY}])
    assert refused.status_code == 400, refused.text
    assert core.identities.by_name("agent-a") is None
    assert _connect(client, via="url", grants=[{"pattern": READ}]).status_code == 201


def test_giving_rights_that_waits_for_approval_is_not_combined(
    core: Core, client: TestClient
) -> None:
    person = _person(core, client, mode=Mode.APPROVE)
    role = _role(core, person, "empty")
    for some in ({}, {"role": role}):
        refused = _connect(client, grants=[{"pattern": READ}], **some)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "rights_need_approval"
    assert _connect(client, role=role).status_code == 201


def test_another_way_in_without_a_role_needs_everything_it_has(
    core: Core, client: TestClient
) -> None:
    person = _person(core, client, RISKY)
    made = _connect(client, grants=[{"pattern": READ}])
    agent = core.identities.get(made.json()["principal"])
    assert agent is not None
    core.roles.check_way_in(agent, by=person)
    other = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(other, by=other, bootstrap=True, role="admin")
    with pytest.raises(RoleError, match="who connected this agent"):
        core.roles.check_way_in(agent, by=other)
    [held] = [g for g in core.permissions.grants(person) if g.pattern == RISKY]
    core.permissions.grant(agent, by=person, pattern=RISKY)
    core.permissions.revoke(held.id)
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.check_way_in(agent, by=person)


def test_a_paused_role_counts_when_a_new_way_in_is_given(core: Core, client: TestClient) -> None:
    person = _person(core, client, RISKY)
    made = _connect(client, grants=[{"pattern": READ}])
    agent = core.identities.get(made.json()["principal"])
    assert agent is not None
    role = _role(core, person, "tells-roles", RISKY)
    core.roles.assign(role, by=person, principal=agent)
    core.roles.set_role_active(role, False, by=person)
    core.roles.check_way_in(agent, by=person)
    [held] = [g for g in core.permissions.grants(person) if g.pattern == RISKY]
    core.permissions.revoke(held.id)
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.check_way_in(agent, by=person)


@pytest.mark.parametrize("filled", [False, True])
@pytest.mark.parametrize("maker", ["agent", "off"])
def test_a_key_does_not_depend_on_a_maker_who_cannot_give_it(
    core: Core, client: TestClient, maker: str, filled: bool
) -> None:
    """Made by an agent or an import, or by somebody who is switched off."""
    person = _person(core, client)
    made_by = core.identities.add("maker-a", Kind.AGENT if maker == "agent" else Kind.PERSON)
    agent = core.identities.add("agent-a", Kind.AGENT, created_by=made_by.id)
    if filled:
        core.roles.assign(_role(core, person, "reader", READ), by=person, principal=agent)
    else:
        core.permissions.grant(agent, by=person, pattern=READ)
    if maker != "agent":
        with pytest.raises(RoleError, match="who connected this agent"):
            core.roles.check_way_in(agent, by=person)
        core.identities.set_active(made_by.id, False)
    core.roles.check_way_in(agent, by=person)
    # Still only with everything it has.
    core.permissions.grant(agent, by=person, bootstrap=True, pattern="security.secret.read")
    with pytest.raises(RoleError, match="do not hold"):
        core.roles.check_way_in(agent, by=person)


@pytest.mark.parametrize("route", ["replace", "issue"])
def test_nobody_else_gets_a_key_of_an_agent_somebody_connected(
    core: Core, client: TestClient, route: str
) -> None:
    """Its maker gives it more later, because nobody else has seen its key."""
    maker, giver = (core.identities.add(n, Kind.PERSON) for n in ("person-b", "person-c"))
    for person in (maker, giver):
        core.permissions.grant(person, by=person, bootstrap=True, role="admin")
        for pattern in ("core.role.manage", RISKY):
            core.permissions.grant(person, by=person, bootstrap=True, pattern=pattern)
    agent, _ = core.roles.connect_alone("agent-a", by=maker, days=1)
    role = _role(core, maker, "tells-roles", RISKY)
    core.roles.assign(role, by=giver, principal=agent)
    core.roles.set_role_active(role, False, by=maker)
    _person(core, client)  # does not hold what the role gives

    def ask(who: Principal) -> Any:
        [token] = [t for t in core.identities.tokens(who.id) if not t["replaced_by"]]
        path = f"tokens/{token['id']}/replace" if route == "replace" else None
        path = path or f"principals/{who.id}/tokens"
        return client.post(f"{API}/{path}", json={"label": "again", "days": 1}, headers=ORIGIN)

    refused = ask(agent)
    assert refused.status_code == 400, refused.text
    assert "who connected this agent" in refused.text
    assert len(core.identities.tokens(agent.id)) == 1
    made = _connect(client, name="agent-b", grants=[{"pattern": READ}], sort="ai")
    own = core.identities.get(made.json()["principal"])
    assert own is not None
    assert ask(own).status_code == 201


def test_every_right_has_its_own_line_in_the_log(core: Core, client: TestClient) -> None:
    """Also behind one with a very long place, which the line of the connection cuts off."""
    _person(core, client, RISKY, mode=Mode.REPORT)
    long = "board:" + "/".join(["a" * 60] * 9)
    made = _connect(client, grants=[{"pattern": READ, "scope": long}, {"pattern": RISKY}])
    assert made.status_code == 201, made.text
    lines = [e.target for e in core.audit.entries() if e.action == "core.grant.manage"]
    [first, second] = [t for t in lines if t.startswith(f"principal:{made.json()['principal']} ")]
    assert f"{READ}@{long}:free" in first
    assert f"{RISKY}@*:free" in second
    # The notice names what is risky first.
    assert f"rights=2: {RISKY}@*:free" in str(core.approvals.reports()[0]["target"])


def test_what_a_connection_may_leave_out(core: Core, client: TestClient) -> None:
    person = _person(core, client)
    role = _role(core, person, "reads", READ)
    asked = {"name": "agent-a", "grants": None}
    path = f"{API}/estate/roles/{role}/connections"
    assert client.post(path, json=asked, headers=ORIGIN).status_code == 201
    unknown = client.post(path.replace(role, "a%20b"), json=asked, headers=ORIGIN)
    assert unknown.status_code == 404


def test_the_page_lets_what_sleeps_count(core: Core, client: TestClient) -> None:
    person = _person(core, client)
    role = _role(core, person, "keeps-the-wiki", "docs.page.write")
    agent, _, token = core.roles.connect(role, "agent-a", by=person, days=1)
    grant = core.permissions.grant(agent, by=person, pattern=WRITE)
    other = core.identities.add("person-b", Kind.PERSON)
    given = core.roles.assign(role, by=person, principal=other)
    as_before(core.store)
    for what in (f"grants/{grant.id}", f"estate/assignments/{given.id}"):
        answer = client.post(f"{API}/{what}/count", headers=ORIGIN)
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"counts": True}
        by_key = {"Authorization": f"Bearer {core.identities.issue_token(person.id, 'k')[1]}"}
        assert TestClient(client.app).post(f"{API}/{what}/count", headers=by_key).status_code == 403
    who = core.identities.authenticate(token or "")
    assert who is not None
    assert core.permissions.allowed(who, WRITE)
    assert core.permissions.allowed(other, "docs.page.write")
    assert client.post(f"{API}/grants/g_unknown/count", headers=ORIGIN).status_code == 404
