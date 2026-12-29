"""Tasks and boards (ADR 0015 sections A, B and D): rights per action and board, versions
and undo, owners, limits and the audit. Synthetic principals and texts only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import tasks
from mvd.app import build_core, create_app
from mvd.communication.conversations import Conversations
from mvd.concierge.cases import Cases
from mvd.core.approvals import ApprovalError
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of, visible
from mvd.core.proposals import ProposalError
from mvd.core.tools import ToolError
from mvd.docs.pages import Pages
from mvd.monitoring.model import Status
from mvd.monitoring.store import Ledger
from mvd.tasks import BOARD_MANAGE, CLOSE, COMMENT, CREATE, MOVE, READ, UPDATE, pings
from mvd.tasks import store as task_store

MVD = "https://mvd.example.test"
API = "/api/tasks"
ALL = (READ, CREATE, UPDATE, MOVE, CLOSE, COMMENT, BOARD_MANAGE)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


class User:
    """Someone with a token; calls answer the JSON after checking the status."""

    def __init__(self, client: TestClient, who: Principal, token: str) -> None:
        self.client, self.who = client, who
        self.headers = {"Authorization": f"Bearer {token}"}

    def __call__(self, method: str, path: str, want: int = 200, **body: Any) -> Any:
        json = body or ({} if method == "POST" else None)
        answer = self.client.request(method, API + path, json=json, headers=self.headers)
        assert answer.status_code == want, answer.text
        return answer.json()

    def add(self, title: str = "Replace the disk", want: int = 201, **body: Any) -> Any:
        return self("POST", "/tasks", want, title=title, **body).get("task")


def _user(
    core: Core,
    client: TestClient,
    admin: Principal,
    name: str,
    patterns: tuple[str, ...] = ALL,
    *,
    scope: str | None = None,
    mode: str = "free",
) -> User:
    who = core.identities.add(name, Kind.AGENT)
    for pattern in patterns:
        core.permissions.grant(who, by=admin, pattern=pattern, scope=scope, mode=mode)
    return User(client, who, core.identities.issue_token(who.id, "t")[1])


@pytest.fixture
def a(core: Core, client: TestClient, admin: Principal) -> User:
    return _user(core, client, admin, "agent-a")


def test_a_task_from_new_to_closed_and_back(a: User) -> None:
    made = a.add(
        text="In server-a",
        owner="me",
        due="2027-01-31",
        priority="high",
        labels=["disk", "disk"],
        links=[{"kind": "url", "ref": "https://example.test/pull/1"}],
    )
    assert (made["id"], made["board"], made["status"], made["version"]) == (
        "T-1",
        "estate",
        "todo",
        1,
    )
    assert made["owner"]["name"] == "agent-a"
    assert made["owner"]["can_read"] is True
    assert made["labels"] == ["disk"]
    a("POST", "/tasks/T-1/move", status="waiting", waiting_on="the parcel")
    doing = a("POST", "/tasks/t-1/move", status="doing")["task"]
    assert (doing["status"], doing["waiting_on"]) == ("doing", "")
    closed = a("POST", "/tasks/1/close", outcome="dropped", note="not needed")["task"]
    assert (closed["status"], closed["outcome"], closed["note"]) == (
        "done",
        "dropped",
        "not needed",
    )
    assert closed["closed_at"]
    a("POST", "/tasks/T-1/move", 409, status="doing")
    a("POST", "/tasks/T-1/close", 409, outcome="done")
    again = a("POST", "/tasks/T-1/reopen")["task"]
    assert (again["status"], again["outcome"], again["closed_at"]) == ("todo", None, None)
    a("POST", "/tasks/T-1/reopen", 409)
    seen = a("GET", "/tasks/T-1")
    assert [v["change"] for v in seen["versions"]] == [
        "reopened",
        "closed",
        "moved",
        "moved",
        "created",
    ]


@pytest.mark.parametrize("missing", [CREATE, UPDATE, MOVE, CLOSE, COMMENT, BOARD_MANAGE])
def test_every_change_needs_its_own_right(
    core: Core, client: TestClient, admin: Principal, a: User, missing: str
) -> None:
    a.add()
    a.add("Closed one")
    a("POST", "/tasks/T-2/close", outcome="done")
    b = _user(core, client, admin, "agent-b", tuple(p for p in ALL if p != missing))
    calls: dict[str, list[tuple[str, str, dict[str, Any]]]] = {
        CREATE: [("POST", "/tasks", {"title": "x"})],
        UPDATE: [("PATCH", "/tasks/T-1", {"version": 1, "title": "x"})],
        MOVE: [("POST", "/tasks/T-1/move", {"status": "doing"})],
        CLOSE: [
            ("POST", "/tasks/T-1/close", {"outcome": "done"}),
            ("POST", "/tasks/T-2/reopen", {}),
        ],
        COMMENT: [("POST", "/tasks/T-1/comments", {"text": "x"})],
        BOARD_MANAGE: [
            ("POST", "/boards", {"name": "x", "title": "X"}),
            ("PATCH", "/boards/estate", {"title": "X"}),
        ],
    }
    for method, path, body in calls[missing]:
        b(method, path, 403, **body)
    assert core.audit.recent(1)[0].outcome == "denied"
    assert a("GET", "/tasks/T-1")["task"]["version"] == 1


def test_without_any_read_right_everything_is_refused(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add()
    b = _user(core, client, admin, "agent-b", (UPDATE,))
    for path in ("/boards", "/tasks", "/tasks/T-1"):
        b("GET", path, 403)
    assert client.get(f"{API}/tasks").status_code == 401


def test_a_board_out_of_reach_does_not_exist(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add("Secret plan", board="household")
    a.add("Open plan")
    b = _user(core, client, admin, "agent-b", scope="board:estate")
    assert [x["name"] for x in b("GET", "/boards")["boards"]] == ["estate"]
    assert [x["title"] for x in b("GET", "/tasks")["tasks"]] == ["Open plan"]
    for task in ("T-1", "T-99", "nonsense"):
        assert b("GET", f"/tasks/{task}", 404) == {"detail": "no such task"}
        b("PATCH", f"/tasks/{task}", 404, version=1, title="x")
        b("POST", f"/tasks/{task}/move", 404, status="doing")
        b("POST", f"/tasks/{task}/close", 404, outcome="done")
        b("POST", f"/tasks/{task}/undo", 404, to_version=1)
        b("POST", f"/tasks/{task}/comments", 404, text="x")
    b("GET", "/tasks?board=household", 404)
    b("PATCH", "/boards/household", 404, title="x")
    b.add("x", want=403, board="household")


def test_an_old_version_is_refused(a: User) -> None:
    a.add()
    a("PATCH", "/tasks/T-1", version=1, title="Replace both disks")
    a("PATCH", "/tasks/T-1", 409, version=1, title="Something else")
    a("POST", "/tasks/T-1/move", 409, status="doing", version=1)
    a("POST", "/tasks/T-1/close", 409, outcome="done", version=1)
    task = a("GET", "/tasks/T-1")["task"]
    assert (task["title"], task["version"], task["status"]) == ("Replace both disks", 2, "todo")
    # The same values again are no change.
    assert a("PATCH", "/tasks/T-1", version=2, title="Replace both disks")["task"]["version"] == 2


def test_moving_to_another_board_needs_the_right_on_both(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate")
    b("PATCH", "/tasks/T-1", 403, version=1, board="household")
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:household")
    assert b("PATCH", "/tasks/T-1", version=1, board="household")["task"]["board"] == "household"
    b("PATCH", "/tasks/T-1", 403, version=2, board="nowhere")
    a("PATCH", "/tasks/T-1", 404, version=2, board="nowhere")


def test_undo_puts_back_and_needs_the_rights_of_the_change(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add(labels=["one"])
    a("PATCH", "/tasks/T-1", version=1, title="Other", labels=[], owner="me")
    a("POST", "/tasks/T-1/close", outcome="refused", note="no")
    editor = _user(core, client, admin, "agent-b", (READ, UPDATE))
    mover = _user(core, client, admin, "agent-c", (READ, UPDATE, MOVE))
    editor("POST", "/tasks/T-1/undo", 403, to_version=1)
    mover("POST", "/tasks/T-1/undo", 403, to_version=2)
    back = a("POST", "/tasks/T-1/undo", to_version=1)["task"]
    assert (back["title"], back["labels"], back["owner"], back["status"], back["version"]) == (
        "Replace the disk",
        ["one"],
        None,
        "todo",
        4,
    )
    assert back["outcome"] is None
    # And the undo itself can be undone: the closed state comes back whole.
    closed = a("POST", "/tasks/T-1/undo", to_version=3)["task"]
    assert (closed["status"], closed["outcome"], closed["note"]) == ("done", "refused", "no")
    assert closed["closed_at"]
    a("POST", "/tasks/T-1/undo", 400, to_version=99)
    a("POST", "/tasks/T-1/undo", 400, to_version=10**30)
    a("POST", "/tasks/T-1/undo", 400, to_version=-1)


def test_the_strictest_mode_of_all_rights_counts(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add()
    a("PATCH", "/tasks/T-1", version=1, title="Other")
    a("POST", "/tasks/T-1/close", outcome="done")
    b = _user(core, client, admin, "agent-b", (READ, UPDATE))
    core.permissions.grant(b.who, by=admin, pattern=CLOSE, mode="approve")
    b("POST", "/tasks/T-1/undo", 202, to_version=1)
    assert a("GET", "/tasks/T-1")["task"]["version"] == 3


def test_history_of_a_board_out_of_reach_stays_hidden(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add("Private wording", board="household")
    a("PATCH", "/tasks/T-1", version=1, title="Neutral wording")
    a("POST", "/tasks/T-1/comments", 201, text="Private wording too")
    a("PATCH", "/tasks/T-1", version=2, board="estate")
    a("POST", "/tasks/T-1/comments", 201, text="Now here")
    b = _user(core, client, admin, "agent-b", scope="board:estate")
    seen = b("GET", "/tasks/T-1")
    assert [c["text"] for c in seen["comments"]] == [None, "Now here"]
    assert a("GET", "/tasks/T-1")["comments"][0]["text"] == "Private wording too"
    assert [v["task"] is None for v in seen["versions"]] == [False, True, True]
    assert "Private wording" not in str(seen)
    b("POST", "/tasks/T-1/undo", 400, to_version=1)


def test_an_owner_must_be_able_to_read_the_board(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    core.identities.add("nobody-yet", Kind.AGENT)
    a.add(want=400, owner="nobody-yet")
    a.add(want=400, owner="no-such-name")
    a.add(want=400, owner="role:director")
    role = core.roles.create_role("director", by=admin)
    a.add(want=400, owner="role:director")
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ, scope="board:estate")
    made = a.add(owner="role:director")
    assert (made["owner"]["kind"], made["owner"]["name"]) == ("role", "director")
    # An agent that has the right only through the role it fills can own a task too.
    helper = core.identities.add("helper", Kind.AGENT)
    a.add(want=400, owner="helper")
    core.roles.assign(role.id, by=admin, principal=helper)
    a.add(owner="helper")
    # Moving to a board the owner cannot read is refused as well.
    a("POST", "/boards", 201, name="household", title="Household")
    a("PATCH", "/tasks/T-1", 400, version=1, board="household")
    a("PATCH", "/tasks/T-1", version=1, board="household", owner=None)


def test_mine_covers_my_roles_and_groups(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    role = core.roles.create_role("director", by=admin)
    group = core.roles.create_group("household", by=admin)
    for holder in (role.holder, group.holder):
        core.permissions.grant_holder(holder, by=admin, pattern=READ)
    b = _user(core, client, admin, "agent-b")
    core.roles.assign(role.id, by=admin, principal=b.who)
    core.roles.add_member(group.id, b.who, by=admin)
    a.add("role", owner="role:director")
    a.add("group", owner="group:household")
    a.add("own", owner="agent-b")
    a.add("other", owner="me")
    a.add("free")

    def titles(q: str) -> set[str]:
        return {t["title"] for t in b("GET", f"/tasks?{q}")["tasks"]}

    assert titles("owner=me") == {"role", "group", "own"}
    assert titles("owner=nobody") == {"free"}
    assert titles("owner=role:director") == {"role"}
    assert titles("") == {"role", "group", "own", "other", "free"}


def test_filters_and_the_order_of_a_column(a: User) -> None:
    for title in ("one", "two", "three"):
        a.add(title, labels=[title], due="2027-01-0" + str(len(title)))

    def listed(q: str = "") -> list[str]:
        return [t["title"] for t in a("GET", f"/tasks?{q}")["tasks"]]

    assert listed() == ["one", "two", "three"]
    a("POST", "/tasks/T-3/move", status="todo", before="T-1")
    assert listed() == ["three", "one", "two"]
    # The order is no version.
    assert a("GET", "/tasks/T-3")["task"]["version"] == 1
    a("POST", "/tasks/T-1/move", 400, status="todo", before="T-99")
    a("POST", "/tasks/T-1/move", 400, status="doing", before="T-2")
    assert a("GET", "/tasks/T-1")["task"]["status"] == "todo"
    assert listed("label=two") == ["two"]
    assert listed("due_before=2027-01-05") == ["one", "two"]
    assert listed("query=THRE") == ["three"]
    assert listed("query=%25") == []
    assert listed("status=doing") == []
    a("GET", "/tasks?status=nope", 400)
    a("GET", "/tasks?due_before=05-01-2027", 400)


def test_old_closed_tasks_leave_the_list(core: Core, a: User) -> None:
    a.add()
    a("POST", "/tasks/T-1/close", outcome="done")
    assert len(a("GET", "/tasks")["tasks"]) == 1
    with core.store.transaction() as conn:
        conn.execute("UPDATE task SET closed_at = '2026-01-01T00:00:00+00:00'")
    assert a("GET", "/tasks")["tasks"] == []
    assert len(a("GET", "/tasks?old=true")["tasks"]) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"title": " "},
        {"title": "x" * 201},
        {"title": "two\nlines"},
        {"title": "x", "text": "x" * 8001},
        {"title": "x", "due": "31-01-2027"},
        {"title": "x", "due": "2027-02-30"},
        {"title": "x", "priority": "urgent"},
        {"title": "x", "labels": ["x"] * 11},
        {"title": "x", "links": [{"kind": "url", "ref": "javascript:alert(1)"}]},
        {"title": "x", "links": [{"kind": "secret", "ref": "a"}]},
        {"title": "x", "status": "done"},
        {"title": "x", "board": "No Such"},
    ],
)
def test_bad_fields_are_refused(a: User, body: dict[str, Any]) -> None:
    answer = a.client.post(f"{API}/tasks", json=body, headers=a.headers)
    assert answer.status_code in (400, 422)
    assert a("GET", "/tasks")["tasks"] == []


def test_boards_are_named_and_archived(a: User) -> None:
    a("POST", "/boards", 201, name="household", title="Household", labels={"doing": "Busy"})
    a("POST", "/boards", 409, name="household", title="Again")
    a("POST", "/boards", 400, name="x", title="X", labels={"later": "Later"})
    changed = a("PATCH", "/boards/household", title="Home", labels={"doing": ""})["board"]
    assert (changed["title"], changed["labels"]) == ("Home", {})
    a.add(board="household")
    a("PATCH", "/boards/household", 409, archived=True)
    a("POST", "/tasks/T-1/close", outcome="done")
    assert a("PATCH", "/boards/household", archived=True)["board"]["archived"] is True
    a.add(want=409, board="household")
    a("POST", "/tasks/T-1/reopen", 409)
    a("PATCH", "/boards/estate", 400, archived=True)


def test_half_a_character_is_refused_not_a_fault(a: User) -> None:
    headers = {**a.headers, "Content-Type": "application/json"}
    body = '{"title": "Half \\ud800 a smile"}'
    refused = a.client.post(f"{API}/tasks", content=body, headers=headers)
    assert (refused.status_code, refused.json()["detail"]) == (
        400,
        "the text holds half a character",
    )
    # A number that the database has no room for, likewise.
    assert a.client.get(f"{API}/tasks/T-{10**20}", headers=a.headers).status_code in (400, 404)


def test_limits(monkeypatch: pytest.MonkeyPatch, a: User) -> None:
    monkeypatch.setattr(task_store, "MAX_OPEN", 2)
    monkeypatch.setattr(task_store, "MAX_COMMENTS", 1)
    a.add()
    a.add()
    full = a("POST", "/tasks", 409, title="One too many")
    assert full["detail"]["code"] == "full"
    a("POST", "/tasks/T-1/close", outcome="done")
    a.add()
    a("POST", "/tasks/T-1/reopen", 409)
    a("POST", "/tasks/T-2/comments", 201, text="one")
    a("POST", "/tasks/T-2/comments", 409, text="two")


def test_the_store_keeps_tasks_versions_and_comments(core: Core, a: User) -> None:
    a.add()
    a("POST", "/tasks/T-1/comments", 201, text="hello")
    for statement in (
        "DELETE FROM task",
        "DELETE FROM task_version",
        "UPDATE task_version SET author = author",
        "DELETE FROM task_comment",
        "UPDATE task_comment SET text = 'x'",
    ):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(statement)


def test_no_words_of_a_task_in_the_audit(core: Core, a: User) -> None:
    a.add("Zebra title", text="Zebra text", labels=["Zebra"])
    a("PATCH", "/tasks/T-1", version=1, title="Zebra again")
    a("POST", "/tasks/T-1/move", status="waiting", waiting_on="Zebra")
    a("POST", "/tasks/T-1/comments", 201, text="Zebra comment")
    a("POST", "/tasks/T-1/close", outcome="done", note="Zebra note")
    entries = [e for e in core.audit.entries() if e.action.startswith("tasks.")]
    assert len(entries) == 5
    assert "zebra" not in str([e.target for e in entries]).casefold()
    assert "task=T-1" in entries[0].target


def test_a_role_is_named_in_the_history(core: Core, client: TestClient, admin: Principal) -> None:
    role = core.roles.create_role("director", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, role="task-editor", scope="board:estate")
    helper = core.identities.add("helper", Kind.AGENT)
    link = core.roles.assign(role.id, by=admin, principal=helper)
    token = core.identities.issue_token(helper.id, "t", assignment=link.id)[1]
    user = User(client, helper, token)
    made = user.add(owner="me")
    assert (made["created_role"], made["created_by"]["name"]) == ("director", "helper")
    version = user("GET", "/tasks/T-1")["versions"][0]
    assert (version["role"], version["author_name"]) == ("director", "helper")
    assert not any(a.risk.value == "risky" for a in tasks.ACTIONS)


def _tool(core: Core, who: User, name: str, args: dict[str, Any]) -> Any:
    result = run_tool(core, who.who, tools_of(core)[name], args)
    if result.is_error:
        raise ToolError(str(result.content))
    return result.structured_content


def test_the_tools_do_the_same_with_the_same_rights(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    def call(who: User, name: str, **args: Any) -> Any:
        return _tool(core, who, name, args)

    made = call(a, "task_create", title="Replace the disk", owner="me", labels=["disk"])["task"]
    call(a, "task_create", title="Someone else's")
    assert [t["id"] for t in call(a, "task_list")["tasks"]] == [made["id"]]
    listed = call(a, "task_list", owner="anyone", limit=1)
    assert (len(listed["tasks"]), listed["more"]) == (1, True)
    assert "text" not in listed["tasks"][0]
    assert call(a, "task_list", owner="nobody")["more"] is False
    call(a, "task_update", id="T-1", version=1, title="Replace both", owner=None)
    with pytest.raises(ToolError, match="version 2 now"):
        call(a, "task_update", id="T-1", version=1, title="x")
    with pytest.raises(ToolError):
        call(a, "task_update", id="T-1", version=2, status="done")
    call(a, "task_move", id="T-1", status="waiting", waiting_on="a parcel")
    call(a, "task_comment", id="T-1", text="ordered")
    call(a, "task_close", id="T-1", outcome="done")
    call(a, "task_reopen", id="T-1")
    call(a, "task_undo", id="T-1", to_version=1)
    seen = call(a, "task_get", id="T-1")
    assert (seen["task"]["title"], seen["comments"][0]["text"]) == ("Replace the disk", "ordered")
    assert call(a, "board_list")["boards"][0]["name"] == "estate"

    b = _user(core, client, admin, "agent-b", (READ,), scope="board:estate")
    shown = {
        t.name for t in visible(core, b.who, tools_of(core)) if t.name.startswith(("task", "board"))
    }
    assert shown == {"board_list", "task_list", "task_get"}
    with pytest.raises(ToolError, match=r"not allowed: tasks\.task\.close"):
        call(b, "task_close", id="T-1", outcome="done")
    with pytest.raises(ToolError, match="no such task"):
        call(b, "task_get", id="T-99")


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("task_get", {}),
        ("task_get", {"id": 1}),
        ("task_create", {"title": 5}),
        ("task_create", {"title": "x", "labels": "disk"}),
        ("task_create", {"title": "x", "labels": ["disk, urgent"]}),
        ("task_create", {"title": "x", "board": 7}),
        ("task_update", {"id": "T-1", "title": "x"}),
        ("task_update", {"id": "T-1", "version": 1}),
        ("task_move", {"id": "T-1", "status": "done"}),
        ("task_close", {"id": "T-1", "outcome": ["done"]}),
        ("task_list", {"limit": -1}),
        ("task_list", {"owner": 3}),
        ("task_undo", {"id": "T-1", "to_version": True}),
        ("task_undo", {"id": "T-1", "to_version": 10**30}),
        ("task_create", {"title": "x", "who": "y"}),
        ("task_create", {"title": "x", "status": "done"}),
        ("task_close", {"id": "T-1", "outcome": "done", "versoin": 1}),
    ],
)
def test_bad_tool_arguments_get_a_message(
    core: Core, a: User, name: str, args: dict[str, Any]
) -> None:
    a.add()
    with pytest.raises(ToolError):
        _tool(core, a, name, args)


def test_an_approver_must_hold_the_right_that_asks(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate")
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:household", mode="approve")
    body = {"version": 1, "board": "household"}
    waiting = b("PATCH", "/tasks/T-1", 202, **body)["detail"]
    with core.store.reading() as conn:
        row = conn.execute("SELECT action, scope FROM approval").fetchone()
    assert (waiting["status"], *row) == ("approval_required", UPDATE, "board:household")
    # Both rights in mode approve: one approver could not answer for both.
    c = _user(core, client, admin, "agent-c", (READ,))
    core.permissions.grant(c.who, by=admin, pattern=UPDATE, mode="approve")
    c("PATCH", "/tasks/T-1", 400, **body)
    assert a("GET", "/tasks/T-1")["task"]["board"] == "estate"


def test_a_proposal_covers_one_missing_right_and_is_spent_with_the_change(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    b.headers["MVD-Propose"] = "1"
    body = {"version": 1, "board": "household"}
    # Two rights missing: refused, nothing filed.
    b("PATCH", "/tasks/T-1", 403, **body)
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate")
    b("PATCH", "/tasks/T-1", 202, **body)
    with core.store.reading() as conn:
        rows = conn.execute("SELECT action, scope FROM proposal").fetchall()
    assert [tuple(r) for r in rows] == [(UPDATE, "board:household")]


def test_only_who_may_set_an_owner_learns_whether_a_name_exists(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    for name in ("agent-a", "no-such-name"):
        b("PATCH", "/tasks/T-1", 403, version=1, owner=name)
        assert b("GET", f"/tasks?owner={name}")["tasks"] == []
    a("PATCH", "/tasks/T-1", 400, version=1, owner="no-such-name")


def test_the_history_names_who_acts_for_a_person(core: Core, admin: Principal, a: User) -> None:
    a.add()
    acting = core.on_behalf(admin.id, "role:concierge via agent:helper instruction=x")
    assert acting is not None
    service = tasks.Service(core, core.perform)
    service.comment(acting, "T-1", "for you")
    service.close(acting, "T-1", "done")
    seen = a("GET", "/tasks/T-1")
    for entry in (seen["versions"][0], seen["comments"][0]):
        assert entry["author_name"] == "admin"
        assert entry["via"].startswith("role:concierge via agent:helper")
    assert seen["versions"][1]["via"] is None


def _decider(core: Core, admin: Principal, name: str, board: str) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=admin, pattern=READ)
    core.permissions.grant(who, by=admin, pattern=UPDATE, scope=f"board:{board}")
    return who


def _status(core: Core, table: str) -> str:
    with core.store.reading() as conn:
        return str(conn.execute(f"SELECT status FROM {table}").fetchone()[0])


def test_an_approval_runs_once_and_survives_a_failed_change(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate")
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:household", mode="approve")
    body = {"version": 2, "board": "household"}
    approval = b("PATCH", "/tasks/T-1", 202, **body)["detail"]["approval"]
    with pytest.raises(ApprovalError):
        core.approvals.decide(approval, _decider(core, admin, "p-estate", "estate"), approve=True)
    b.headers["MVD-Approval"] = approval
    b("PATCH", "/tasks/T-1", 403, **body)
    core.approvals.decide(approval, _decider(core, admin, "p-house", "household"), approve=True)
    b("PATCH", "/tasks/T-1", 409, **body)
    assert _status(core, "approval") == "approved"
    a("PATCH", "/tasks/T-1", version=1, title="Changed")
    b("PATCH", "/tasks/T-1", 403, **body, title="Something else")
    b("PATCH", "/tasks/T-1", 200, **body)
    b("PATCH", "/tasks/T-1", 403, **body)
    assert a("GET", "/tasks/T-1")["task"]["board"] == "household"


def test_a_proposal_is_decided_by_who_holds_the_missing_right_and_reports(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate", mode="report")
    b.headers["MVD-Propose"] = "1"
    body = {"version": 1, "board": "household"}
    proposal = b("PATCH", "/tasks/T-1", 202, **body)["detail"]["proposal"]
    with pytest.raises(ProposalError):
        core.proposals.decide(proposal, _decider(core, admin, "p-estate", "estate"), "approve")
    core.proposals.decide(proposal, _decider(core, admin, "p-house", "household"), "approve")
    del b.headers["MVD-Propose"]
    b.headers["MVD-Proposal"] = proposal
    b("PATCH", "/tasks/T-1", 200, **body)
    assert _status(core, "proposal") == "used"
    # The held right is in mode report, so the change is reported as well.
    with core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM report_entry").fetchone()[0] == 1


def test_a_proposal_does_not_go_around_a_held_right_that_asks(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a("POST", "/boards", 201, name="household", title="Household")
    a.add()
    b = _user(core, client, admin, "agent-b", (READ,))
    core.permissions.grant(b.who, by=admin, pattern=UPDATE, scope="board:estate", mode="approve")
    b.headers["MVD-Propose"] = "1"
    b("PATCH", "/tasks/T-1", 403, version=1, board="household")
    with core.store.reading() as conn:
        for table in ("proposal", "approval"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_a_task_shows_its_links_with_the_rights_of_the_viewer(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    conversations = Conversations(core.store)
    talk = conversations.start(a.who, "Backups", space="estate")
    note = conversations.post(a.who, talk, "The backup of server-a failed")
    case = Cases(core.store).signal("monitoring.incident", "check:wiki", key="cases.open")
    Pages(core.store).write(a.who, "services/wiki", "# The wiki\n", base_version=0)
    links = [
        {"kind": "conversation", "ref": talk.id},
        {"kind": "message", "ref": note.id},
        {"kind": "case", "ref": case},
        {"kind": "page", "ref": "services/wiki"},
        {"kind": "resource", "ref": "server-a"},
        {"kind": "url", "ref": "https://example.test/pull/1"},
    ]
    a.add(links=links)
    b = _user(core, client, admin, "agent-b", (READ,))
    # Nothing but the web address: no member, no wiki, no cases.
    seen = b("GET", "/tasks/T-1")["links"]
    assert [link["available"] for link in seen] == [False] * 5 + [True]
    assert all(set(link) == {"kind", "ref", "available"} for link in seen[:5])
    for action in ("communication.conversation.read", "concierge.case.read", "docs.page.read"):
        core.permissions.grant(a.who, by=admin, pattern=action)
        core.permissions.grant(b.who, by=admin, pattern=action)
    shown = a("GET", "/tasks/T-1")["links"]
    assert [link.get("title") for link in shown] == [
        "Backups",
        "The backup of server-a failed",
        "wiki",
        "The wiki",
        None,
        "https://example.test/pull/1",
    ]
    assert shown[2]["state"] == "open"
    # The right to read conversations is not enough: membership decides.
    seen = b("GET", "/tasks/T-1")["links"]
    assert [link["available"] for link in seen] == [False, False, True, True, False, True]
    assert _tool(core, b, "task_get", {"id": "T-1"})["links"] == seen


def test_boards_and_tasks_say_what_the_caller_may_change(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add()
    b = _user(core, client, admin, "agent-b", (READ, COMMENT), scope="board:estate")
    assert b("GET", "/tasks/T-1")["may"] == ["comment"]
    assert b("GET", "/boards")["boards"][0]["may"] == ["comment"]
    assert a("GET", "/tasks/T-1")["may"] == ["create", "update", "move", "close", "comment"]
    # Who can own a task is told only to who may set an owner, and only who reads the board.
    core.identities.add("stranger", Kind.PERSON)
    b("GET", "/boards/estate/owners", 403)
    a("GET", "/boards/nowhere/owners", 404)
    owners = {o["name"]: o["owner"] for o in a("GET", "/boards/estate/owners")["owners"]}
    assert owners["agent-b"] == b.who.id
    assert "stranger" not in owners
    # A role can own a task, but the list holds people and agents only.
    role = core.roles.create_role("role-a", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ, scope="board:estate")
    assert "role-a" not in {o["name"] for o in a("GET", "/boards/estate/owners")["owners"]}
    # Whose changes all wait for approval does not get the list of names.
    c = _user(core, client, admin, "agent-c", (READ,))
    core.permissions.grant(c.who, by=admin, pattern=UPDATE, mode="approve")
    assert [o["name"] for o in c("GET", "/boards/estate/owners")["owners"]] == ["agent-c"]


def test_an_agent_with_connections_is_one_owner(
    core: Core, admin: Principal, a: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    role = core.roles.create_role("role-a", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ, scope="board:estate")
    # The agent itself has no rights here: it reads the board through its connections.
    agent = core.identities.add("agent-x", Kind.AGENT)
    connect = core.roles.connect
    first, _, _ = connect(role.id, "agent-x-one", by=admin, days=5, agent=agent.id)
    second, _, _ = connect(role.id, "agent-x-two", by=admin, days=5, agent=agent.id)

    def owners() -> dict[str, dict[str, Any]]:
        return {o["name"]: o for o in a("GET", "/boards/estate/owners")["owners"]}

    found = owners()
    assert found["agent-x"]["owner"] == agent.id
    assert set(found["agent-x"]["connections"]) == {first.id, second.id}
    assert {"agent-x-one", "agent-x-two"}.isdisjoint(found)
    # Named by a connection, the task is the agent's; every one of them has it under "me".
    a.add(owner="agent-x-one")
    service = tasks.Service(core, core.perform)
    task = service.store.get(1)
    assert (task.owner_kind, task.owner) == ("principal", agent.id)
    for who in (agent, first, second):
        assert ("principal", agent.id) in service.mine(who)
    # Any of them can hold the waker, and none is told of what another of them did.
    assert {p.id for p in pings._owners(core, task)} == {agent.id, first.id, second.id}
    woken: list[str] = []
    monkeypatch.setattr(core.wakes, "wake", woken.extend)
    pings.ping(core, task, "push.event.task", "v1", but=second.id)
    assert woken == []
    pings.ping(core, task, "push.event.task", "v1", but=a.who.id)
    assert set(woken) == {agent.id, first.id, second.id}
    # A connection without the board is not woken for it.
    outside = core.identities.add("agent-x-three", Kind.AGENT)
    core.identities.set_connection_of(outside.id, agent.id)
    assert outside.id not in {p.id for p in pings._owners(core, task)}
    assert outside.id not in owners()["agent-x"]["connections"]
    # With the agent switched off its connections stand on their own.
    core.identities.set_active(agent.id, False)
    assert {"agent-x-one", "agent-x-two"} <= set(owners())
    assert pings._owners(core, task) == []
    assert ("principal", second.id) not in service.mine(first)


def test_a_link_to_a_watched_thing_needs_the_right_to_see_monitoring(
    core: Core,
    client: TestClient,
    admin: Principal,
    a: User,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "monitoring.toml"
    registry.write_text("[[system]]\nid = 'server-a'\nkind = 'machine'\nname = 'Server A'\n")
    monkeypatch.setenv("MVD_MONITORING_REGISTRY", str(registry))
    a.add(links=[{"kind": "resource", "ref": "server-a"}, {"kind": "resource", "ref": "gone"}])
    assert [x["available"] for x in a("GET", "/tasks/T-1")["links"]] == [False, False]
    core.permissions.grant(a.who, by=admin, pattern="monitoring.status.read")
    seen, gone = a("GET", "/tasks/T-1")["links"]
    assert (seen["title"], seen["href"]) == ("Server A", "#/monitoring/thing/server-a")
    assert not gone["available"]


def test_tasks_are_found_by_what_they_link_to(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    a.add("First", links=[{"kind": "incident", "ref": "1"}])
    a.add("Second", links=[{"kind": "incident", "ref": "12"}, {"kind": "case", "ref": "1"}])
    a.add("Third")
    a.add("Elsewhere", links=[{"kind": "url", "ref": "https://example.test/a:b"}])

    def titles(link: str) -> list[str]:
        return sorted(t["title"] for t in a("GET", f"/tasks?link={link}")["tasks"])

    assert titles("incident") == ["First", "Second"]
    assert titles("incident:1") == ["First"]
    assert titles("url:https://example.test/a:b") == ["Elsewhere"]
    a("GET", "/tasks?link=nonsense:1", 400)
    found = _tool(core, a, "task_list", {"owner": "anyone", "link": "case"})
    assert [t["title"] for t in found["tasks"]] == ["Second"]
    # A board that is not yours stays out of it.
    b = _user(core, client, admin, "agent-b", (READ,), scope="board:household")
    assert b("GET", "/tasks?link=incident")["tasks"] == []


def test_a_link_to_a_problem_shows_its_name_to_who_may_see_problems(
    core: Core, admin: Principal, a: User
) -> None:
    at = datetime.fromisoformat("2026-12-11T12:00:00+00:00")
    opened = Ledger(core.store).open_incident("web-a.http", "web-a", 2, Status.FAILED, at)
    a.add(links=[{"kind": "incident", "ref": str(opened)}, {"kind": "incident", "ref": "x"}])
    assert [x["available"] for x in a("GET", "/tasks/T-1")["links"]] == [False, False]
    core.permissions.grant(a.who, by=admin, pattern="monitoring.incident.read")
    seen, wrong = a("GET", "/tasks/T-1")["links"]
    assert (seen["title"], seen["state"]) == ("web-a", "open")
    assert seen["href"] == f"#/monitoring/problem/{opened}"
    assert not wrong["available"]


def _pushes(core: Core) -> list[tuple[str, str, str]]:
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT p.name, m.title || ' ' || m.body, m.link FROM push_message m"
            " JOIN principal p ON p.id = m.principal ORDER BY m.created_at, p.name"
        ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def _woken(core: Core) -> dict[str, int]:
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT p.name, w.pending_seq FROM wake_option w JOIN principal p ON p.id = w.principal"
        )
        return {str(r[0]): int(r[1]) for r in rows}


def test_a_new_owner_is_told_once_and_never_of_an_own_change(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    b = _user(core, client, admin, "agent-b")
    core.wakes.set_webhook(a.who.id, "https://a.example.test/wake", admin)
    core.wakes.set_webhook(b.who.id, "https://b.example.test/wake", admin)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="tasks.*")
    a.add("Secret words", owner="me")
    assert (_pushes(core), _woken(core)) == ([], {"agent-a": 0, "agent-b": 0})
    a("PATCH", "/tasks/T-1", version=1, owner="agent-b")
    assert _woken(core) == {"agent-a": 0, "agent-b": 1}
    a("PATCH", "/tasks/T-1", version=2, owner="admin")
    [(name, text, link)] = _pushes(core)
    assert (name, link) == ("admin", "#/tasks?id=T-1")
    assert text == "Een taak voor jou / A task for you T-1"
    assert "Secret" not in text
    # The same owner again, another field, a move, a comment and closing say nothing.
    a("PATCH", "/tasks/T-1", version=3, owner="admin", title="Other")
    a("POST", "/tasks/T-1/move", status="doing")
    a("POST", "/tasks/T-1/comments", 201, text="hello")
    a("POST", "/tasks/T-1/close", outcome="done")
    assert len(_pushes(core)) == 1
    # An undo that brings the owner back is a change of owner too.
    a("POST", "/tasks/T-1/reopen")
    a("PATCH", "/tasks/T-1", version=a("GET", "/tasks/T-1")["task"]["version"], owner=None)
    a("POST", "/tasks/T-1/undo", to_version=3)
    # What still waits to be sent is one message.
    assert [text for _, text, _ in _pushes(core)] == ["Een taak voor jou / A task for you T-1 (2x)"]


def test_a_role_reaches_who_fills_it_and_a_group_nobody(
    core: Core, admin: Principal, a: User
) -> None:
    keeper = core.roles.create_role("keeper", by=admin)
    group = core.roles.create_group("crew", by=admin)
    for holder in (keeper.holder, group.holder):
        core.permissions.grant_holder(holder, by=admin, pattern=READ)
    filler = core.identities.add("filler", Kind.PERSON)
    core.roles.assign(keeper.id, by=admin, principal=filler)
    core.roles.add_member(group.id, core.identities.add("member", Kind.PERSON), by=admin)
    a.add(owner="role:keeper")
    a.add(owner="group:crew")
    assert [name for name, _, _ in _pushes(core)] == ["filler"]


def test_a_due_task_tells_its_owner_once_from_eight(
    core: Core, client: TestClient, admin: Principal, a: User
) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="tasks.*")
    zone = pings.local_now(core).tzinfo
    day = datetime(2031, 3, 4, tzinfo=zone)
    boss = User(client, admin, core.identities.issue_token(admin.id, "t")[1])
    boss.add(owner="me", due="2031-03-04")
    boss.add("Closed", owner="me", due="2031-03-04")
    boss("POST", "/tasks/T-2/close", outcome="done")
    boss.add("Nobody's", due="2031-03-04")

    def at(days: int = 0, hours: int = 0, minutes: int = 0) -> int:
        return pings.ping_due(core, day + timedelta(days=days, hours=hours, minutes=minutes))

    assert (at(hours=7, minutes=59), _pushes(core)) == (0, [])
    assert (at(hours=8), at(hours=8, minutes=1), at(days=1, hours=9)) == (1, 0, 0)
    assert [link for _, _, link in _pushes(core)] == ["#/tasks?id=T-1"]
    # Another due date is told on its own day.
    boss("PATCH", "/tasks/T-1", version=1, due="2031-03-06")
    assert at(days=2, hours=12) == 1


def test_a_task_made_due_today_after_eight_sends_no_second_ping(
    core: Core, a: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2031, 3, 4, 10, tzinfo=pings.local_now(core).tzinfo)
    monkeypatch.setattr(pings, "local_now", lambda _core, _now=None: now)
    a.add(owner="me", due="2031-03-04")
    assert pings.ping_due(core) == 0
