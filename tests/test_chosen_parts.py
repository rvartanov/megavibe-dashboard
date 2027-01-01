"""What a connection sees of MVD itself (ADR 0027 decisions 33 and 34). Made-up data only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_agent_tokens import (
    MVD,
    _admin,
    _allow,
    _ask,
    _introspect,
    _role_token,
    _service,
    client,
    core,
)
from test_files import key
from test_mcp import _names, _rpc

from mvd.app import build_core, create_app
from mvd.core import choices
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import ALWAYS, McpServer, _caller, instructed, run_tool, tools_of
from mvd.core.permissions import Mode
from mvd.core.sessions import SessionError
from mvd.core.standing import HEADER as STANDING_HEADER

__all__ = ["client", "core", "key"]
ALL = ("tasks.*", "docs.*", "monitoring.*", "communication.*", "core.principal.read")


@pytest.fixture
def boss(core: Core) -> dict[str, str]:
    return strong_headers(core, core.identities.issue_token(_admin(core).id, "t")[1])


def _agent(core: Core, *patterns: str, name: str = "agent-a") -> tuple[Principal, str, str]:
    who = core.identities.add(name, Kind.AGENT)
    for pattern in patterns or ALL:
        core.permissions.grant(who, by=_admin(core), pattern=pattern)
    key, token, *_ = core.identities.issue_token(who.id, "t")
    return who, key, token


def _put(client: TestClient, boss: dict[str, str], key: str, places: list[str] | None) -> Any:
    return client.put(f"/api/core/tokens/{key}/choice", json={"places": places}, headers=boss)


def _choose(client: TestClient, boss: dict[str, str], key: str, *places: str) -> None:
    done = _put(client, boss, key, list(places))
    assert done.status_code == 200, done.text
    assert done.json() == {"places": sorted(places)}


def _list(client: TestClient, token: str) -> set[str]:
    return _names(_rpc(client, token, "tools/list"))


def _call(client: TestClient, token: str, name: str, **arguments: Any) -> dict[str, Any]:
    sent = {"name": name, "arguments": arguments}
    return dict(_rpc(client, token, "tools/call", sent).json())


def _said(answer: dict[str, Any]) -> Any:
    assert not answer["result"].get("isError"), answer
    return answer["result"]["structuredContent"]


def test_without_a_choice_nothing_changes(core: Core, client: TestClient) -> None:
    _, _, token = _agent(core)
    found = _list(client, token)
    assert {"task_list", "hb_search", "monitoring_status", "mvd_search"} <= found
    assert "chosen" not in _said(_call(client, token, "mvd_whoami"))
    assert client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"}).is_success


def test_a_part_and_a_single_tool(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    _, key, token = _agent(core)
    before = _list(client, token)
    _choose(client, boss, key, "part:tasks", "part:docs/hb_search")
    tasks = {n for n in before if tools_of(core)[n].place.startswith("part:tasks/")}
    assert _list(client, token) == tasks | {"hb_search"} | ALWAYS
    assert "error" not in _call(client, token, "task_list")
    # Not there at all: the same answer as for a tool that does not exist.
    for gone in ("hb_read", "monitoring_status", "mvd_search"):
        answer = _call(client, token, gone)
        assert answer["error"]["message"] == f"unknown tool {gone}"
    # It is taken away at the next call.
    _choose(client, boss, key, "part:docs/hb_search")
    assert "error" in _call(client, token, "task_list")
    # Nothing is a choice as well, and None is everything again.
    _choose(client, boss, key)
    assert _list(client, token) == ALWAYS
    assert _put(client, boss, key, None).json() == {"places": None}
    assert _list(client, token) == before


def test_a_choice_gives_no_right(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    _, key, token = _agent(core, "tasks.task.read")
    _choose(client, boss, key, "part:tasks", "part:monitoring")
    found = _list(client, token)
    assert "task_list" in found
    assert not {"task_create", "monitoring_status"} & found


def test_every_right_follows_it(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    """Not only the list of tools: what one tool reaches in another part is closed as well."""
    who, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks")
    found = core.identities.lookup(token)
    assert found is not None
    narrow = found[1]
    allowed = core.permissions.allowed
    assert allowed(narrow, "tasks.task.read", "board:x")
    assert allowed(who, "docs.page.read")
    assert not allowed(narrow, "docs.page.read")
    # Also what everybody may do without a right.
    assert allowed(who, "communication.conversation.read", "conversation:x")
    assert not allowed(narrow, "communication.conversation.read", "conversation:x")
    assert {a.partition(".")[0] for a in core.permissions.allowed_actions(narrow)} == {"tasks"}


def test_the_search_keeps_to_whole_parts(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, token = _agent(core)

    def kinds() -> set[str]:
        return {k["kind"] for k in _said(_call(client, token, "mvd_search", q="x"))["kinds"]}

    everything = kinds()
    _choose(client, boss, key, "part:core/mvd_search", "part:tasks", "part:docs/hb_read")
    assert kinds() == {"task"} < everything


def test_who_am_i_names_what_was_chosen(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, token = _agent(core)
    _choose(client, boss, key, "part:monitoring/monitoring_status")
    me = _said(_call(client, token, "mvd_whoami"))
    assert me["chosen"] == ["part:monitoring/monitoring_status"]
    assert me["actions"] == ["monitoring.status.read"]
    assert [r["patterns"] for r in me["rights"]] == [["monitoring.*"]]
    assert "A person chose" in me["guide"]


def test_its_own_requests_of_the_chosen_tools_only(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    who, key, token = _agent(core, "monitoring.status.read")
    for action in ("tasks.task.create", "monitoring.incident.close"):
        core.permissions.grant(who, by=_admin(core), pattern=action, mode=Mode.APPROVE)
    asked_first = _call(client, token, "monitoring_incident_close", incident=1, reason="x")
    assert asked_first["result"]["structuredContent"]["status"] == "approval_required", asked_first
    asked = _said(_call(client, token, "mvd_my_requests"))["approvals"]
    assert [a["action"] for a in asked] == ["monitoring.incident.close"]
    _choose(client, boss, key, "part:tasks")
    assert _said(_call(client, token, "mvd_my_requests"))["approvals"] == []
    _choose(client, boss, key, "part:monitoring")
    assert len(_said(_call(client, token, "mvd_my_requests"))["approvals"]) == 1


def test_a_key_with_a_choice_works_only_over_mcp(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, token = _agent(core)
    other = core.identities.issue_token(core.identities.by_name("agent-a").id, "u")[0]  # type: ignore[union-attr]
    mine = {"Authorization": f"Bearer {token}"}
    _choose(client, boss, key, "part:tasks")
    for path in ("/api/core/me", "/api/core/choices", "/api/tasks/tasks", "/api/core/changed"):
        refused = client.get(path, headers=mine)
        assert refused.status_code == 403, path
        assert refused.json()["detail"]["code"] == "only_over_mcp"
    refused = client.delete(f"/api/core/tokens/{other}", headers=mine)
    assert refused.status_code == 403
    assert ("core.token.use", "denied") in {(e.action, e.outcome) for e in core.audit.entries()}
    # Its end, its renewal and switching itself off stay.
    assert client.get("/api/core/token", headers=mine).json()["id"] == key
    assert client.post("/api/core/token/rotate", headers=mine).status_code == 409  # too early
    assert client.delete(f"/api/core/tokens/{key}", headers=mine).json() == {"revoked": True}


def test_a_renewed_key_sees_the_same(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    _, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks/task_list")
    made = client.post(f"/api/core/tokens/{key}/replace", json={"days": 9}, headers=boss)
    assert made.status_code == 201, made.text
    assert _list(client, made.json()["token"]) == _list(client, token) == {"task_list"} | ALWAYS


def test_no_proof_for_a_service_that_was_not_chosen(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    made, other = _service(core, client), _service(core, client, "other")
    assert other["client_id"]
    token = _role_token(core)
    for scope in ("service:svc", "service:other", "role:director"):
        _allow(core, "director", scope)
    key = core.identities.lookup(token)[0]  # type: ignore[index]
    proof = _ask(client, token, "service:svc").json()["access_token"]
    assert _introspect(client, made, proof).json()["active"] is True
    _choose(client, boss, key, "part:tasks", "part:core")
    # The one it had stops as well: it is asked again when the service checks it.
    assert _introspect(client, made, proof).json() == {"active": False}
    for audience in ("service:svc", "service:other", "role:director"):
        assert _ask(client, token, audience).status_code == 400
    _choose(client, boss, key, "service:svc", "role:director")
    assert _introspect(client, made, proof).json()["active"] is True
    assert _ask(client, token, "service:svc").status_code == 200
    assert _ask(client, token, "role:director").status_code == 200
    assert _ask(client, token, "service:other").status_code == 400


def test_an_instruction_of_a_person_stays_within_it(
    core: Core, client: TestClient, boss: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.core.tools import Instruction

    _, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks")
    narrow = core.identities.lookup(token)[1]  # type: ignore[index]
    admin = _admin(core)
    told = lambda _: lambda *_: Instruction(admin.id, "x#1")  # noqa: E731
    domains = [replace(d, instructions=told) if d.instructions else d for d in core.domains]
    monkeypatch.setattr(core, "domains", tuple(domains))
    acting = instructed(core, narrow, tools_of(core)["task_create"], {"mvd_instruction": "x#1"})
    assert isinstance(acting, Principal)
    assert acting.via
    assert acting.token == key
    assert core.permissions.allowed(admin, "docs.page.read")
    assert not core.permissions.allowed(acting, "docs.page.read")


def test_only_a_person_with_a_strong_sign_in_chooses(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    who, key, token = _agent(core, "core.*", "tasks.*")
    core.permissions.grant(who, by=_admin(core), pattern="core.token.issue")
    url = f"/api/core/tokens/{key}/choice"
    for headers in (
        {"Authorization": f"Bearer {token}"},
        {"Authorization": f"Bearer {core.identities.issue_token(_admin(core).id, 'u')[1]}"},
    ):
        assert client.put(url, json={"places": None}, headers=headers).status_code in (401, 403)
    made = client.post(
        "/api/core/session",
        json={"token": core.identities.issue_token(_admin(core).id, "v")[1]},
        headers={"Origin": MVD},
    )
    assert made.is_success
    weak = client.put(url, json={"places": []}, headers={"Origin": MVD})
    client.cookies.clear()
    assert (weak.status_code, weak.json()["detail"]["code"]) == (403, "strong_sign_in")
    assert choices.own_of(core.store, key) is None


def test_wider_takes_the_right_to_give_it(core: Core, client: TestClient) -> None:
    """Smaller for who may handle the key; wider only for who holds what it may."""
    boss = strong_headers(core, core.identities.issue_token(_admin(core).id, "t")[1])
    agent, key, _ = _agent(core)
    small = core.identities.add("small", Kind.PERSON)
    for pattern in ("core.token.issue", "core.role.manage", "core.principal.read"):
        core.permissions.grant(small, by=_admin(core), bootstrap=True, pattern=pattern)
    mine = strong_headers(core, core.identities.issue_token(small.id, "t")[1])
    _choose(client, mine, key, "part:tasks", "part:docs")
    _choose(client, mine, key, "part:tasks/task_list", "part:docs")
    for places in (["part:tasks"], ["part:docs", "part:monitoring"], None):
        assert _put(client, mine, key, places).status_code == 400, places
    assert choices.own_of(core.store, key) == frozenset({"part:tasks/task_list", "part:docs"})
    _choose(client, boss, key, "part:tasks")
    assert agent.active


def test_what_cannot_be_chosen(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    _, key, _ = _agent(core)
    for wrong in ("part:nothing", "part:tasks/hb_read", "module:x", "service:x", "mvd", "*"):
        assert _put(client, boss, key, [wrong]).status_code == 404, wrong
    own = core.identities.issue_token(_admin(core).id, "own")[0]
    assert _put(client, boss, own, ["part:tasks"]).status_code == 409
    assert _put(client, boss, "t_0123456789abcdef", []).status_code == 404
    gone = "/api/core/oauth/connections/oag_x/choice"
    assert client.put(gone, json={"places": []}, headers=boss).status_code == 404


def test_what_went_does_not_block_the_rest(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, _ = _agent(core)
    with core.store.unit() as conn:
        choices.put_own(conn, key, ["service:gone", "part:tasks"])
    _choose(client, boss, key, "service:gone")
    _choose(client, boss, key, "part:tasks")
    assert _put(client, boss, key, ["part:tasks", "service:gone"]).status_code == 404


def test_modules_and_parts_stand_side_by_side(core: Core) -> None:
    with core.store.unit() as conn:
        choices.put_modules(conn, "t_1", ["module:one"])
        assert choices.narrowed(conn, "t_1") is None
        choices.put_own(conn, "t_1", [])
        assert choices.narrowed(conn, "t_1") == frozenset({"module:one", choices.OWN})
        choices.put_modules(conn, "t_1", ["module:two"])
        choices.put_own(conn, "t_1", ["part:tasks"])
        for wrong in (choices.put_modules, choices.put_own):
            with pytest.raises(ValueError, match="module"):
                wrong(conn, "t_1", ["part:x" if wrong is choices.put_modules else "module:x"])
    assert choices.modules_of(core.store, "t_1") == frozenset({"module:two"})
    assert choices.own_of(core.store, "t_1") == frozenset({"part:tasks"})
    with core.store.unit() as conn:
        choices.put_own(conn, "t_1", None)
    assert choices.of(core.store, "t_1") == frozenset({"module:two"})


def test_such_a_key_opens_no_browser_session(core: Core) -> None:
    person = _admin(core)
    key = core.identities.issue_token(person.id, "x")[0]
    sid, *_ = core.sessions.start(key)
    with core.store.unit() as conn:
        choices.put_own(conn, key, ["part:tasks"])
    assert core.sessions.lookup(sid) is None
    with pytest.raises(SessionError, match="only over MCP"):
        core.sessions.start(key)


def test_connecting_with_a_choice(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    body = {
        "name": "helper",
        "grants": [{"pattern": "tasks.*"}, {"pattern": "docs.page.read"}],
        "places": ["part:tasks"],
    }
    wrong = client.post(
        "/api/core/estate/connections", json={**body, "places": ["part:x"]}, headers=boss
    )
    assert wrong.status_code == 404
    assert core.identities.by_name("helper") is None
    made = client.post("/api/core/estate/connections", json=body, headers=boss)
    assert made.status_code == 201, made.text
    found = _list(client, made.json()["token"])
    assert "task_list" in found
    assert not {"hb_read", "mvd_search"} & found
    shown = client.get(f"/api/core/principals/{made.json()['principal']}/choices", headers=boss)
    assert list(shown.json()["chosen"].values()) == [["part:tasks"]]
    # Without the choice: what the page offers to add.
    assert {"tasks.task.read", "docs.page.read"} <= set(shown.json()["actions"])


def test_what_there_is_to_choose(core: Core, client: TestClient, boss: dict[str, str]) -> None:
    _service(core, client)
    found = client.get("/api/core/choices", headers=boss).json()
    parts = {p["place"]: p for p in found["parts"]}
    assert {"part:tasks", "part:docs", "part:core", "part:security"} <= set(parts)
    names = {t["name"] for p in found["parts"] for t in p["tools"]}
    assert names == set(tools_of(core)) - ALWAYS
    assert found["services"] == [{"place": "service:svc", "name": "svc"}]
    reads = next(t for t in parts["part:tasks"]["tools"] if t["name"] == "task_list")
    assert (reads["label"], reads["everyone"]) == ("action.tasks.task.read", False)
    _role_token(core)

    def given() -> dict[str, Any]:
        roles = client.get("/api/core/choices", headers=boss).json()["roles"]
        return next(dict(r) for r in roles if r["name"] == "director")

    role = given()
    assert role["place"] == "role:director"
    assert role["actions"] == []
    _allow(core, "director", "service:svc")
    role = given()
    assert role["actions"] == ["core.service.use"]


def test_every_tool_has_a_place(core: Core) -> None:
    for name, tool in tools_of(core).items():
        assert tool.place.startswith(("part:", "service:")), name
        # The domain of the tool and of its action are the same, so the right that a chosen
        # tool needs is never closed by the choice itself.
        for action in (tool.action, *tool.also):
            if action is not None and tool.place.startswith("part:"):
                assert choices.names(frozenset({tool.place}), action), name


def test_the_list_says_how_long_it_is_good(core: Core) -> None:
    """For this caller alone. The library leaves it out for a client of an older version of MCP."""
    who, _, _ = _agent(core)
    reset = _caller.set(who)
    try:
        listed = anyio.run(McpServer(core)._list_tools, None, None)
    finally:
        _caller.reset(reset)
    assert (listed.ttl_ms, listed.cache_scope) == (300_000, "private")


def test_a_tool_that_runs_for_it_has_its_limit(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks")
    narrow = core.identities.lookup(token)[1]  # type: ignore[index]
    answer = run_tool(core, narrow, tools_of(core)["monitoring_status"], {})
    assert answer.is_error


def test_a_replaced_key_loses_what_its_successor_loses(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    """It works for another day, and it is the same connection."""
    _, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks", "part:docs")
    made = client.post(f"/api/core/tokens/{key}/replace", json={"days": 9}, headers=boss).json()
    new = core.identities.lookup(made["token"])[0]  # type: ignore[index]
    _choose(client, boss, new, "part:tasks/task_list", "part:monitoring")
    assert _list(client, token) == {"task_list"} | ALWAYS  # less, and nothing new
    assert "monitoring_status" in _list(client, made["token"])


def test_a_tool_that_reads_opens_no_change_for_another(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    _, key, token = _agent(core)
    _choose(client, boss, key, "part:tasks/task_list", "part:core/file_read")

    def allowed(action: str) -> bool:
        found = core.identities.lookup(token)
        assert found is not None
        return core.permissions.allowed(found[1], action, "board:x")

    assert allowed("tasks.task.read")
    assert not allowed("tasks.task.update")
    _choose(client, boss, key, "part:tasks/task_list", "part:tasks/task_update")
    assert allowed("tasks.task.update")


def test_the_log_names_what_was_chosen(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    body = {"name": "helper", "grants": [{"pattern": "tasks.*"}], "places": ["part:tasks"]}
    made = client.post("/api/core/estate/connections", json=body, headers=boss)
    assert made.status_code == 201
    assert any(
        e.action == "core.role.manage" and e.target.endswith("sees=1: part:tasks")
        for e in core.audit.entries()
    )


def test_what_two_choices_share() -> None:
    def of(*places: str) -> frozenset[str]:
        return frozenset(places)

    assert choices.common(None, None) is None
    assert choices.common(None, of("part:a")) == of("part:a")
    assert choices.common(of("part:a"), None) == of("part:a")
    assert choices.common(of("part:a", "part:b/x"), of("part:a/y", "part:b")) == of(
        "part:a/y", "part:b/x"
    )
    assert choices.common(of("part:a"), of("part:ab")) == of()


def test_a_large_file_is_fetched_with_file_read_only(tmp_path: Path, key: Path) -> None:
    core = build_core(tmp_path / "data", environ={"MVD_FILES_KEY_FILE": str(key)}, origins=[MVD])
    try:
        with TestClient(create_app(core), base_url=MVD) as client:
            who, mine_id, token = _agent(core)
            with core.files.upload(who, "a.bin") as upload:
                upload.write(b"\0made up")
                made = str(upload.finish()["id"])
            url, mine = f"/api/core/files/{made}", {"Authorization": f"Bearer {token}"}

            def see(*places: str) -> None:
                with core.store.unit() as conn:
                    choices.put_own(conn, mine_id, places)

            assert client.get(url, headers=mine).status_code == 200
            see("part:tasks")
            assert client.get(url, headers=mine).status_code == 403
            see("part:tasks", "part:core/file_read")
            assert client.get(url, headers=mine).content == b"\0made up"
            assert client.delete(url, headers=mine).status_code == 403
            stands = client.get(url, headers={**mine, STANDING_HEADER: "maintainer"})
            assert stands.json()["detail"]["code"] == "only_over_mcp"
            assert client.get("/api/core/files/limits", headers=mine).status_code == 403
    finally:
        core.store.close()
