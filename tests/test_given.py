"""Who gave a right, when and how (``mvd.core.given``), and what an agent sees of it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd import cli
from mvd.app import build_core, create_app
from mvd.core import given, own_rights
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Holder, Mode

MVD = "https://mvd.example.test"
READ = "monitoring.status.read"
BRIEF = "core.role.brief"
MANAGE = ("core.grant.manage", "core.role.manage", BRIEF)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def person(core: Core, name: str) -> tuple[Principal, dict[str, str]]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in MANAGE:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def ok(answer: Any) -> Any:
    assert answer.status_code < 300, answer.text
    return answer.json()


def give(client: TestClient, me: dict[str, str], role: str, pattern: str, **more: Any) -> str:
    path = f"/api/core/estate/roles/{role}/grants"
    return str(ok(client.post(path, json={"pattern": pattern, **more}, headers=me))["id"])


def connect(client: TestClient, me: dict[str, str], role: str, name: str) -> dict[str, str]:
    path = f"/api/core/estate/roles/{role}/connections"
    token = ok(client.post(path, json={"name": name}, headers=me))["token"]
    return {"Authorization": f"Bearer {token}"}


def rights(client: TestClient, agent: dict[str, str]) -> list[dict[str, Any]]:
    return list(ok(client.get("/api/core/me/rights", headers=agent))["rights"])


def on_server(core: Core, who: Principal, role: str, pattern: str) -> str:
    """As ``mvd operator role --admin NAME --grant`` does."""
    with given.giving(given.Way.SERVER, who.id):
        made = core.perform(
            who,
            "core.grant.manage",
            lambda: core.permissions.grant_holder(Holder("role", role), by=who, pattern=pattern),
            scope=f"role:{role}",
        )
    return made.id


def test_a_right_the_person_gave_signed_in_is_their_decision(
    core: Core, client: TestClient
) -> None:
    _, me = person(core, "person-a")
    role = ok(client.post("/api/core/estate/roles", json={"name": "watcher"}, headers=me))["id"]
    give(client, me, role, READ, scope="check:site-a", mode="report")
    agent = connect(client, me, role, "agent-a")
    [one] = rights(client, agent)
    assert one["patterns"] == [READ]
    assert (one["role"], one["scope"], one["mode"]) == ("watcher", "check:site-a", "report")
    assert (one["how"], one["given_by"]) == ("session", "person:person-a")
    assert one["given_at"]
    assert one["decided_by_person"] is True
    # The same in the one call an agent starts with.
    call = {"name": "mvd_whoami", "arguments": {}}
    told = ok(
        client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={
                **agent,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
        )
    )["result"]["structuredContent"]
    assert told["rights"] == [one]
    assert told["roles"][0]["how"] == "session"
    assert "decided_by_person" in told["guide"]


def test_a_right_from_the_operator_command_waits_for_the_persons_yes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, key = tmp_path / "data", tmp_path / "key"
    env = {"MVD_LANG": "en"}

    def operator(*args: str) -> None:
        base = ["operator", args[0], "--data", str(data), "--admin", "admin-a"]
        assert cli.main([*base, *args[1:]], env) == 0

    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], env) == 0
    operator("role", "--name", "watcher", "--grant", READ)
    operator("connect", "--role", "watcher", "--agent", "agent-a", "--token-file", str(key))
    capsys.readouterr()
    core = build_core(data, origins=[MVD])
    try:
        with TestClient(create_app(core), base_url=MVD) as client:
            agent = {"Authorization": f"Bearer {key.read_text().strip()}"}
            [one] = rights(client, agent)
            assert (one["how"], one["given_by"]) == ("server", "person:admin-a")
            assert one["confirmed_at"] is None
            assert one["decided_by_person"] is False
            # It works all the same.
            may = set(ok(client.get("/api/core/me", headers=agent))["actions"])
            assert may - {a.name for a in core.actions if a.everyone} == {READ}

            admin = core.identities.by_name("admin-a")
            assert admin is not None
            bearer = {
                "Authorization": f"Bearer {core.identities.issue_token(admin.id, 't')[1]}",
            }
            me = strong_headers(core, core.identities.issue_token(admin.id, "s")[1])
            # One item for the role, with the agent that got it; not the person's own rights.
            [item] = ok(client.get("/api/core/given", headers=me))["to_confirm"]
            assert (item["kind"], item["name"]) == ("role", "watcher")
            assert [r["pattern"] for r in item["rights"]] == [READ]
            assert item["filled"] == [{"name": "agent-a", "new": True}]
            yes = {"holder": item["holder"], "state": item["state"]}
            # Not with a token, not by the agent, and the agent sees no list.
            path = "/api/core/given/confirm"
            assert client.post(path, json=yes, headers=bearer).status_code in (401, 403)
            assert client.post(path, json=yes, headers=agent).status_code in (401, 403)
            assert ok(client.get("/api/core/given", headers=agent)) == {"to_confirm": []}
            assert rights(client, agent)[0]["decided_by_person"] is False

            assert ok(client.post(path, json=yes, headers=me)) == {"confirmed": 2}
            [one] = rights(client, agent)
            assert one["how"] == "server"
            assert one["confirmed_at"]
            assert one["decided_by_person"] is True
            assert ok(client.get("/api/core/given", headers=me)) == {"to_confirm": []}
            assert client.post(path, json=yes, headers=me).status_code == 409
            assert "confirm given on the server" in core.audit.recent(1)[0].target
    finally:
        core.store.close()


def test_a_yes_covers_only_what_the_person_saw(core: Core, client: TestClient) -> None:
    who, me = person(core, "person-a")
    other, them = person(core, "person-b")
    role = core.roles.create_role("watcher", by=who).id
    first = on_server(core, who, role, READ)
    [item] = ok(client.get("/api/core/given", headers=me))["to_confirm"]
    yes = {"holder": item["holder"], "state": item["state"]}
    # Nobody else sees or confirms what carries this person's name.
    assert ok(client.get("/api/core/given", headers=them)) == {"to_confirm": []}
    assert client.post("/api/core/given/confirm", json=yes, headers=them).status_code == 409
    # Another right, or another agent in the role, since the page was read: look again.
    second = on_server(core, who, role, "core.audit.read")
    assert client.post("/api/core/given/confirm", json=yes, headers=me).status_code == 409
    core.permissions.revoke_holder(second)
    core.roles.assign(role, by=other, principal=core.identities.add("agent-a", Kind.AGENT))
    assert client.post("/api/core/given/confirm", json=yes, headers=me).status_code == 409
    [item] = ok(client.get("/api/core/given", headers=me))["to_confirm"]
    assert item["filled"] == [{"name": "agent-a", "new": False}]
    yes["state"] = item["state"]
    assert ok(client.post("/api/core/given/confirm", json=yes, headers=me)) == {"confirmed": 1}
    # What is gone leaves nothing behind.
    core.permissions.revoke_holder(first)
    with core.store.reading() as conn:
        assert given.of(conn, first) is None


def test_the_role_itself_must_be_given_by_a_person_too(core: Core, client: TestClient) -> None:
    who, me = person(core, "person-a")
    role = core.roles.create_role("watcher", by=who).id
    early = core.identities.add("agent-a", Kind.AGENT)
    late = core.identities.add("agent-b", Kind.AGENT)

    def acting(agent: Principal, assignment: str) -> dict[str, str]:
        token = core.identities.issue_token(agent.id, "r", assignment=assignment)[1]
        return {"Authorization": f"Bearer {token}"}

    # Not recorded, but there when the person gave the role the right.
    before = acting(early, core.roles.assign(role, by=who, principal=early).id)
    give(client, me, role, READ)
    # Put in the role on the server afterwards: the person never decided that.
    with given.giving(given.Way.SERVER, who.id):
        after = acting(late, core.roles.assign(role, by=who, principal=late).id)
    assert rights(client, before)[0]["decided_by_person"] is True
    assert rights(client, after)[0]["how"] == "session"
    assert rights(client, after)[0]["decided_by_person"] is False
    # Another right, or another mode, is no decision on who fills the role either.
    give(client, me, role, "core.audit.read")
    for grant in core.permissions.holder_grants(Holder("role", role)):
        path = f"/api/core/grants/{grant.id}/mode"
        ok(client.put(path, json={"mode": "report"}, headers=me))
    assert [r["how"] for r in rights(client, after)] == ["session", "session"]
    assert not any(r["decided_by_person"] for r in rights(client, after))
    assert all(r["decided_by_person"] for r in rights(client, before))
    [item] = ok(client.get("/api/core/given", headers=me))["to_confirm"]
    assert item["rights"] == []
    yes = {"holder": item["holder"], "state": item["state"]}
    ok(client.post("/api/core/given/confirm", json=yes, headers=me))
    assert rights(client, after)[0]["decided_by_person"] is True


def test_an_approval_names_who_approved_and_a_mode_is_a_new_decision(
    core: Core, client: TestClient
) -> None:
    who, me = person(core, "person-a")
    helper = core.identities.add("agent-h", Kind.AGENT)
    for action in ("core.grant.manage", READ):
        core.permissions.grant(helper, by=who, pattern=action)
    asks = {"Authorization": f"Bearer {core.identities.issue_token(helper.id, 't')[1]}"}
    agent = core.identities.add("agent-a", Kind.AGENT)
    reads = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
    path, body = f"/api/core/principals/{agent.id}/grants", {"pattern": READ}
    waits = client.post(path, json=body, headers=asks)
    assert waits.status_code == 202
    approval = waits.json()["detail"]["approval"]
    ok(client.post(f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers=me))
    grant = ok(client.post(path, json=body, headers={**asks, "MVD-Approval": approval}))["id"]
    [one] = rights(client, reads)
    assert (one["how"], one["given_by"]) == ("approval", "person:person-a")
    assert one["decided_by_person"] is True
    # Changed by a path that does not say how: no longer shown as anyone's decision.
    core.permissions.set_mode(grant, Mode.REPORT, by=who)
    [one] = rights(client, reads)
    assert (one["how"], one["decided_by_person"]) == ("not_recorded", False)
    ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": "free"}, headers=me))
    [one] = rights(client, reads)
    assert (one["how"], one["decided_by_person"]) == ("not_recorded", False)
    # A change the person makes to what they gave is theirs too.
    ok(client.delete(f"/api/core/grants/{grant}", headers=me))
    path = f"/api/core/principals/{agent.id}/grants"
    grant = ok(client.post(path, json=body, headers=me))["id"]
    ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": "report"}, headers=me))
    [one] = rights(client, reads)
    assert (one["how"], one["mode"], one["decided_by_person"]) == ("session", "report", True)


def test_what_mvd_cannot_show_is_nobodys_decision(core: Core, client: TestClient) -> None:
    who, _ = person(core, "person-a")
    agent = core.identities.add("agent-a", Kind.AGENT)
    reads = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
    core.permissions.grant(agent, by=who, pattern=READ)
    role = core.roles.create_role("team", by=who)
    core.roles.assign(role.id, by=who, principal=agent)
    with given.giving(given.Way.SESSION, who.id):
        core.permissions.grant_holder(role.holder, by=who, pattern="core.audit.read")
    # The role was there when a person decided to give it a right; the single right only reads as
    # from before.
    through, old = rights(client, reads)
    assert (old["role"], old["how"], old["decided_by_person"]) == (None, "not_recorded", False)
    assert (through["role"], through["how"]) == ("team", "session")
    assert through["decided_by_person"] is True
    # Nobody reads another one's rights as their own.
    narrowed = Principal(agent.id, agent.name, agent.kind, True, Restriction((READ,), "check:a"))
    assert own_rights.rights(core.permissions, narrowed)["limit"]["scope"] == "check:a"
    elsewhere = Principal(agent.id, agent.name, agent.kind, True, Restriction(("tasks.*",)))
    assert own_rights.rights(core.permissions, elsewhere)["rights"] == []
    for_person = core.on_behalf(who.id, "agent:agent-a")
    assert for_person is not None
    assert own_rights.rights(core.permissions, for_person)["rights"] == []


def test_an_agent_under_an_order_does_not_decide_for_the_person(core: Core) -> None:
    from mvd.core.approvals import RequestContext
    from mvd.core.context import _decided
    from mvd.core.identity import Standing

    who, _ = person(core, "person-a")
    context = RequestContext("d", "POST /x", strong=who.id)
    assert _decided(who, context, None, "") == (given.Way.SESSION, who.id)
    ordered = Principal(
        who.id, who.name, who.kind, True, standing=Standing("so_1", "p_1", "agent:a", ())
    )
    assert _decided(ordered, context, None, "") == (given.Way.ORDER, who.id)
    at = "2026-01-01T00:00:00+00:00"
    assert given.Given(given.Way.ORDER, who.id, at).decided_at is None
    # A person who came without a strong sign-in, or runs on somebody's proposal.
    assert _decided(who, RequestContext("d", "POST /x"), None, "") == (None, None)
    assert _decided(who, context, None, "person:person-b") == (None, None)


def test_a_mode_change_does_not_decide_who_fills_an_unrecorded_role(
    core: Core, client: TestClient
) -> None:
    who, me = person(core, "person-a")
    role = core.roles.create_role("watcher", by=who).id
    grant = give(client, me, role, READ)
    agent = core.identities.add("agent-a", Kind.AGENT)
    held = core.roles.assign(role, by=who, principal=agent).id
    token = core.identities.issue_token(agent.id, "r", assignment=held)[1]
    reads = {"Authorization": f"Bearer {token}"}
    assert rights(client, reads)[0]["decided_by_person"] is False
    ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": "report"}, headers=me))
    assert rights(client, reads)[0]["decided_by_person"] is False


@pytest.mark.parametrize("server", [True, False])
def test_a_mode_change_does_not_make_the_giving_a_persons_decision(
    core: Core, client: TestClient, server: bool
) -> None:
    who, me = person(core, "person-a")
    role = core.roles.create_role("watcher", by=who).id
    agent = core.identities.add("agent-a", Kind.AGENT)
    held = core.roles.assign(role, by=who, principal=agent).id  # not recorded, and first
    token = core.identities.issue_token(agent.id, "r", assignment=held)[1]
    reads = {"Authorization": f"Bearer {token}"}
    how = "server" if server else "not_recorded"
    if server:
        grant = on_server(core, who, role, READ)
    else:
        grant = core.permissions.grant_holder(Holder("role", role), by=who, pattern=READ).id
    for mode in ("report", "free"):
        ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": mode}, headers=me))
        [one] = rights(client, reads)
        assert (one["how"], one["decided_by_person"]) == (how, False)
    # The same for a right of the agent itself, and for a role the person put it in.
    with given.giving(given.Way.SERVER if server else None, who.id):
        own = core.permissions.grant(agent, by=who, pattern=READ).id
    ok(client.put(f"/api/core/grants/{own}/mode", json={"mode": "report"}, headers=me))
    itself = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
    [one] = [r for r in rights(client, itself) if r["role"] is None]  # beside that of its role
    assert (one["how"], one["decided_by_person"]) == (how, False)
    joined = connect(client, me, role, "agent-b")
    ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": "report"}, headers=me))
    [one] = rights(client, joined)
    assert (one["how"], one["decided_by_person"]) == (how, False)
    # What came from the server still waits for the yes.
    waits = ok(client.get("/api/core/given", headers=me))["to_confirm"]
    assert len(waits) == (2 if server else 0)


def test_a_yes_still_holds_after_a_mode_change(core: Core, client: TestClient) -> None:
    who, me = person(core, "person-a")
    role = core.roles.create_role("watcher", by=who).id
    agent = core.identities.add("agent-a", Kind.AGENT)
    held = core.roles.assign(role, by=who, principal=agent).id
    token = core.identities.issue_token(agent.id, "r", assignment=held)[1]
    grant = on_server(core, who, role, READ)
    [item] = ok(client.get("/api/core/given", headers=me))["to_confirm"]
    yes = {"holder": item["holder"], "state": item["state"]}
    ok(client.post("/api/core/given/confirm", json=yes, headers=me))
    ok(client.put(f"/api/core/grants/{grant}/mode", json={"mode": "report"}, headers=me))
    [one] = rights(client, {"Authorization": f"Bearer {token}"})
    assert (one["how"], one["mode"], one["decided_by_person"]) == ("session", "report", True)
