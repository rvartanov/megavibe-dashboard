"""Standing orders (plan step 0b, issue #109): a person lets a role change roles and grants
for them without an approval per change. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.roles import RoleError
from mvd.core.sessions import COOKIE
from mvd.core.standing import StandingError

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
SESSION = "/api/core/session"
API = "/api/core"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=MVD)


def _person(core: Core, name: str = "person-a") -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, core.identities.issue_token(who.id, "test")[1]


def _token_browser(core: Core, token: str) -> TestClient:
    browser = TestClient(create_app(core), base_url=MVD)
    assert browser.post(SESSION, json={"token": token}, headers=ORIGIN).status_code == 200
    return browser


def _browser(core: Core, person_id: str) -> TestClient:
    """A session a passkey started (synthetic passkey row on a token it owns)."""
    token_id, _ = core.identities.issue_token(person_id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            ("pk_" + token_id, person_id, "cred-" + token_id, token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    browser = TestClient(create_app(core), base_url=MVD)
    browser.cookies.set(COOKIE, sid)
    return browser


def _acting(core: Core, estate: Estate) -> Principal:
    agent = core.identities.authenticate(estate.agent_token)
    assert agent is not None
    return core.standing.act_for(agent, "person-a")


class Estate:
    """A person, a keeper role filled by an agent, and a helper role to hand out."""

    def __init__(self, core: Core) -> None:
        self.person, self.person_token = _person(core)
        self.keeper = core.roles.create_role("keeper", by=self.person)
        for pattern in ("core.role.read", "core.role.manage"):
            core.permissions.grant_holder(self.keeper.holder, by=self.person, pattern=pattern)
        entity, assignment, token = core.roles.connect(
            self.keeper.id, "agent-a", by=self.person, days=30
        )
        assert token is not None
        self.agent, self.agent_token, self.assignment = entity, token, assignment
        self.helper = core.roles.create_role("helper", by=self.person)
        core.permissions.grant_holder(
            self.helper.holder, by=self.person, pattern="monitoring.status.read"
        )
        # Someone else to give the helper role (not made by the person).
        maker, _ = _person(core, "person-b")
        self.maker = maker
        self.other = core.identities.add("agent-b", Kind.AGENT)
        assert maker.id != self.person.id

    def stand_in(self, name: str = "person-a") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.agent_token}", "MVD-For": name}


def _order(core: Core, estate: Estate, actions: list[str] | None = None) -> dict[str, Any]:
    browser = _browser(core, estate.person.id)
    given = browser.post(
        f"{API}/standing-orders",
        json={
            "assignment": estate.assignment.id,
            "actions": actions or ["core.role.manage", "core.grant.manage"],
            "days": 30,
        },
        headers=ORIGIN,
    )
    assert given.status_code == 201, given.text
    return dict(given.json())


def test_with_an_order_the_agent_assigns_a_role_at_once_and_it_is_reported(
    core: Core, client: TestClient
) -> None:
    estate = Estate(core)
    # Without an order: the person must approve.
    asked = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": estate.other.id},
        headers={"Authorization": f"Bearer {estate.agent_token}"},
    )
    assert asked.status_code == 202, asked.text
    order = _order(core, estate)
    assert order["role_name"] == "keeper"
    done = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": estate.other.id},
        headers=estate.stand_in(),
    )
    assert done.status_code == 201, done.text
    assert [a.principal for a in core.roles.assignments(estate.helper.id)] == [estate.other.id]
    reports = core.approvals.reports(10)
    assert any(
        r["action"] == "core.role.manage" and f"order={order['id']}" in str(r["actor"])
        for r in reports
    )


def test_an_order_is_given_only_in_a_fresh_browser_session(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    with_token = client.post(
        f"{API}/standing-orders",
        json={"assignment": estate.assignment.id, "actions": ["core.role.manage"]},
        headers={"Authorization": f"Bearer {estate.person_token}"},
    )
    assert with_token.status_code == 403
    refused = _browser(core, estate.person.id).post(
        f"{API}/standing-orders",
        json={"assignment": estate.assignment.id, "actions": ["core.token.issue"]},
        headers=ORIGIN,
    )
    assert refused.status_code == 400
    # A session from a pasted token is not a strong sign-in.
    by_token = _token_browser(core, estate.person_token).post(
        f"{API}/standing-orders",
        json={"assignment": estate.assignment.id, "actions": ["core.role.manage"]},
        headers=ORIGIN,
    )
    assert by_token.status_code == 403


def test_an_order_never_widens_its_own_agent(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    to_itself = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": estate.agent.id},
        headers=estate.stand_in(),
    )
    assert to_itself.status_code == 400, to_itself.text
    assert "standing order" in to_itself.json()["detail"]
    own_role = client.post(
        f"{API}/estate/roles/{estate.keeper.id}/grants",
        json={"pattern": "monitoring.status.read"},
        headers=estate.stand_in(),
    )
    assert own_role.status_code == 400, own_role.text
    assert "standing order" in own_role.json()["detail"]
    own_role_out = client.post(
        f"{API}/estate/roles/{estate.keeper.id}/assignments",
        json={"principal": estate.other.id},
        headers=estate.stand_in(),
    )
    assert own_role_out.status_code == 400, own_role_out.text
    assert "standing order" in own_role_out.json()["detail"]
    patterns = [g.pattern for g in core.permissions.holder_grants(estate.keeper.holder)]
    assert patterns == ["core.role.read", "core.role.manage"]


def test_an_order_covers_its_actions_only(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate, ["core.role.manage"])
    grant = client.post(
        f"{API}/estate/roles/{estate.helper.id}/grants",
        json={"pattern": "monitoring.status.read"},
        headers=estate.stand_in(),
    )
    assert grant.status_code == 403, grant.text
    people = client.post(
        f"{API}/principals",
        json={"name": "agent-x", "kind": "agent"},
        headers=estate.stand_in(),
    )
    assert people.status_code == 403
    token = client.post(
        f"{API}/principals/{estate.other.id}/tokens",
        json={"label": "x"},
        headers=estate.stand_in(),
    )
    assert token.status_code == 403
    assert core.identities.by_name("agent-x") is None


def test_no_order_or_another_person_is_refused(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    for name in ("person-a", "person-b", "nobody"):
        refused = client.get(f"{API}/estate/roles", headers=estate.stand_in(name))
        assert refused.status_code == 403
        assert refused.json()["detail"]["code"] == "no_standing_order"
    _order(core, estate)
    assert client.get(f"{API}/estate/roles", headers=estate.stand_in()).status_code == 200
    assert client.get(f"{API}/estate/roles", headers=estate.stand_in("person-b")).status_code == 403


def test_ending_the_order_stops_it_and_only_its_person_ends_it(
    core: Core, client: TestClient
) -> None:
    estate = Estate(core)
    order = _order(core, estate)
    other_token = _person(core, "person-c")[1]
    refused = client.post(
        f"{API}/standing-orders/{order['id']}/end",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert refused.status_code == 404
    by_agent = client.post(f"{API}/standing-orders/{order['id']}/end", headers=estate.stand_in())
    assert by_agent.status_code == 403
    ended = client.post(
        f"{API}/standing-orders/{order['id']}/end",
        headers={"Authorization": f"Bearer {estate.person_token}"},
    )
    assert ended.status_code == 200
    assert ended.json()["live"] is False
    after = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": estate.other.id},
        headers=estate.stand_in(),
    )
    assert after.status_code == 403


def test_the_order_needs_the_person_to_still_hold_it_freely(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    grant = next(
        g for g in core.permissions.grants(estate.person) if g.pattern == "core.role.manage"
    )
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM grant_entry WHERE id = ?", (grant.id,))
    after = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": estate.other.id},
        headers=estate.stand_in(),
    )
    assert after.status_code == 403


def test_a_new_order_to_the_same_role_replaces_the_earlier_one(core: Core) -> None:
    estate = Estate(core)
    first = _order(core, estate)
    second = _order(core, estate, ["core.role.manage"])
    live = [o for o in core.standing.of_person(estate.person.id) if o.live]
    assert [o.id for o in live] == [second["id"]]
    assert first["id"] != second["id"]


def test_a_live_order_stays_listed_past_the_history_limit(core: Core) -> None:
    estate = Estate(core)
    kept = _order(core, estate)
    _, helping, _ = core.roles.connect(estate.helper.id, "agent-h", by=estate.person, days=30)
    for _ in range(55):
        core.standing.give(estate.person, helping.id, ["core.role.manage"], 30)
    listed = core.standing.of_person(estate.person.id)
    live = {o.id for o in listed if o.live}
    assert kept["id"] in live
    assert len(live) == 2
    assert len(listed) == 52


def test_an_order_never_loosens_or_revives_its_agent(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    strict = core.permissions.grant_holder(
        estate.keeper.holder, by=estate.person, pattern="monitoring.status.read", mode="approve"
    )
    _order(core, estate)
    loosen = client.put(
        f"{API}/grants/{strict.id}/mode", json={"mode": "free"}, headers=estate.stand_in()
    )
    assert loosen.status_code == 400, loosen.text
    assert "standing order" in loosen.json()["detail"]
    spare = core.roles.create_role("spare", by=estate.person)
    core.permissions.grant_holder(spare.holder, by=estate.person, pattern="core.role.read")
    core.roles.assign(spare.id, by=estate.maker, principal=estate.agent)
    core.roles.set_role_active(spare.id, False, by=estate.person)
    revive = client.put(
        f"{API}/estate/roles/{spare.id}/active",
        json={"active": True},
        headers=estate.stand_in(),
    )
    assert revive.status_code == 400, revive.text
    assert "standing order" in revive.json()["detail"]
    role = core.roles.role(spare.id)
    assert role is not None
    assert not role.active


def test_an_order_reaches_only_role_and_grant_routes(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    tokens = client.get(f"{API}/principals/{estate.person.id}/tokens", headers=estate.stand_in())
    assert tokens.status_code == 403
    assert tokens.json()["detail"]["code"] == "no_standing_order"
    for token in core.identities.tokens(estate.person.id):
        gone = client.delete(f"{API}/tokens/{token['id']}", headers=estate.stand_in())
        assert gone.status_code == 403
    assert client.get(f"{API}/standing-orders", headers=estate.stand_in()).status_code == 403
    assert client.get(f"{API}/estate/roles", headers=estate.stand_in()).status_code == 200


def test_only_the_order_s_person_renews_its_agent(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    with pytest.raises(RoleError, match="standing order"):
        core.roles.check_credential(
            estate.keeper.id, by=estate.maker, assignment_id=estate.assignment.id
        )
    core.roles.check_credential(
        estate.keeper.id, by=estate.person, assignment_id=estate.assignment.id
    )
    # Other agents in the role stay the business of whoever may hand it out.
    _, other, _ = core.roles.connect(estate.keeper.id, "agent-c", by=estate.maker, days=30)
    core.roles.check_credential(estate.keeper.id, by=estate.maker, assignment_id=other.id)


def test_an_order_goes_only_to_an_agent_you_connected(core: Core) -> None:
    estate = Estate(core)
    _, theirs, _ = core.roles.connect(estate.keeper.id, "agent-c", by=estate.maker, days=30)
    with pytest.raises(StandingError, match="connected yourself"):
        core.standing.give(estate.person, theirs.id, ["core.role.manage"], 30)


def test_another_agent_in_the_role_does_not_act_on_the_order(
    core: Core, client: TestClient
) -> None:
    estate = Estate(core)
    _, _, earlier = core.roles.connect(estate.keeper.id, "agent-c", by=estate.person, days=30)
    _order(core, estate)
    _, _, later = core.roles.connect(estate.keeper.id, "agent-d", by=estate.person, days=30)
    assert earlier is not None
    assert later is not None
    for token in (earlier, later):
        refused = client.get(
            f"{API}/estate/roles",
            headers={"Authorization": f"Bearer {token}", "MVD-For": "person-a"},
        )
        assert refused.status_code == 403


def test_an_order_never_strips_its_own_person(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    for grant in core.permissions.grants(estate.person):
        gone = client.delete(f"{API}/grants/{grant.id}", headers=estate.stand_in())
        assert gone.status_code in (400, 403), gone.text
    assert len(core.permissions.grants(estate.person)) >= 4


def test_an_order_never_widens_what_its_agent_made(core: Core, client: TestClient) -> None:
    estate = Estate(core)
    _order(core, estate)
    made = core.identities.add("agent-made", Kind.AGENT, created_by=estate.agent.id)
    granted = client.post(
        f"{API}/principals/{made.id}/grants",
        json={"pattern": "monitoring.status.read"},
        headers=estate.stand_in(),
    )
    assert granted.status_code == 400, granted.text
    with pytest.raises(RoleError, match="its agent made"):
        core.roles.assign(
            estate.helper.id,
            by=_acting(core, estate),
            principal=made,
        )


def test_an_order_never_loosens_or_removes_grants_of_what_its_agent_made(
    core: Core, client: TestClient
) -> None:
    estate = Estate(core)
    _order(core, estate)
    made = core.identities.add("agent-made", Kind.AGENT, created_by=estate.agent.id)
    strict = core.permissions.grant(
        made, by=estate.person, pattern="monitoring.status.read", mode="approve"
    )
    loosened = client.put(
        f"{API}/grants/{strict.id}/mode", json={"mode": "free"}, headers=estate.stand_in()
    )
    assert loosened.status_code in (400, 403), loosened.text
    gone = client.delete(f"{API}/grants/{strict.id}", headers=estate.stand_in())
    assert gone.status_code in (400, 403), gone.text
    assert [g.mode.value for g in core.permissions.grants(made)] == ["approve"]


def test_what_the_person_may_only_do_after_approval_is_outside_the_order(core: Core) -> None:
    estate = Estate(core)
    _order(core, estate)
    scope = f"role:{estate.helper.id}"
    core.permissions.grant(
        estate.person,
        by=estate.person,
        bootstrap=True,
        pattern="core.role.manage",
        scope=scope,
        mode="approve",
    )
    assert core.permissions.mode(estate.person, "core.role.manage", scope) == "approve"
    acting = _acting(core, estate)
    assert core.permissions.mode(acting, "core.role.manage") == "report"
    assert core.permissions.mode(acting, "core.role.manage", scope) is None


def test_an_order_never_takes_members_out_of_groups(core: Core) -> None:
    estate = Estate(core)
    _order(core, estate)
    group = core.roles.create_group("crew", by=estate.maker)
    with pytest.raises(RoleError, match="standing order"):
        core.roles.remove_member(group.id, estate.person.id, by=_acting(core, estate))
    with pytest.raises(RoleError, match="standing order"):
        core.roles.remove_from_umbrella(group.id, group.id, by=_acting(core, estate))


def test_an_order_names_an_agent_that_fills_a_role_now(core: Core) -> None:
    estate = Estate(core)
    with pytest.raises(StandingError, match="agent"):
        core.standing.give(estate.person, "a_missing", ["core.role.manage"], 30)
    core.roles.end_assignment(estate.assignment.id, by=estate.person)
    with pytest.raises(StandingError, match="agent"):
        core.standing.give(estate.person, estate.assignment.id, ["core.role.manage"], 30)


def test_an_order_gives_a_role_to_another_connection_of_the_person(
    core: Core, client: TestClient
) -> None:
    estate = Estate(core)
    _order(core, estate)
    watcher = core.roles.create_role("watcher", by=estate.person)
    core.permissions.grant_holder(
        watcher.holder, by=estate.person, pattern="monitoring.status.read"
    )
    other, _, _ = core.roles.connect(watcher.id, "agent-m", by=estate.person, days=30)
    given = client.post(
        f"{API}/estate/roles/{estate.helper.id}/assignments",
        json={"principal": other.id},
        headers=estate.stand_in(),
    )
    assert given.status_code == 201, given.text
