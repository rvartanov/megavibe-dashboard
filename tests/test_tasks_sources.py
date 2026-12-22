"""Tasks that come from conversations and from the register ``waiting`` (ADR 0015 decisions
12, 13 and 20). Synthetic principals and texts only."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from mvd import cli
from mvd.app import TASKS_IMPORT_ERRORS, build_core, tasks_import
from mvd.communication.conversations import CREATE as START
from mvd.communication.conversations import READ as CONV_READ
from mvd.communication.conversations import TASK_ASSIGN, TASK_STATUS
from mvd.communication.conversations import WRITE as POST
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.core.tools import ToolError
from mvd.docs.registers import REGISTER_DEFINE, REGISTER_READ, REGISTER_WRITE
from mvd.tasks import store as task_store

HUB = (CONV_READ, START, POST, TASK_ASSIGN, TASK_STATUS)
REGISTERS = (REGISTER_READ, REGISTER_WRITE, REGISTER_DEFINE)
BOARD = ("tasks.*",)
FIELDS = [
    {"name": "what", "type": "longtext", "required": True},
    {"name": "raised_by", "type": "participant"},
    {"name": "since", "type": "date", "required": True},
    {"name": "page", "type": "page"},
    {"name": "status", "type": "enum", "options": ["open", "done"], "required": True},
]
SECRET = "The words of this conversation"


class World:
    def __init__(self, core: Core, admin: Principal) -> None:
        self.core, self.admin = core, admin

    def add(self, name: str, *patterns: str, kind: Kind = Kind.AGENT) -> Principal:
        who = self.core.identities.add(name, kind)
        for pattern in patterns:
            self.core.permissions.grant(who, by=self.admin, pattern=pattern)
        return who

    def run(self, who: Principal, tool: str, **args: Any) -> Any:
        answer = run_tool(self.core, who, tools_of(self.core)[tool], args)
        if answer.is_error:
            raise ToolError(str(answer.content))
        return answer.structured_content

    def give(self, author: Principal, to: Principal, text: str = SECRET, **start: Any) -> str:
        """A task in a new conversation; its message's id."""
        made = self.run(author, "hub_start", title="Plan", members=[to.name], **start)
        message = self.run(
            author,
            "hub_post",
            conversation=made["conversation"]["id"],
            text=text,
            kind="task",
            assignee=to.name,
        )
        return str(message["message"]["id"])

    def column(self, message: str) -> str:
        with self.core.store.reading() as conn:
            row = conn.execute("SELECT status FROM comm_message WHERE id = ?", (message,))
            return str(row.fetchone()[0])

    def entry(self, who: Principal, key: str, version: int, **data: Any) -> Any:
        full = {"what": "Pick a day", "since": "2026-12-01", "status": "open", **data}
        retired = full.pop("retired", False)
        return self.run(
            who, "reg_write", name="waiting", key=key, data=full, base_version=version,
            retired=retired,
        )  # fmt: skip

    def shown(self, who: Principal, key: str) -> Any:
        listed = self.run(who, "reg_list", name="waiting", retired=True)["entries"]
        return next(e for e in listed if e["key"] == key)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    core = build_core(tmp_path / "data")
    admin = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    yield World(core, admin)
    core.store.close()


# -- conversations ------------------------------------------------------------


def test_a_conversation_task_is_a_task_that_copies_no_word(world: World) -> None:
    author, member = world.add("author", *HUB, *BOARD), world.add("member", *HUB, *BOARD)
    other = world.add("other", *BOARD)
    message = world.give(author, member)

    (mine,) = world.run(member, "task_list")["tasks"]
    assert (mine["id"], mine["board"], mine["status"]) == ("T-1", "estate", "todo")
    assert (mine["title"], mine["title_label"]) == (SECRET, None)
    assert mine["owner"]["name"] == "member"
    assert mine["created_by"]["name"] == "author"
    assert mine["links"] == [{"kind": "message", "ref": message}]

    seen = world.run(other, "task_get", id="T-1")
    assert seen["task"]["title"] == "Task from a conversation"
    assert seen["task"]["title_label"] == "tasks.from_conversation"
    assert SECRET not in json.dumps(seen)
    assert world.run(other, "task_list", owner="anyone", query="words")["tasks"] == []
    with world.core.store.reading() as conn:
        for table in ("task", "task_version", "audit_log"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            assert SECRET not in str([tuple(r) for r in rows])


def test_sending_the_shown_title_back_does_not_copy_it(world: World) -> None:
    author, member = world.add("author", *HUB, *BOARD), world.add("member", *HUB, *BOARD)
    world.give(author, member)
    world.run(member, "task_update", id="T-1", version=1, title=SECRET, due="2027-01-31")
    assert task_store.Tasks(world.core.store).get(1).title == ""
    world.run(member, "task_update", id="T-1", version=2, title="An own title")
    assert task_store.Tasks(world.core.store).get(1).title == "An own title"


def test_the_board_of_the_space_else_estate(world: World) -> None:
    author, member = world.add("author", *HUB), world.add("member", *HUB)
    world.run(world.admin, "board_list")
    store = task_store.Tasks(world.core.store)
    store.add_board(world.admin, "household", "Household", None)
    store.add_board(world.admin, "old", "Old", None)
    store.change_board("old", archived=True)
    for number, (space, board) in enumerate(
        [("household", "household"), ("old", "estate"), ("other", "estate")], 1
    ):
        world.give(author, member, domain=space)
        assert store.get(number).board == board


def test_one_state_in_both_places(world: World) -> None:
    """The assignee needs no right on the board; the board's words come back on the message."""
    author, member = world.add("author", *HUB), world.add("member", *HUB)
    keeper = world.add("keeper", *BOARD)
    message = world.give(author, member)

    def task() -> tuple[str, str | None]:
        found = world.run(keeper, "task_get", id="T-1")["task"]
        return found["status"], found["outcome"]

    world.run(member, "hub_task_status", message=message, status="accepted")
    assert task() == ("doing", None)
    world.run(keeper, "task_move", id="T-1", status="waiting", waiting_on="a part")
    assert world.column(message) == "accepted"
    world.run(member, "hub_task_status", message=message, status="done")
    assert task() == ("done", "done")

    world.run(keeper, "task_reopen", id="T-1")
    assert world.column(message) == "open"
    assert world.run(member, "hub_attention")["counts"]["task"] == 1
    world.run(keeper, "task_close", id="T-1", outcome="dropped")
    assert world.column(message) == "refused"
    world.run(keeper, "task_undo", id="T-1", to_version=2)
    assert world.column(message) == "accepted"


def test_a_task_given_to_someone_else_on_the_board_leaves_the_assignee(world: World) -> None:
    author, member = world.add("author", *HUB), world.add("member", *HUB)
    keeper = world.add("keeper", *BOARD)
    message = world.give(author, member)
    world.run(keeper, "task_update", id="T-1", version=1, owner="keeper")
    assert world.run(member, "hub_attention")["counts"]["task"] == 0
    with pytest.raises(ToolError, match="someone else"):
        world.run(member, "hub_task_status", message=message, status="done")


def test_message_and_task_are_written_together_or_not(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    author, member = world.add("author", *HUB), world.add("member", *HUB)
    message = world.give(author, member)
    monkeypatch.setattr(task_store, "MAX_OPEN", 1)
    with pytest.raises(ToolError, match="at most 1 open"):
        world.give(author, member, "Another thing altogether")
    with world.core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM comm_message").fetchone()[0] == 1

    def broken(*_: Any, **__: Any) -> None:
        raise task_store.Conflict("no")

    monkeypatch.setattr(task_store.Tasks, "change", broken)
    with pytest.raises(ToolError, match="no"):
        world.run(member, "hub_task_status", message=message, status="done")
    assert world.column(message) == "open"


def test_the_assignee_hears_it_once_and_where_they_can_read_it(world: World) -> None:
    core = world.core
    author = world.add("author", *HUB)
    outsider = world.add("person-a", *HUB, kind=Kind.PERSON)
    reader = world.add("person-b", *HUB, *BOARD, kind=Kind.PERSON)
    world.give(author, outsider)
    world.give(author, reader)
    world.run(outsider, "hub_start", title="Own", members=["author"])
    with core.store.reading() as conn:
        sent = conn.execute("SELECT principal, title, link, body FROM push_message").fetchall()
        told = conn.execute("SELECT principal, ref FROM push_told ORDER BY ref").fetchall()
    links = {str(r[0]): str(r[2]) for r in sent}
    # One message each, from the tasks domain only: the conversation adds none of its own.
    assert sorted(str(r[3]) for r in sent) == ["T-1", "T-2"]
    assert [tuple(r) for r in told] == [(outsider.id, "task:T-1:v1"), (reader.id, "task:T-2:v1")]
    assert links[outsider.id].startswith("#/conversations?c=")
    assert links[reader.id] == "#/tasks?id=T-2"
    assert SECRET not in str([tuple(r) for r in sent])


# -- the register waiting -----------------------------------------------------


@pytest.fixture
def register(world: World) -> Principal:
    keeper = world.add("keeper", *REGISTERS, *BOARD)
    world.run(keeper, "reg_define", name="waiting", title="Waiting", fields=FIELDS)
    return keeper


def test_waiting_is_an_ordinary_register_until_the_import(
    world: World, register: Principal
) -> None:
    world.entry(register, "day", 0)
    assert world.run(register, "task_list", owner="anyone")["tasks"] == []
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    tasks_import(world.core, "person-a", apply=True)
    (task,) = world.run(register, "task_list", owner="anyone")["tasks"]
    assert (task["title"], task["owner"]["name"]) == ("Pick a day", "person-a")


def test_waiting_and_its_task_follow_each_other(world: World, register: Principal) -> None:
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    tasks_import(world.core, "person-a", apply=True)
    long = "First line\n" + "word " * 60
    world.entry(register, "day", 0, what=long)

    def task() -> Any:
        return world.run(register, "task_get", id="T-1")["task"]

    assert (task()["status"], task()["owner"]["name"]) == ("todo", "person-a")
    assert len(task()["title"]) == 200
    assert task()["text"] == long.strip()

    world.entry(register, "day", 1, what="Shorter")
    assert (task()["title"], task()["text"]) == ("Shorter", "")
    world.run(register, "task_move", id="T-1", status="doing")
    assert world.shown(register, "day")["version"] == 2

    world.run(register, "task_close", id="T-1", outcome="refused")
    shown = world.shown(register, "day")
    assert (shown["data"]["status"], shown["version"], shown["reason"]) == ("done", 3, "T-1")
    # Someone who read the entry before that cannot open it again unseen.
    with pytest.raises(ToolError, match="version 3"):
        world.entry(register, "day", 2, what="Stale")
    world.entry(register, "day", 3, what="Shorter")
    assert task()["status"] == "todo"
    world.entry(register, "day", 4, what="Shorter", status="done")
    assert (task()["status"], task()["outcome"]) == ("done", "done")
    world.run(register, "task_reopen", id="T-1")
    assert world.shown(register, "day")["data"]["status"] == "open"
    world.entry(register, "day", 6, what="Shorter", retired=True)
    assert task()["outcome"] == "dropped"
    assert world.shown(register, "day")["version"] == 7
    # Putting an entry back in use is for who may write the register, not for the board.
    with pytest.raises(ToolError, match="retired"):
        world.run(register, "task_reopen", id="T-1")
    assert task()["status"] == "done"
    world.entry(register, "day", 7, what="Shorter")
    assert task()["status"] == "todo"


def test_a_done_entry_makes_a_task_only_when_it_opens(world: World, register: Principal) -> None:
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    tasks_import(world.core, "person-a", apply=True)
    world.entry(register, "day", 0, status="done")
    assert world.run(register, "task_list", owner="anyone")["tasks"] == []
    world.entry(register, "day", 1)
    assert world.run(register, "task_get", id="T-1")["task"]["title"] == "Pick a day"


# -- the import ---------------------------------------------------------------


def _before_the_import(world: World) -> dict[str, str]:
    """Conversation tasks as ``mvd hub import`` leaves them: without a task."""
    author, member = world.add("author", *HUB, *BOARD), world.add("member", *HUB)
    port, world.core.tasks.port = world.core.tasks.port, None
    ids = {s: world.give(author, member, f"Do thing {s}") for s in ("open", "accepted", "done")}
    ids["refused"] = world.give(author, member, "Not this one")
    for status in ("accepted", "done", "refused"):
        world.run(member, "hub_task_status", message=ids[status], status=status)
    world.core.tasks.port = port
    return ids


def _rows(world: World) -> str:
    """Everything the import must leave alone."""
    with world.core.store.reading() as conn:
        return str(
            [
                [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                for t in ("comm_message", "docs_entry", "push_message")
            ]
        )


def test_the_import_makes_a_task_of_each_and_runs_again_safely(
    world: World, register: Principal
) -> None:
    ids = _before_the_import(world)
    raiser = world.add("raiser")
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    world.entry(register, "day", 0, raised_by="raiser")
    world.entry(register, "over", 0, what="Long ago", status="done")
    world.entry(register, "gone", 0, what="Not needed")
    world.entry(register, "gone", 1, what="Not needed", retired=True)
    before = _rows(world)

    dry = tasks_import(world.core, "person-a", apply=False)
    assert (dry.messages, dry.open_messages, dry.waiting, dry.skipped) == (4, 2, 1, 0)
    store = task_store.Tasks(world.core.store)
    assert store.find(["estate"]) == []
    assert store.waiting_owner() is None

    done = tasks_import(world.core, "person-a", apply=True)
    assert done.applied
    assert (done.messages, done.waiting) == (4, 1)
    assert _rows(world) == before

    day = store.get(1)  # the oldest first
    assert (day.title, day.created_by, day.created_at[:10]) == (
        "Pick a day",
        raiser.id,
        "2026-12-01",
    )
    expected = {
        "open": ("todo", None),
        "accepted": ("doing", None),
        "done": ("done", "done"),
        "refused": ("done", "refused"),
    }
    for status, message in ids.items():
        task = store.get(store.sourced("message", message) or 0)
        assert (task.status, task.outcome, task.title) == (*expected[status], "")
        assert (task.closed_at is None) == (task.status != "done")
        assert [v["change"] for v in store.versions(task.number)] == ["imported"]

    again = tasks_import(world.core, "person-a", apply=True)
    assert (again.messages, again.waiting, again.skipped) == (0, 0, 5)
    assert _rows(world) == before


def test_a_message_without_a_task_keeps_working(world: World) -> None:
    ids = _before_the_import(world)
    member = world.core.identities.by_name("member")
    assert member is not None
    assert world.run(member, "hub_attention")["counts"]["task"] == 1
    world.run(member, "hub_task_status", message=ids["open"], status="done")
    assert world.column(ids["open"]) == "done"


def test_the_import_copes_with_unchecked_entries(world: World, register: Principal) -> None:
    """The hub import copies entry data as it was."""
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    world.entry(register, "day", 0)
    odd = {"what": "Two\nlines", "since": "last spring", "page": ["a", "b"], "raised_by": ["x"],
           "status": "open"}  # fmt: skip
    with world.core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO docs_entry SELECT register, key, 2, ?, retired, reason, author, actor,"
            " created_at FROM docs_entry",
            (json.dumps(odd),),
        )
    tasks_import(world.core, "person-a", apply=True)
    task = task_store.Tasks(world.core.store).get(1)
    assert (task.title, task.text, task.links) == ("Two lines", "Two\nlines", [])
    assert datetime.fromisoformat(task.created_at).year > 2025


def test_the_import_refuses_a_waiting_register_of_another_shape(
    world: World, register: Principal
) -> None:
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    fields = [*FIELDS[:-1], {"name": "status", "type": "enum", "options": ["open", "closed"]}]
    world.run(register, "reg_define", name="waiting", title="Waiting", fields=fields)
    with pytest.raises(TASKS_IMPORT_ERRORS, match="open or done"):
        tasks_import(world.core, "person-a", apply=False)


def test_the_import_refuses_more_than_a_board_holds(
    world: World, register: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    world.entry(register, "day", 0)
    monkeypatch.setattr("mvd.tasks.importer.MAX_OPEN", 0)
    with pytest.raises(TASKS_IMPORT_ERRORS, match="open tasks"):
        tasks_import(world.core, "person-a", apply=False)


def test_the_waiting_owner_is_an_active_person_who_reads_the_board(world: World) -> None:
    world.add("agent-a", *BOARD)
    world.add("person-b", kind=Kind.PERSON)
    for name in ("agent-a", "person-b", "nobody-here"):
        with pytest.raises(TASKS_IMPORT_ERRORS):
            tasks_import(world.core, name, apply=True)


def test_the_command_prints_counts_only(
    world: World, register: Principal, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _before_the_import(world)
    world.entry(register, "day", 0)
    world.add("person-a", *BOARD, kind=Kind.PERSON)
    world.core.store.close()
    args = ["tasks", "import", "--data", str(tmp_path / "data"), "--waiting-owner"]
    assert cli.main([*args, "nobody-here"]) != 0
    assert cli.main([*args, "person-a"]) == 0
    assert cli.main([*args, "person-a", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "4" in out
    assert "Pick a day" not in out
    assert "Do thing" not in out
    with sqlite3.connect(tmp_path / "data" / "mvd.db") as conn:
        assert conn.execute("SELECT count(*) FROM task").fetchone()[0] == 5
