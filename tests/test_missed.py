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
from mvd.communication import missed
from mvd.communication.conversations import MANAGE, READ, TASK_ASSIGN, WRITE, Conversations
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import COOKIE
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
        return missed.look(self.core, datetime.now(UTC) + timedelta(hours=hours))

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


def test_who_sees_the_task_sees_only_what_they_may(world: World) -> None:
    world.on()
    world.post()
    world.later()
    from mvd.tasks import Service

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
    subject = f"conversation:{world.chat}"
    assert world.cases("communication.missed") == [(subject, True)]
    world.later(60)
    assert len(world.cases("communication.missed")) == 1
    world.chats.mark_read(other, world.chat, None)
    world.later()
    assert world.cases("communication.missed") == [(subject, False)]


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


@pytest.mark.parametrize("why", ["muted", "stopped", "left", "off", "task", "not named"])
def test_what_is_not_missed(world: World, why: str) -> None:
    from mvd.communication import muting

    world.on()
    store = world.core.store
    if why == "task":
        world.chats.post(
            world.admin,
            world.chats.visible(world.admin, world.chat),
            "@agent-b do it",
            kind="task",
            assignee=world.reader.id,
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
    assert world.tasks()[0].status == "done"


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
