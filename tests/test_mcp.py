"""The MCP server at /mcp (ADR 0001 decision 6, ADR 0003 decision 9)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from older import as_before

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.mcp import FIELDS, RESERVED, run_tool, tools_of
from mvd.core.mcp import _schema as shown_schema
from mvd.core.permissions import Mode
from mvd.core.tools import Tool

MVD = "https://mvd.example.test"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _agent(core: Core, admin: Principal, *patterns: str) -> tuple[Principal, str]:
    agent = core.identities.add("agent-a", Kind.AGENT)
    for pattern in patterns:
        core.permissions.grant(agent, by=admin, pattern=pattern)
    return agent, core.identities.issue_token(agent.id, "t")[1]


def _rpc(
    client: TestClient, token: str | None, method: str, params: dict[str, Any] | None = None
) -> Any:
    headers = dict(HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def _names(answer: Any) -> set[str]:
    assert answer.status_code == 200, answer.text
    return {t["name"] for t in answer.json()["result"]["tools"]}


def test_no_token_no_server(core: Core, client: TestClient) -> None:
    assert _rpc(client, None, "tools/list").status_code == 401
    assert _rpc(client, "not-a-token", "tools/list").status_code == 401
    # A browser session cookie is never enough.
    answer = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**HEADERS, "Cookie": "mvd_session=x"},
    )
    assert answer.status_code == 401


def test_the_tool_list_follows_the_grants(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin)
    names = _names(_rpc(client, token, "tools/list"))
    # And with everybody: talking, with the files that go with a message.
    talking = {n for n in names if n.startswith(("hub_", "file_", "request_"))}
    assert "hub_start" in talking
    assert "request_create" not in talking
    assert names - talking == {"mvd_whoami", "mvd_my_requests", "mvd_search"}
    core.permissions.grant(
        core.identities.by_name("agent-a"),  # type: ignore[arg-type]
        by=admin,
        pattern="monitoring.status.read",
    )
    assert "monitoring_status" in _names(_rpc(client, token, "tools/list"))


def test_a_role_token_sees_the_tools_of_what_counts(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent, _ = _agent(core, admin, "core.audit.read")
    role = core.roles.create_role("watcher", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="monitoring.status.read")
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    token = core.identities.issue_token(agent.id, "r", assignment=assignment.id)[1]
    # The role and the single right of the agent itself add up (ADR 0028 decision 3).
    names = _names(_rpc(client, token, "tools/list"))
    assert {"monitoring_status", "core_audit_read"} <= names
    # What it was given before that, sleeps: then only the tools of the role.
    as_before(core.store)
    names = _names(_rpc(client, token, "tools/list"))
    assert "monitoring_status" in names
    assert "core_audit_read" not in names
    me = _rpc(client, token, "tools/call", {"name": "mvd_whoami", "arguments": {}}).json()
    assert me["result"]["structuredContent"]["role"] == "watcher"


def test_whoami_briefs_a_connection_on_its_roles(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent, plain = _agent(core, admin)
    role = core.roles.create_role("watcher", by=admin, description="Watches the checks")
    core.roles.brief_role(role.id, by=admin, briefing="Report to person-a once a day.")
    other = core.roles.create_role("writer", by=admin)
    core.roles.brief_role(other.id, by=admin, briefing="Not for the watcher.")
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    token = core.identities.issue_token(agent.id, "r", assignment=assignment.id)[1]
    call = {"name": "mvd_whoami", "arguments": {}}
    me = _rpc(client, token, "tools/call", call).json()["result"]["structuredContent"]
    # Given in the test itself, so MVD does not show it as anybody's decision.
    [mine] = me["roles"]
    assert mine.pop("given_at")
    assert me["roles"] == [
        {
            "given_by": "person:admin",
            "how": "not_recorded",
            "confirmed_at": None,
            "name": "watcher",
            "description": "Watches the checks",
            "briefing": "Report to person-a once a day.",
        }
    ]
    assert "mvd_whoami" in me["guide"]
    # Without a role there is nothing to brief on, and no other role's briefing leaks.
    bare = _rpc(client, plain, "tools/call", call).json()["result"]["structuredContent"]
    assert bare["roles"] == []
    # The server says where to start, to every client that connects.
    hello = _rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    ).json()
    assert "mvd_whoami" in hello["result"]["instructions"]


def test_a_connection_writes_what_a_role_is_told_when_its_role_may(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    agent, _ = _agent(core, admin)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.brief")
    role = core.roles.create_role("watcher", by=admin)
    other = core.roles.create_role("writer", by=admin)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    token = core.identities.issue_token(agent.id, "r", assignment=assignment.id)[1]

    def tell(role_id: str, text: str) -> dict[str, Any]:
        call = {"name": "core_role_tell", "arguments": {"role_id": role_id, "briefing": text}}
        found: dict[str, Any] = _rpc(client, token, "tools/call", call).json()["result"]
        return found

    # Not without the right, which the right to manage roles does not bring along.
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.manage")
    assert tell(other.id, "x")["isError"] is True
    # A wildcard does not bring it, and a grant that waits for an approval writes nothing
    # and leaves no text in a request.
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.*")
    assert tell(other.id, "x")["isError"] is True
    waiting = core.permissions.grant_holder(
        role.holder, by=admin, pattern="core.role.brief", mode=Mode.APPROVE
    )
    assert tell(other.id, "Kept out of requests.")["isError"] is True
    assert "Kept out of requests" not in str(core.approvals.history(20))
    core.permissions.revoke_holder(waiting.id)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.brief")
    # Without the text nothing is cleared by accident.
    bare = {"name": "core_role_tell", "arguments": {"role_id": other.id}}
    assert _rpc(client, token, "tools/call", bare).json()["result"]["isError"] is True
    assert tell("r" * 1500, "x")["isError"] is True
    # Then at once, for another role and for the one it fills: setting up, no approval.
    assert tell(other.id, "Write in the general room.")["structuredContent"]["briefing"]
    assert tell(role.id, "Report once a day.")["structuredContent"]["briefing"]
    assert core.roles.role(role.id).briefing == "Report once a day."  # type: ignore[union-attr]
    whoami = {"name": "mvd_whoami", "arguments": {}}
    me = _rpc(client, token, "tools/call", whoami).json()["result"]["structuredContent"]
    assert me["roles"][0]["briefing"] == "Report once a day."
    entry = core.audit.recent(1)[0]
    assert entry.action == "core.role.brief"
    assert "Report once" not in str(entry)
    # A person hears of it afterwards, without the text.
    with core.store.reading() as conn:
        reports = conn.execute("SELECT * FROM report_entry").fetchall()
    assert any("core.role.brief" in str(tuple(r)) for r in reports)
    assert "Report once" not in str([tuple(r) for r in reports])
    # The built-in role is told by MVD itself, and too long a text is refused.
    fixed = next(r for r in core.roles.roles() if r.name == "concierge")
    assert tell(fixed.id, "x")["isError"] is True
    assert tell(other.id, "x" * 8001)["isError"] is True


def test_the_right_to_brief_for_one_role_reads_and_writes_that_role(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.brief")
    one, other = (core.roles.create_role(name, by=admin) for name in ("watcher", "writer"))
    for role in (one, other):
        core.roles.brief_role(role.id, by=admin, briefing=f"For {role.name}.")
    agent, token = _agent(core, admin, "core.role.read")
    core.permissions.grant(agent, by=admin, pattern="core.role.brief", scope=f"role:{one.id}")
    narrow = core.identities.issue_token(
        agent.id, "n", restriction=Restriction(("core.role.read", "core.role.brief"))
    )[1]

    def post(key: str, role_id: str, body: dict[str, str]) -> int:
        return client.post(
            f"/api/core/estate/roles/{role_id}/briefing",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
        ).status_code

    def read(key: str) -> dict[str, str]:
        found = client.get(
            "/api/core/estate/roles", headers={"Authorization": f"Bearer {key}"}
        ).json()
        return {r["name"]: r["briefing"] for r in found if "briefing" in r}

    assert read(token) == {"watcher": "For watcher."}
    assert post(token, one.id, {"briefing": "New."}) == 200
    assert post(token, other.id, {"briefing": "New."}) == 403
    call = {"name": "core_role_tell", "arguments": {"role_id": one.id, "briefing": "New."}}
    answer = _rpc(client, token, "tools/call", call).json()["result"]["structuredContent"]
    assert set(answer) == {"id", "name", "briefing"}
    # What is no id of a role is not looked up and does not reach the log.
    assert post(token, f"{one.id} approval=x", {"briefing": "New."}) == 404
    assert "approval=x" not in str(core.audit.recent(5))
    # A forgotten or misspelt field clears nothing.
    assert post(token, one.id, {}) == 422
    assert post(token, one.id, {"briefing": "x", "text": "y"}) == 422
    # A narrowed key writes nothing, reads no briefing and is not shown the tool.
    assert post(narrow, one.id, {"briefing": "Narrow."}) == 400
    assert read(narrow) == {}
    assert "core_role_tell" in _names(_rpc(client, token, "tools/list"))
    assert "core_role_tell" not in _names(_rpc(client, narrow, "tools/list"))
    assert core.roles.role(one.id).briefing == "New."  # type: ignore[union-attr]
    # Nor is a person: that one has the page.
    person = core.identities.issue_token(admin.id, "p")[1]
    assert "core_role_tell" not in _names(_rpc(client, person, "tools/list"))


def test_every_call_is_checked_not_only_the_list(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin)
    answer = _rpc(client, token, "tools/call", {"name": "core_audit_read", "arguments": {}})
    result = answer.json()["result"]
    assert result["isError"] is True
    assert "not allowed" in result["content"][0]["text"]
    denied = [e for e in core.audit.entries() if e.outcome == "denied"]
    assert any(e.action == "core.audit.read" and e.actor == "agent:agent-a" for e in denied)


def test_a_call_runs_through_perform(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin, "core.audit.read")
    answer = _rpc(
        client, token, "tools/call", {"name": "core_audit_read", "arguments": {"limit": 3}}
    )
    result = answer.json()["result"]
    assert result.get("isError") is not True
    assert isinstance(result["structuredContent"]["result"], list)


def test_an_unknown_tool_is_a_protocol_error(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin)
    answer = _rpc(client, token, "tools/call", {"name": "nope", "arguments": {}}).json()
    assert "error" in answer


def test_a_foreign_origin_is_refused(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin)
    answer = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**HEADERS, "Authorization": f"Bearer {token}", "Origin": "https://evil.test"},
    )
    assert answer.status_code == 403


def test_tool_names_are_unique_and_name_known_actions(core: Core) -> None:
    tools = tools_of(core)
    assert {"mvd_whoami", "monitoring_status", "monitoring_incident_close"} <= set(tools)
    write = tools["monitoring_incident_close"]
    assert not write.read_only


def test_the_list_of_tools_stays_small(core: Core) -> None:
    """Every tool goes along in every conversation of an AI (ADR 0027 decision 39): about four
    characters are one token. A tool too many is a reason to shorten, not to raise the number."""
    listed = [
        {"name": t.name, "description": t.description, "inputSchema": shown_schema(t)}
        for t in tools_of(core).values()
    ]
    assert len(json.dumps(listed, separators=(",", ":"), ensure_ascii=False)) <= 90_000


def test_the_shared_fields_are_explained_once(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin, "monitoring.incident.close")
    tools = _rpc(client, token, "tools/list").json()["result"]["tools"]
    [close] = [t for t in tools if t["name"] == "monitoring_incident_close"]
    for field in RESERVED:
        assert set(close["inputSchema"]["properties"][field]) == {"type"}
        assert field in FIELDS
    me = _rpc(client, token, "tools/call", {"name": "mvd_whoami", "arguments": {}}).json()
    assert FIELDS in me["result"]["structuredContent"]["guide"]
    hello = {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    }
    said = _rpc(client, token, "initialize", hello).json()["result"]["instructions"]
    assert FIELDS in said


def test_a_schema_loses_only_what_says_nothing() -> None:
    given = {
        "type": "object",
        "title": "Model",
        "properties": {
            "title": {"type": "string", "title": "Title"},
            "days": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
            "loud": {"type": "boolean", "default": False},
        },
        "required": ["title"],
    }
    assert shown_schema(Tool("x", "x", lambda *_: None, schema=given)) == {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "days": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "loud": {"type": "boolean", "default": False},
        },
        "required": ["title"],
    }


# -- modes over MCP: the reserved arguments ------------------------------------


def _make_principal_tool(core: Core) -> Tool:
    def make(who: Principal, args: Mapping[str, Any]) -> dict[str, str]:
        def run() -> dict[str, str]:
            return {"id": core.identities.add(str(args["name"]), Kind.AGENT).id}

        return core.perform(who, "core.principal.manage", run)

    return Tool("make", "test", make, action="core.principal.manage", read_only=False)


def test_approve_mode_over_mcp_binds_the_exact_call(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    tool = _make_principal_tool(core)
    asked = run_tool(core, agent, tool, {"name": "agent-x"})
    assert asked.is_error
    approval = asked.structured_content["approval"]
    core.approvals.decide(approval, admin, approve=True)
    other = run_tool(core, agent, tool, {"name": "agent-y", "mvd_approval": approval})
    assert other.is_error
    done = run_tool(core, agent, tool, {"name": "agent-x", "mvd_approval": approval})
    assert not done.is_error
    assert core.identities.by_name("agent-x") is not None


def test_a_proposal_over_mcp_runs_once_approved(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("concierge", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.principal.manage")
    concierge_ai = core.identities.add("concierge-ai", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=concierge_ai)
    concierge = core.identities.authenticate(
        core.identities.issue_token(concierge_ai.id, "t", assignment=assignment.id)[1]
    )
    assert concierge is not None
    agent = core.identities.add("agent-a", Kind.AGENT)
    tool = _make_principal_tool(core)
    refused = run_tool(core, agent, tool, {"name": "agent-x"})
    assert refused.is_error
    assert refused.structured_content is None
    filed = run_tool(core, agent, tool, {"name": "agent-x", "mvd_propose": True})
    proposal = filed.structured_content["proposal"]
    core.proposals.decide(proposal, concierge, "approve")
    done = run_tool(core, agent, tool, {"name": "agent-x", "mvd_proposal": proposal})
    assert not done.is_error


def test_a_domain_tool_through_the_web_layer_keeps_the_structured_answer(core: Core) -> None:
    from mvd.core import web

    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)

    def make(who: Principal, args: Mapping[str, Any]) -> dict[str, str]:
        made = web.perform(
            core,
            who,
            "core.principal.manage",
            lambda: core.identities.add(str(args["name"]), Kind.AGENT),
        )
        return {"id": made.id}

    tool = Tool("make", "test", make, action="core.principal.manage", read_only=False)
    asked = run_tool(core, agent, tool, {"name": "agent-x"})
    assert asked.is_error
    assert asked.structured_content["status"] == "approval_required"
    assert asked.structured_content["approval"].startswith("ap_")


def test_failed_sign_ins_never_block_a_valid_token(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _agent(core, admin)
    for _ in range(40):
        _rpc(client, "wrong-token", "tools/list")
    assert _rpc(client, "wrong-token", "tools/list").status_code == 429
    assert _rpc(client, token, "tools/list").status_code == 200


def test_a_long_call_can_check_its_credential_again(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.core import mcp

    admin = _admin(core)
    agent, token = _agent(core, admin)
    token_id = core.identities.tokens(agent.id)[0]["id"]
    seen: list[bool] = []
    original = mcp.run_tool

    def watching(*args: Any, **kwargs: Any) -> Any:
        seen.append(mcp.credential_still_valid())
        assert token_id is not None
        core.identities.revoke_token(token_id)
        seen.append(mcp.credential_still_valid())
        return original(*args, **kwargs)

    monkeypatch.setattr(mcp, "run_tool", watching)
    _rpc(client, token, "tools/call", {"name": "mvd_whoami", "arguments": {}})
    assert seen == [True, False]
    # Outside an MCP call there is nothing to check here.
    assert mcp.credential_still_valid() is True
