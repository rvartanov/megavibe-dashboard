"""Messages that were not read in time (ADR 0023 decision 6): a task for who was named, a case
where no task can be, and nothing at all until a person turns it on. Invented names and texts."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.communication import Service as Conversation
from mvd.communication import look_for_missed, missed, muting
from mvd.communication.conversations import MANAGE, OVERSEE, READ, TASK_ASSIGN, WRITE, Conversations
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import COOKIE
from mvd.tasks import Service
from mvd.tasks import store as task_store
from mvd.tasks.port import new_fields
from mvd.tasks.store import Tasks

MVD = "https://mvd.example.test"
API = "/api/communication"
WORDS = "The garden gate is open"
KEY = "ghp_" + "x1" * 15


class World:
    def __init__(self, core: Core, client: TestClient) -> None:
        self.core, self.client = core, client
        self.chats = Conversations(core.store)
        self.admin = core.identities.add("admin", Kind.PERSON)
        grant = core.permissions.grant
        grant(self.admin, by=self.admin, bootstrap=True, role="admin")
        for action in (MANAGE, TASK_ASSIGN, "tasks.*"):
            grant(self.admin, by=self.admin, bootstrap=True, pattern=action)
        self.writer = self.add("agent-a")
        self.reader = self.add("agent-b", "tasks.*")
        members = [self.writer.name, self.reader.name]
        self.chat = self.chats.start(self.admin, "Secret plan", members=members).id

    def add(self, name: str, *patterns: str) -> Principal:
        who = self.core.identities.add(name, Kind.AGENT)
        for pattern in patterns:
            self.core.permissions.grant(who, by=self.admin, pattern=pattern)
        return who

    def on(self, hours: int | None = 4) -> None:
        missed.watch(self.core.store, self.chat, hours, self.admin.actor)

    def post(self, text: str = WORDS, to: str = "agent-b", **more: Any) -> str:
        chat = self.chats.visible(self.writer, self.chat)
        return self.chats.post(self.writer, chat, f"@{to} {text}", **more).id

    def later(self, hours: float = 5) -> int:
        return look_for_missed(self.core, now=datetime.now(UTC) + timedelta(hours=hours))

    def tasks(self) -> list[Any]:
        store = Tasks(self.core.store)
        with self.core.store.reading() as conn:
            rows = conn.execute("SELECT number FROM task ORDER BY number").fetchall()
        return [store.get(int(r[0])) for r in rows]

    def cases(self, kind: str) -> list[tuple[str, bool]]:
        with self.core.store.reading() as conn:
            rows = conn.execute(
                "SELECT subject, closed_at IS NULL FROM concierge_case WHERE kind = ?", (kind,)
            ).fetchall()
        return [(str(r[0]), bool(r[1])) for r in rows]

    def calm(self) -> None:
        """As if the last news of every case was a while ago."""
        with self.core.store.unit() as conn:
            conn.execute("UPDATE concierge_case_entry SET at = '2026-01-01T00:00:00.000000+00:00'")

    def browser(self, who: Principal) -> TestClient:
        token = self.core.identities.issue_token(who.id, "page")[1]
        self.client.cookies.clear()
        self.client.cookies.set(COOKIE, self.core.sessions.start_with_token(token)[0])
        return self.client


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    core = build_core(tmp_path / "data", origins=[MVD])
    with TestClient(create_app(core), base_url=MVD, headers={"Origin": MVD}) as client:
        yield World(core, client)
    core.store.close()


def test_nothing_happens_until_it_is_turned_on(world: World) -> None:
    world.post()
    assert world.later() == 0
    world.on()  # what was written before does not count
    assert world.later(100) == 0
    assert world.tasks() == []


def test_a_missed_message_becomes_one_task_that_closes_once_read(world: World) -> None:
    world.on()
    message = world.post()
    assert world.later(3) == 0
    assert world.later() == 1
    assert world.later(50) == 0
    (task,) = world.tasks()
    assert (task.owner_kind, task.owner, task.status) == ("principal", world.reader.id, "todo")
    assert task.links == [{"kind": "message", "ref": message}]
    assert task.title == ""
    assert "garden" not in task.text
    assert "Secret" not in task.text
    # A second one joins the task that is there.
    world.post("And the shed")
    assert world.later() == 1
    assert len(world.tasks()) == 1
    world.chats.mark_read(world.reader, world.chat, None)
    world.later()
    assert world.tasks()[0].status == "done"
    # What is missed after that is new.
    world.post("And the pond")
    assert world.later() == 1
    assert [t.status for t in world.tasks()] == ["done", "todo"]


def test_a_task_that_was_closed_or_given_away_is_left_alone(world: World) -> None:
    world.on()
    world.post()
    world.later()
    store, (task,) = Tasks(world.core.store), world.tasks()
    store.change(
        world.reader, task, {"owner_kind": "principal", "owner": world.admin.id}, "updated"
    )
    world.chats.mark_read(world.reader, world.chat, None)
    world.later()
    assert world.tasks()[0].status == "todo"


@pytest.mark.parametrize("how", ["closed", "given away"])
def test_what_is_missed_after_that_gets_a_task_of_its_own(world: World, how: str) -> None:
    world.on()
    world.post()
    world.later()
    store, (task,) = Tasks(world.core.store), world.tasks()
    done = {"status": "done", "outcome": "done", "note": "", "waiting_on": ""}
    fields = done if how == "closed" else {"owner": world.admin.id}
    store.change(world.reader, task, fields, "updated")
    assert world.later() == 0
    world.post("And the pond")
    assert world.later() == 1
    assert [(t.owner, t.status) for t in world.tasks()][1:] == [(world.reader.id, "todo")]


def test_mvd_made_it_and_no_ai_of_its_own_works_on_it(world: World) -> None:
    world.on()
    world.post()
    world.later()
    service, (task,) = Service(world.core, world.core.perform), world.tasks()
    assert service.show(world.reader, task)["created_by"]["name"] == "MVD"
    port = world.core.tasks.port
    assert port is not None
    Tasks(world.core.store).comment(world.admin, task, "Look at this")
    assert port.turns(world.reader) == []
    world.chats.mark_read(world.reader, world.chat, None)
    look_for_missed(world.core, read_only=True)
    history = service.versions(world.reader, world.tasks()[0])
    assert [(v["change"], v["author_name"]) for v in history] == [
        ("missed_read", "MVD"),
        ("missed", "MVD"),
    ]


def test_what_is_passed_over_holds_nobody_else_up(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(missed, "MOST", 2)
    world.on()
    loud = world.add("agent-e")
    world.chats.add_member(world.admin, world.chat, loud.name)
    for n in range(4):
        chat = world.chats.visible(loud, world.chat)
        world.chats.post(loud, chat, f"@agent-b number {n} {'x' * n}", repeats=True)
    muting.mute(world.core.store, world.reader.id, loud.id, True)
    world.post()
    assert world.later() == 1


def test_who_lost_the_right_to_oversee_gets_nothing(world: World) -> None:
    watcher = world.add("agent-w", "tasks.*")
    right = world.core.permissions.grant(
        watcher, by=world.admin, bootstrap=True, pattern=OVERSEE, scope="conversation:general"
    )
    chats = Conversation(world.core, world.core.perform)
    chats.conversations(watcher)
    world.chats = chats.store
    world.on()
    world.post(to="agent-w")
    world.later()
    assert [t.owner for t in world.tasks()] == [watcher.id]
    world.post("And the pond", to="agent-w")
    world.core.permissions.revoke(right.id)
    world.later()
    assert [(t.status, t.outcome) for t in world.tasks()] == [("done", "dropped")]


def test_a_round_looks_only_at_what_was_not_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.on()
    asked: list[str] = []
    with world.core.store.unit() as conn:
        conn.set_trace_callback(asked.append)
        missed._due(world.core.store, datetime.now(UTC))
        conn.set_trace_callback(None)
        (query,) = [q for q in asked if "comm_watch" in q]
        plan = [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + query)]
    whole = [p for p in plan if p.startswith("SCAN") and "VIRTUAL TABLE" not in p]
    assert len(whole) <= 1, plan
    assert any("comm_message_by_conversation (conversation=? AND seq>?)" in p for p in plan), plan


def test_who_sees_the_task_sees_only_what_they_may(world: World) -> None:
    world.on()
    world.post()
    world.later()
    outsider = world.add("agent-c", "tasks.*")
    service, (task,) = Service(world.core, world.core.perform), world.tasks()
    assert "garden" in service.show(world.reader, task)["title"]
    assert "garden" not in str(service.show(outsider, task))
    assert "Secret" not in str(service.show(outsider, task))


def test_who_reads_no_board_gets_a_case_instead(world: World) -> None:
    other = world.add("agent-d")
    world.chats.add_member(world.admin, world.chat, other.name)
    world.on()
    world.post(to="agent-d")
    assert world.later() == 1
    assert world.tasks() == []
    subject = f"conversation:agent-d@{world.chat}"
    assert world.cases("communication.missed") == [(subject, True)]
    world.later(60)
    assert len(world.cases("communication.missed")) == 1
    world.chats.mark_read(other, world.chat, None)
    world.calm()
    world.later()
    assert world.cases("communication.missed") == [(subject, False)]


def test_a_case_closed_by_hand_comes_back_for_what_is_missed_later(world: World) -> None:
    other = world.add("agent-d")
    world.chats.add_member(world.admin, world.chat, other.name)
    world.on()
    world.post(to="agent-d")
    world.later()
    with world.core.store.unit() as conn:
        conn.execute("UPDATE concierge_case SET closed_at = '2027-01-01', closed_by = 'person:x'")
    world.later()
    assert [is_open for _, is_open in world.cases("communication.missed")] == [False]
    world.chats.mark_read(other, world.chat, None)
    world.post("And the pond", to="agent-d")
    world.later()
    assert [is_open for _, is_open in world.cases("communication.missed")] == [False, True]


def test_who_reads_says_nothing_about_somebody_else(world: World) -> None:
    world.on()
    both = [world.add(name) for name in ("agent-d", "agent-e")]
    for one in both:
        world.chats.add_member(world.admin, world.chat, one.name)
        world.post(to=one.name)
    world.later()
    with world.core.store.unit() as conn:
        conn.execute("UPDATE concierge_case SET closed_at = '2027-01-01', closed_by = 'person:x'")
    world.chats.mark_read(both[0], world.chat, None)
    world.later()
    assert [is_open for _, is_open in world.cases("communication.missed")] == [False, False]


def test_a_full_board_gives_way_to_the_next_and_then_to_a_case(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Tasks(world.core.store)
    store.add_board(world.admin, "garden", "Garden", {})
    chat = world.chats.start(world.admin, "Two", members=["agent-a", "agent-b"], space="garden").id
    world.chat = chat
    world.on()
    monkeypatch.setattr(task_store, "MAX_OPEN", 1)
    other = {**new_fields(world.admin.id, None, "Dig")}
    store.add(world.admin, "garden", other)
    world.post()
    world.later()
    assert [t.board for t in world.tasks()] == ["garden", "estate"]
    store.change(world.reader, world.tasks()[1], {"owner": world.admin.id}, "updated")
    world.post("And the pond")
    world.later()
    assert len(world.tasks()) == 2
    assert world.cases("communication.missed") == [(f"conversation:agent-b@{chat}", True)]


def test_a_key_in_a_missed_message_is_a_case_without_the_key(world: World) -> None:
    world.on()
    world.post(f"use {KEY}")
    world.later()
    assert world.cases("communication.secret") == [(f"conversation:{world.chat}", True)]
    with world.core.store.reading() as conn:
        for table in ("concierge_case", "task", "concierge_signal"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                assert KEY not in str([tuple(r) for r in rows])
    assert KEY not in str([e.target for e in world.core.audit.entries()])


@pytest.mark.parametrize(
    "why", ["muted", "stopped", "left", "off", "task", "task of another", "not named"]
)
def test_what_is_not_missed(world: World, why: str) -> None:
    world.on()
    store = world.core.store
    if why.startswith("task"):
        world.chats.post(
            world.admin,
            world.chats.visible(world.admin, world.chat),
            "@agent-b do it",
            kind="task",
            assignee=(world.reader if why == "task" else world.writer).id,
        )
    elif why == "not named":
        world.chats.post(world.writer, world.chats.visible(world.writer, world.chat), WORDS)
    else:
        world.post()
    if why == "muted":
        muting.mute(store, world.reader.id, world.writer.id, True)
    elif why == "stopped":
        muting.stop(store, world.writer.id, True, world.admin.actor)
    elif why == "left":
        world.chats.leave(world.reader, world.chat)
    elif why == "off":
        world.on(None)
    before = len(world.tasks())
    assert world.later() == 0
    assert len(world.tasks()) == before


def test_who_leaves_ends_it(world: World) -> None:
    world.on()
    world.post()
    world.later()
    world.chats.leave(world.reader, world.chat)
    world.later()
    assert (world.tasks()[0].status, world.tasks()[0].outcome) == ("done", "dropped")


def test_only_a_person_who_manages_members_turns_it_on(world: World) -> None:
    url = f"{API}/conversations/{world.chat}/missed"
    token = world.core.identities.issue_token(world.reader.id, "t")[1]
    world.core.permissions.grant(world.reader, by=world.admin, pattern=MANAGE)
    headers = {"Authorization": f"Bearer {token}"}
    assert world.client.put(url, json={"hours": 4}, headers=headers).status_code in (401, 403)
    assert world.client.get(url, headers=headers).json()["may"] is False

    page = world.browser(world.admin)
    assert page.get(url).json() == {"hours": None, "choices": [4, 24, 72], "may": True}
    assert page.put(url, json={"hours": 5}).status_code == 400
    assert page.put(url, json={"hours": 24}).status_code == 204
    assert page.get(url).json()["hours"] == 24
    assert page.put(url, json={"hours": None}).status_code == 204
    assert page.get(url).json()["hours"] is None

    guest = world.core.identities.add("guest", Kind.PERSON)
    for right in (READ, WRITE):
        world.core.permissions.grant(guest, by=world.admin, pattern=right)
    world.chats.add_member(world.admin, world.chat, guest.name)
    page = world.browser(guest)
    assert page.get(url).json()["may"] is False
    assert page.put(url, json={"hours": 4}).status_code == 403
    private = world.chats.start(world.admin, "Two", members=["agent-a"], private=True).id
    page = world.browser(world.admin)
    answer = page.put(f"{API}/conversations/{private}/missed", json={"hours": 4})
    assert answer.status_code == 400
