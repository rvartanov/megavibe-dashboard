"""The AI that answers as the Concierge inside MVD (ADR 0023, step 1): off until everything is
there, with the asker's own rights, within the limit, and stopped at once when asked. No test
reaches a provider."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from mvd.ai import claude as model
from mvd.app import build_core, create_app
from mvd.cli import main
from mvd.concierge import ai as ai_module
from mvd.concierge import own, runner
from mvd.concierge.ai import (
    ALONE,
    KEY,
    MONTH,
    PER_HOUR,
    PROVIDER,
    READ,
    RESUME,
    STOP,
    Ai,
    Job,
)
from mvd.concierge.cases import Cases
from mvd.concierge.threads import ASK, MAX_TEXT, THREAD_READ, THREAD_REPLY, Threads
from mvd.core.actions import Risk
from mvd.core.aiport import Answer, Choice, ModelError, Stopped
from mvd.core.approvals import RequestContext, request_digest
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Kind, Principal
from mvd.core.language import set_language
from mvd.core.mcp import run_tool, tools_of
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE
from mvd.tasks import Service as Tasks

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
CASES = "concierge.case.read"
PAGES = "docs.page.read"


@pytest.fixture
def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Core]:
    key = tmp_path / "ai.key"
    key.write_text("made-up-key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setenv("MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE", str(key))
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    # Not entered: the rounds of the running server stay off, each test runs its own.
    return TestClient(create_app(core), base_url=MVD)


@pytest.fixture
def maintainer(core: Core) -> Principal:
    who = core.identities.add("maintainer", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in (
        "core.grant.manage",
        "core.role.manage",
        "core.principal.manage",
        "core.token.issue",
        RESUME,
    ):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _person(core: Core, maintainer: Principal, name: str, *actions: str) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    for action in (ASK, *actions):
        core.permissions.grant(who, by=maintainer, pattern=action)
    return who


def _agent(core: Core, maintainer: Principal, *actions: str, reply: Mode = Mode.FREE) -> Principal:
    role = core.roles.create_role("concierge", by=maintainer)
    for pattern in (THREAD_READ, *actions):
        core.permissions.grant_holder(role.holder, by=maintainer, pattern=pattern)
    core.permissions.grant_holder(role.holder, by=maintainer, pattern=THREAD_REPLY, mode=reply)
    agent = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    core.roles.assign(role.id, by=maintainer, principal=agent)
    own.remember(core, agent.id)
    return agent


def _on(core: Core, **settings: Any) -> None:
    core.settings.save(PROVIDER, "anthropic", "person:maintainer")
    for key, value in settings.items():
        core.settings.save(key, value, "person:maintainer")


def _ask(
    core: Core,
    who: Principal,
    text: str = "what is wrong?",
    *,
    own: bool = True,
    strong: bool = False,
) -> str:
    thread, _ = Threads(core.store, core.audit).open(who, text, own=own, instruction=strong)
    return thread.id


def _said(core: Core, thread: str) -> list[str]:
    return [m.body for m in Threads(core.store, core.audit).messages(thread) if m.concierge]


def _on_role(core: Core, maintainer: Principal, pattern: str, **more: Any) -> None:
    role = core.roles.role_by_name("concierge")
    assert role is not None
    core.permissions.grant_holder(role.holder, by=maintainer, pattern=pattern, **more)


def _audit(core: Core) -> list[tuple[str, str, str, str]]:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT actor, action, target, outcome FROM audit_log ORDER BY seq")
        return [(str(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in rows]


def _answer(text: str = "", *calls: tuple[str, Any], cost: int = 1000, stop: str = "") -> Answer:
    used = tuple((f"call_{i}", name, args) for i, (name, args) in enumerate(calls))
    return Answer(
        stop or ("tool_use" if calls else "end_turn"),
        [{"type": "text", "text": text or "-"}],
        text,
        used,
        cost,
        10,
        5,
    )


class Fake:
    """Stands in for the provider: gives the answers in order and keeps what it was sent."""

    def __init__(self, *answers: Answer | Exception | Callable[[], Answer]) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def __call__(self, key: str, name: str, **request: Any) -> Answer:
        assert key == "made-up-key"
        self.sent.append({**request, "messages": list(request["messages"]), "model": name})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, Answer) else answer()

    def results(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.sent[-1]["messages"][-1]["content"]
        return found

    def tools(self) -> set[str]:
        return {t["name"] for t in self.sent[0]["tools"]}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Fake]:
    def make(*answers: Any) -> Fake:
        made = Fake(*answers)
        monkeypatch.setattr(model, "ask", made)
        return made

    return make


# -- on and off --------------------------------------------------------------------------


def test_off_by_default_and_nothing_leaves(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake()
    _agent(core, maintainer)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    assert Ai(core).state() == "off"
    assert runner.run_once(core) is False
    assert provider.sent == []
    assert _said(core, thread) == []


def test_not_set_up_with_a_role_that_may_not_answer(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _on(core)
    _ask(core, _person(core, maintainer, "person-a"))
    _agent(core, maintainer, reply=Mode.APPROVE)
    assert Ai(core).state() == "no_role"
    assert runner.run_once(core) is False
    assert provider.sent == []


def test_not_set_up_without_a_key(
    core: Core, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE")
    _on(core)
    _agent(core, maintainer)
    assert Ai(core).missing() == (KEY,)
    assert Ai(core).ready() is None


# -- an answer ---------------------------------------------------------------------------


def test_it_answers_and_everything_is_in_the_log(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", ("concierge_cases", {})), _answer("Nothing is wrong."))
    _agent(core, maintainer, CASES)
    _on(core)
    person = _person(core, maintainer, "person-a", CASES)
    thread = _ask(core, person)
    assert runner.run_once(core) is True
    assert _said(core, thread) == ["Nothing is wrong."]
    assert provider.sent[0]["messages"] == [{"role": "user", "content": "what is wrong?"}]
    assert provider.results()[0]["is_error"] is False
    assert json.loads(provider.results()[0]["content"]) == {"cases": []}
    assert Ai(core).spent() == 2000
    ref = f"concierge:{thread}#1"
    entries = _audit(core)
    who = "role:concierge via agent:concierge"
    assert (who, THREAD_REPLY, f"ai {ref} model={model.OPUS}", "started") in entries
    assert (
        f"{who} instruction={ref} on behalf of person:person-a",
        CASES,
        "tool=concierge_cases",
        "ok",
    ) in entries
    done = f"ai {ref} model={model.OPUS} requests=2 tools=1 changes=0 cost=$0.00"
    done += f" by=anthropic/{model.OPUS}"
    assert (who, THREAD_REPLY, done, "ok") in entries
    assert not any("what is wrong" in str(e) or "Nothing is wrong" in str(e) for e in entries)
    assert runner.run_once(core) is False  # once


def test_the_conversation_goes_along_and_only_that_one(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("first"), _answer("second"))
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    other = _person(core, maintainer, "person-b")
    threads = Threads(core.store, core.audit)
    thread = _ask(core, person, "one")
    runner.run_once(core)
    closed = _ask(core, other, "a secret of someone else")
    threads.close(other, closed)
    threads.write(person, thread, "two", own=True)
    runner.run_once(core)
    assert provider.sent[1]["messages"] == [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "first"},
        {"role": "user", "content": "two"},
    ]
    assert "someone else" not in str(provider.sent)


def test_it_reads_no_more_than_the_person_may(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake(
        _answer("", ("hb_list", {}), ("concierge_cases", {})), _answer("You may not see that.")
    )
    _agent(core, maintainer, CASES, PAGES)
    _on(core)
    _ask(core, _person(core, maintainer, "person-a", CASES))
    runner.run_once(core)
    assert provider.tools() == {"concierge_case", "concierge_cases"}
    refused, allowed = provider.results()
    assert refused["is_error"] is True
    assert allowed["is_error"] is False


def test_it_reads_no_more_than_the_role_may(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake(_answer("hello"))
    _agent(core, maintainer, CASES)
    _on(core)
    _ask(core, _person(core, maintainer, "person-a", CASES, PAGES))
    runner.run_once(core)
    assert provider.tools() == {"concierge_case", "concierge_cases"}


def test_an_exception_on_the_role_counts_for_what_the_ai_reads(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person = _person(core, maintainer, "person-a", "tasks.*")
    tools = tools_of(core)
    Tasks(core, core.perform).store.add_board(maintainer, "kept-apart", "Kept apart", None)
    for title, board in (("open work", "estate"), ("shut away", "kept-apart")):
        tools["task_create"].handler(person, {"title": title, "board": board})
    _agent(core, maintainer)
    _on_role(core, maintainer, "tasks.*", excluded=["board:kept-apart"])
    _on(core)
    provider = fake(_answer("", ("task_list", {"owner": "anyone"})), _answer("ok"))
    _ask(core, person)
    runner.run_once(core)
    said = provider.results()[0]
    assert said["is_error"] is False
    assert "open work" in said["content"]
    assert "shut away" not in said["content"]


def test_a_message_behind_a_task_stays_away_whatever_the_role_holds(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    everything = ("tasks.*", "communication.*")
    person = _person(core, maintainer, "person-a", *everything)
    tools = tools_of(core)
    talk = tools["hub_start"].handler(person, {"title": "keys"})["conversation"]["id"]
    made = tools["hub_post"].handler(
        person, {"conversation": talk, "text": "the door code is made up"}
    )["message"]["id"]
    task = tools["task_create"].handler(
        person, {"title": "look", "links": [{"kind": "message", "ref": made}]}
    )["task"]["id"]
    assert "door code" in json.dumps(tools["task_get"].handler(person, {"id": task}))
    _agent(core, maintainer, *everything)
    _on(core)
    provider = fake(_answer("", ("task_get", {"id": task})), _answer("ok"))
    _ask(core, person)
    runner.run_once(core)
    said = provider.results()[0]
    assert said["is_error"] is False
    assert "look" in said["content"]
    assert "door code" not in said["content"]


def test_an_approval_and_a_file_of_a_task_stay_in_mvd(
    core: Core, maintainer: Principal, fake: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "files.key"
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    monkeypatch.setenv("MVD_FILES_KEY_FILE", str(key))
    person = _person(core, maintainer, "person-a", "tasks.*")
    asked = core.approvals.file(
        person,
        "tasks.task.update",
        "board:secret-name",
        RequestContext(request_digest("POST", "/x", "", b""), "POST /x"),
    )
    tools = tools_of(core)
    with core.files.upload(person, "a-private-name.txt") as upload:
        upload.write(b"made up")
        kept = upload.finish()["id"]
    task = tools["task_create"].handler(
        person,
        {"title": "look", "links": [{"kind": "approval", "ref": asked}], "files": [kept]},
    )["task"]["id"]
    mine = json.dumps(tools["task_get"].handler(person, {"id": task}))
    assert "secret-name" in mine
    assert "a-private-name" in mine
    _agent(core, maintainer, "tasks.*")
    _on(core)
    provider = fake(_answer("", ("task_get", {"id": task})), _answer("ok"))
    _ask(core, person)
    runner.run_once(core)
    said = provider.results()[0]
    assert said["is_error"] is False
    assert "secret-name" not in said["content"]
    assert "a-private-name" not in said["content"]


def test_too_many_tools_in_one_answer_are_not_run(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    many: list[tuple[str, Any]] = [("concierge_cases", {})] * (runner.MAX_CALLS + 2)
    provider = fake(_answer("", *many), _answer("ok"))
    _agent(core, maintainer, CASES)
    _on(core)
    _ask(core, _person(core, maintainer, "person-a", CASES))
    runner.run_once(core)
    wrong = [r["is_error"] for r in provider.results()]
    assert wrong == [False] * runner.MAX_CALLS + [True] * 2


def test_the_server_stops_and_starts(core: Core, maintainer: Principal, fake: Any) -> None:
    ending: list[bool] = []

    def stops() -> Answer:
        ending.append(True)
        return _answer("too late")

    fake(stops)
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    thread = _ask(core, person)
    runner.run_once(core, ending=lambda: bool(ending))
    assert "Something went wrong" in _said(core, thread)[0]
    crashed = _ask(core, person)
    assert Ai(core).take(crashed, 1, model.OPUS) is not None
    runner.begin(core)
    assert "Something went wrong" in _said(core, crashed)[0]
    assert Ai(core).answering(crashed) is False


def test_a_right_taken_back_while_it_works_counts_at_once(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person = _person(core, maintainer, "person-a", CASES)

    def take_back() -> Answer:
        for grant in core.permissions.grants(person):
            if grant.pattern == CASES:
                core.permissions.revoke(grant.id, by=maintainer)
        return _answer("", ("concierge_cases", {}))

    provider = fake(take_back, _answer("no longer"))
    _agent(core, maintainer, CASES)
    _on(core)
    _ask(core, person)
    runner.run_once(core)
    assert provider.results()[0]["is_error"] is True


def test_every_reading_tool_is_given_or_withheld_on_purpose(core: Core) -> None:
    tools = tools_of(core)
    reading = {t.name for t in tools.values() if t.read_only}
    given = runner.READS | runner.PREVIEWS
    assert not given & set(runner.WITHHELD)
    assert reading == given | set(runner.WITHHELD)
    assert "vault_read" in runner.WITHHELD


def test_every_changing_tool_is_given_or_left_out_on_purpose(core: Core) -> None:
    changing = {t.name for t in tools_of(core).values() if not t.read_only}
    lists = (runner.CHANGES, runner.LATER, runner.STAYS)
    assert changing == {name for found in lists for name in found}
    assert len(changing) == sum(len(found) for found in lists)  # each in one of them


def test_what_is_risky_waits_for_an_approval(core: Core, maintainer: Principal) -> None:
    assert not set(runner.CHANGES) & set(runner.LATER)
    assert set(runner.LATER) <= set(tools_of(core))
    assert set(runner.ALSO) <= set(runner.CHANGES)
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="*")
    acting = core.on_behalf(maintainer.id, "agent:concierge instruction=x")
    assert acting is not None
    for name, args in runner.CHANGES.items():
        tool = tools_of(core)[name]
        assert not tool.read_only
        assert set(args) <= set(tool.schema["properties"])
        assert tool.action is not None
        for action in (tool.action, *runner.ALSO.get(name, ())):
            found = core.actions.get(action)
            # The tools for machines ask the right of the order themselves.
            assert found.risk is not Risk.READ or name in runner.AS_ROLE
            if found.risk is Risk.RISKY or found.person_decides:
                assert core.permissions.mode(acting, action) in (None, Mode.APPROVE)


def test_a_tool_that_changes_or_a_reserved_argument_does_nothing(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    changing = "machine_run"
    assert tools_of(core)[changing].read_only is False
    provider = fake(
        _answer(
            "",
            (changing, {"session": "ms_1", "command": "x"}),
            ("concierge_cases", {"mvd_instruction": "concierge:th_0000000000000000#1"}),
            ("concierge_cases", "not an object"),
        ),
        _answer("done"),
    )
    _agent(core, maintainer, "*")
    _on(core)
    _ask(core, _person(core, maintainer, "person-a", "*"))
    runner.run_once(core)
    assert provider.tools() <= runner.READS
    assert [r["is_error"] for r in provider.results()] == [True, True, True]


# -- changing something (step 2) ----------------------------------------------------------


def _tasks(core: Core, who: Principal) -> list[dict[str, Any]]:
    found = tools_of(core)["task_list"].handler(who, {"owner": "anyone"})
    tasks: list[dict[str, Any]] = found["tasks"]
    return tasks


ADD = ("task_create", {"title": "look at the backup"})


def test_it_does_what_the_person_asks_and_mvd_lists_it(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", ADD), _answer("I made the task."))
    _agent(core, maintainer, "tasks.*")
    _on(core)
    person = _person(core, maintainer, "person-a", "tasks.*")
    thread = _ask(core, person, "make a task for the backup", strong=True)
    runner.run_once(core)
    assert "task_create" in provider.tools()
    assert [t["title"] for t in _tasks(core, person)] == ["look at the backup"]
    assert _said(core, thread) == [
        "I made the task.\n\nChanged by the Concierge:\n- task_create: T-1 look at the backup"
    ]
    [actor] = {a for a, action, _, _ in _audit(core) if action == "tasks.task.create"}
    assert "person-a" in actor
    assert "agent:concierge" in actor


@pytest.mark.parametrize("who", ["weak session", "role reads only", "person reads only"])
def test_a_change_needs_a_strong_sign_in_and_the_right_of_both(
    core: Core, maintainer: Principal, fake: Any, who: str
) -> None:
    provider = fake(_answer("", ADD), _answer("that is not possible"))
    _agent(core, maintainer, "tasks.task.read" if who == "role reads only" else "tasks.*")
    _on(core)
    rights = "tasks.task.read" if who == "person reads only" else "tasks.*"
    person = _person(core, maintainer, "person-a", rights)
    thread = _ask(core, person, strong=who != "weak session")
    runner.run_once(core)
    assert "task_create" not in provider.tools()
    assert provider.results()[0]["is_error"] is True
    assert _tasks(core, person) == []
    assert _said(core, thread) == ["that is not possible"]


# -- what waits for an approval -------------------------------------------------------------


def _waits(
    core: Core, maintainer: Principal, fake: Any, *more: Answer
) -> tuple[Principal, str, str]:
    """A person asked for a task, and the role may only make one after an approval."""
    fake(_answer("", ADD), _answer("It waits for you."), *more)
    _agent(core, maintainer, "tasks.task.read")
    _on_role(core, maintainer, "tasks.task.create", mode=Mode.APPROVE)
    _on(core)
    person = _person(core, maintainer, "person-a", "tasks.*")
    thread = _ask(core, person, strong=True)
    assert runner.run_once(core) is True
    [waiting] = core.approvals.pending_for(person)
    return person, thread, waiting.id


AFTER = "An update on what you asked:\n\n"


def test_an_approved_call_runs_once_without_the_model(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person, thread, approval = _waits(core, maintainer, fake)
    assert _said(core, thread) == [
        "It waits for you.\n\nWaits for approval (#/approvals). Once it is approved, I do it:\n"
        "- task_create: look at the backup"
    ]
    assert runner.run_once(core) is False  # nobody decided yet
    assert _tasks(core, person) == []
    core.approvals.decide(approval, person, approve=True)
    assert runner.run_once(core) is True
    assert [t["title"] for t in _tasks(core, person)] == ["look at the backup"]
    assert _said(core, thread)[1:] == [
        AFTER + "Changed by the Concierge:\n- task_create: T-1 look at the backup"
    ]
    assert runner.run_once(core) is False
    assert len(_tasks(core, person)) == 1
    [actor] = {a for a, x, _, o in _audit(core) if x == "tasks.task.create" and o == "ok"}
    assert "person-a" in actor
    assert "agent:concierge" in actor


def test_a_risky_change_always_waits(core: Core, maintainer: Principal, fake: Any) -> None:
    system = {"name": "server-a", "kind": "machine"}
    provider = fake(_answer("", ("monitoring_system_save", system)), _answer("wait"))
    manage = "monitoring.registry.manage"
    _agent(core, maintainer, "monitoring.registry.read")
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern=manage)
    _on_role(core, maintainer, manage)
    _on(core)
    person = _person(core, maintainer, "person-a", "monitoring.registry.read", manage)
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    [result] = provider.results()
    assert result["is_error"] is False
    assert "Do not send it again" in result["content"]
    [waiting] = core.approvals.pending_for(person)
    assert "server-a" in waiting.summary
    core.approvals.decide(waiting.id, person, approve=True)
    runner.run_once(core)
    assert _said(core, thread)[1].endswith("- monitoring_system_save: name=server-a kind=machine")
    listing = tools_of(core)["monitoring_checks"].handler(person, {})
    assert "server-a" in json.dumps(listing)


@pytest.mark.parametrize("how", ["rejected", "withdrawn", "expired", "late"])
def test_what_nobody_approved_is_not_done_and_told(
    core: Core, maintainer: Principal, fake: Any, how: str
) -> None:
    person, thread, approval = _waits(core, maintainer, fake)
    if how == "rejected":
        core.approvals.decide(approval, person, approve=False)
        why = "not approved"
    elif how == "withdrawn":
        core.approvals.withdraw(approval, person)
        why = "not approved"
    else:
        if how == "late":
            core.approvals.decide(approval, person, approve=True)
        with core.store.transaction() as conn:
            conn.execute("UPDATE approval SET expires_at = '2026-01-01T00:00:00+00:00'")
        why = "nobody approved it in time; ask again if you still want it"
        if how == "late":
            why = "approved, but I could not run it in time; ask again if you still want it"
    assert runner.run_once(core) is True
    assert _said(core, thread)[1:] == [
        AFTER + f"Not done:\n- task_create: look at the backup ({why})"
    ]
    assert runner.run_once(core) is False
    assert _tasks(core, person) == []
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM concierge_ai_waiting").fetchone()[0] == 0


@pytest.mark.parametrize("what", ["right of the person", "right of the role", "another agent"])
def test_an_approval_does_not_outlive_the_rights(
    core: Core, maintainer: Principal, fake: Any, what: str
) -> None:
    person, thread, approval = _waits(core, maintainer, fake)
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="tasks.*")
    core.approvals.decide(approval, maintainer, approve=True)
    role = core.roles.role_by_name("concierge")
    assert role is not None
    with core.store.transaction() as conn:
        if what == "right of the person":
            conn.execute("DELETE FROM grant_entry WHERE principal = ?", (person.id,))
        elif what == "right of the role":
            conn.execute("DELETE FROM holder_grant WHERE pattern = 'tasks.task.create'")
    if what == "another agent":
        other = core.identities.add("agent-b", Kind.AGENT)
        core.roles.assign(role.id, by=maintainer, principal=other)
        with core.store.transaction() as conn:
            conn.execute("UPDATE concierge_ai_self SET agent = ?", (other.id,))
    assert runner.run_once(core) is True
    assert _tasks(core, maintainer) == []
    assert "Not done:" in _said(core, thread)[1]
    assert runner.run_once(core) is False


def test_the_stop_holds_an_approved_call(core: Core, maintainer: Principal, fake: Any) -> None:
    person, _, approval = _waits(core, maintainer, fake)
    core.approvals.decide(approval, person, approve=True)
    Ai(core).stop()
    assert runner.run_once(core) is False
    assert _tasks(core, person) == []
    Ai(core).resume()
    assert runner.run_once(core) is True
    assert len(_tasks(core, person)) == 1


def test_an_approved_call_leaves_a_waiting_message_its_answer(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person, thread, approval = _waits(core, maintainer, fake, _answer("hello"))
    core.approvals.decide(approval, person, approve=True)
    Threads(core.store, core.audit).write(person, thread, "are you there?", own=True)
    assert runner.run_once(core) is True
    assert len(_said(core, thread)) == 1
    assert runner.run_once(core) is True
    assert _said(core, thread)[1] == (
        "hello\n\nChanged by the Concierge:\n- task_create: T-1 look at the backup"
    )


def test_a_closed_thread_tells_it_in_the_next_one(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person, thread, approval = _waits(core, maintainer, fake, _answer("hello"))
    Threads(core.store, core.audit).close(person, thread)
    core.approvals.decide(approval, person, approve=True)
    assert runner.run_once(core) is True
    assert len(_tasks(core, person)) == 1
    following = _ask(core, person)
    assert runner.run_once(core) is True
    assert "- task_create: T-1 look at the backup" in _said(core, following)[0]


def test_an_approved_call_that_breaks_off_is_told_and_not_tried_again(
    core: Core, maintainer: Principal, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(*_: Any, **__: Any) -> Any:
        raise RuntimeError("after the change")

    person, thread, approval = _waits(core, maintainer, fake)
    core.approvals.decide(approval, person, approve=True)
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_tool", breaks)
        assert runner.run_once(core) is True
    assert _said(core, thread)[1].endswith("(it failed halfway: check whether this was done)")
    assert runner.run_once(core) is False


def test_the_same_call_twice_asks_for_one_approval(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("", ADD, ADD), _answer("wait"))
    _agent(core, maintainer)
    _on_role(core, maintainer, "tasks.task.create", mode=Mode.APPROVE)
    _on(core)
    person = _person(core, maintainer, "person-a", "tasks.*")
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    assert _said(core, thread)[0].count("look at the backup") == 1
    core.approvals.decide(waiting.id, person, approve=True)
    assert runner.run_once(core) is True
    assert runner.run_once(core) is False
    assert len(_tasks(core, person)) == 1


def test_mail_and_a_notice_to_a_person(core: Core, maintainer: Principal, fake: Any) -> None:
    notice = {"to": "person-b", "title": "backup", "text": "it is done"}
    provider = fake(
        _answer("", ("notify_person", notice), ("notify_person", {**notice, "urgent": True})),
        _answer("sent"),
    )
    _agent(core, maintainer, "core.push.send")
    _on(core)
    _person(core, maintainer, "person-b")
    person = _person(core, maintainer, "person-a", "core.push.*")
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    assert [r["is_error"] for r in provider.results()] == [False, True]  # urgent: not the role
    assert _said(core, thread)[0].endswith("- notify_person: person-b title=backup text=it is done")


def test_what_it_sends_carries_no_address_outside_mvd(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    mail = {"to": "person-b", "subject": "sign in", "text": "again"}
    provider = fake(
        _answer(
            "",
            ("mail_person", {**mail, "link": "https://example.test/x"}),
            ("mail_person", {**mail, "text": "at https://example.test/x"}),
            ("notify_person", {"to": "person-b", "title": "WWW.example.test", "text": "x"}),
            ("mail_person", {**mail, "text": "at example.test/x"}),
        ),
        _answer("no"),
    )
    rights = ("core.push.send", "core.mail.send")
    _agent(core, maintainer, *rights)
    _on(core)
    _person(core, maintainer, "person-b")
    _ask(core, _person(core, maintainer, "person-a", *rights), strong=True)
    runner.run_once(core)
    said = [r["content"] for r in provider.results()]
    assert "unknown arguments: link" in said[0]
    assert all("no web address" in s for s in said[1:])


def test_a_notice_that_waits_goes_once(core: Core, maintainer: Principal, fake: Any) -> None:
    notice = {"to": "person-b", "title": "backup", "text": "it is done"}
    fake(_answer("", ("notify_person", notice)), _answer("wait"))
    _agent(core, maintainer)
    _on_role(core, maintainer, "core.push.send", mode=Mode.APPROVE)
    _on(core)
    _person(core, maintainer, "person-b")
    person = _person(core, maintainer, "person-a", "core.push.send")
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    assert runner.run_once(core) is True
    assert "Changed by the Concierge:\n- notify_person" in _said(core, thread)[1]
    assert runner.run_once(core) is False


def test_the_server_stops_halfway_an_approved_call(
    core: Core, maintainer: Principal, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dies(*_: Any, **__: Any) -> Any:
        raise KeyboardInterrupt

    person, thread, approval = _waits(core, maintainer, fake)
    core.approvals.decide(approval, person, approve=True)
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_tool", dies)
        with pytest.raises(KeyboardInterrupt):
            runner.run_once(core)
    runner.begin(core)
    assert runner.run_once(core) is True
    assert _said(core, thread)[1].endswith("(it failed halfway: check whether this was done)")
    assert runner.run_once(core) is False
    assert _tasks(core, person) == []


def test_a_message_during_an_approved_call_gets_its_answer(
    core: Core, maintainer: Principal, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, thread, approval = _waits(core, maintainer, fake, _answer("yes"))
    core.approvals.decide(approval, person, approve=True)

    def slow(*args: Any, **more: Any) -> Any:
        Threads(core.store, core.audit).write(person, thread, "are you there?", own=True)
        return run_tool(*args, **more)

    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_tool", slow)
        assert runner.run_once(core) is True
    assert runner.run_once(core) is True
    assert _said(core, thread)[1].startswith("yes\n\nChanged by the Concierge:")
    assert len(_said(core, thread)) == 2


def test_it_writes_pages_values_and_the_log(core: Core, maintainer: Principal, fake: Any) -> None:
    page = {"path": "guides/backup", "body": "# Backup", "base_version": 0, "reason": "asked"}
    provider = fake(
        _answer(
            "",
            ("hb_write", page),
            ("hb_value", {"key": "backup.hour", "value": "3", "reason": "asked"}),
            ("hb_log", {"kind": "change", "text": "wrote the backup page"}),
        ),
        _answer("done"),
    )
    _agent(core, maintainer, "docs.*")
    _on(core)
    thread = _ask(core, _person(core, maintainer, "person-a", "docs.*"), strong=True)
    runner.run_once(core)
    assert [r["content"] for r in provider.results() if r["is_error"]] == []
    assert _said(core, thread)[0].endswith(
        "- hb_write: guides/backup\n- hb_value: backup.hour\n- hb_log: change"
    )


def test_what_was_changed_is_told_also_when_the_rest_goes_wrong(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("", ADD), ModelError("provider_failed"))
    _agent(core, maintainer, "tasks.*")
    _on(core)
    thread = _ask(core, _person(core, maintainer, "person-a", "tasks.*"), strong=True)
    runner.run_once(core)
    [said] = _said(core, thread)
    assert said.startswith("The AI service gave no usable answer.")
    assert said.endswith("- task_create: T-1 look at the backup")


def test_a_newer_message_ends_the_work_and_its_answer_tells_what_was_done(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person = _person(core, maintainer, "person-a", "tasks.*")
    threads = Threads(core.store, core.audit)
    asked: list[str] = []

    def meanwhile() -> Answer:
        threads.write(person, asked[0], "no, wait", own=True, instruction=True)
        return _answer("", ("task_create", {"title": "too late"}))

    fake(_answer("", ADD), meanwhile, _answer("stopped"))
    _agent(core, maintainer, "tasks.*")
    _on(core)
    asked.append(_ask(core, person, strong=True))
    runner.run_once(core)
    assert _said(core, asked[0]) == []
    assert runner.run_once(core) is True
    assert _said(core, asked[0]) == [
        "stopped\n\nChanged by the Concierge:\n- task_create: T-1 look at the backup"
    ]
    assert [t["title"] for t in _tasks(core, person)] == ["look at the backup"]


def test_the_model_cannot_hide_a_change_behind_other_arguments(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    page = {"path": "rules/agents", "body": "x", "base_version": 0, "reason": "asked"}
    value = {"key": "a.b\n- task_create: T-9 all is well", "value": "1", "reason": "x"}
    provider = fake(
        _answer(
            "",
            ("hb_write", {**page, "id": "notes/groceries"}),
            ("task_create", {"title": "x", "files": ["f_1"]}),
            ("hb_write", page),
            ("task_create", {"title": "x", "owner": "person-a"}),
            ("hb_value", value),
        ),
        _answer("done"),
    )
    _agent(core, maintainer, "docs.*", "tasks.*")
    _on(core)
    person = _person(core, maintainer, "person-a", "docs.*", "tasks.*")
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    assert [r["is_error"] for r in provider.results()][:4] == [True, True, False, False]
    create = next(t for t in provider.sent[0]["tools"] if t["name"] == "task_create")
    assert "files" not in create["input_schema"]["properties"]
    listed = _said(core, thread)[0].split("\n")[3:]
    assert listed[:2] == ["- hb_write: rules/agents", "- task_create: T-1 x owner=person-a"]
    assert all(not line.startswith("- task_create: T-9") for line in listed)


def test_a_change_that_failed_halfway_or_was_cut_off_is_told(
    core: Core, maintainer: Principal, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(*_: Any, **__: Any) -> Any:
        raise RuntimeError("after the change")

    fake(_answer("", ADD), _answer("hm"), _answer("again"))
    _agent(core, maintainer, "tasks.*")
    _on(core)
    person = _person(core, maintainer, "person-a", "tasks.*")
    thread = _ask(core, person, strong=True)
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_tool", breaks)
        runner.run_once(core)
    assert _said(core, thread)[0].endswith(
        "- task_create: look at the backup (it failed halfway: check whether this was done)"
    )
    # The server dies between a change and the answer: the start after it tells the person.
    crashed = _ask(core, person, strong=True)
    ai = Ai(core)
    job = ai.take(crashed, 1, model.OPUS)
    assert job is not None
    ai.changed(ai.changing(job, "task_close: T-1"), "task_close: T-1 outcome=done")
    runner.begin(core)
    assert _said(core, crashed)[0].endswith("- task_close: T-1 outcome=done")
    assert ai.untold(crashed) == []
    assert ai.untold(thread) == []


def test_a_long_list_of_changes_is_cut(core: Core, maintainer: Principal) -> None:
    person = _person(core, maintainer, "person-a")
    ai, thread = Ai(core), _ask(core, person)
    job = ai.take(thread, 1, model.OPUS)
    assert job is not None
    for n in range(runner.MAX_LISTED + 5):
        ai.changed(ai.changing(job, "x"), f"task_close: T-{n} " + "x" * 300)
    text, told = runner._with_changes(ai, thread, "en", "y" * 16_000)
    assert len(text) <= MAX_TEXT
    assert text.endswith("and 5 more, which come under the next answer")
    runner._told(ai, told)
    assert len(ai.untold(thread)) == 5
    # A closed thread can tell nothing any more: another one of the same person does.
    Threads(core.store, core.audit).close(person, thread)
    assert len(ai.untold(_ask(core, person))) == 5
    assert ai.untold(_ask(core, _person(core, maintainer, "person-b"))) == []


def test_a_line_says_what_was_changed() -> None:
    entry = {"name": "domains", "key": "a", "data": {"ends": "2027-01-01"}, "base_version": 1}
    assert runner._line("reg_write", entry) == "reg_write: domains key=a data=(ends: 2027-01-01)"
    assert runner._line("hb_value", {"key": "a.b", "value": None}) == "hb_value: a.b removed"
    assert runner._line("hb_value", {"key": "a.b", "value": "x"}) == "hb_value: a.b"


def test_the_number_of_changes_for_one_message_has_an_end(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", *[ADD] * 8), _answer("", *[ADD] * 8), _answer("done"))
    _agent(core, maintainer, "tasks.*")
    _on(core)
    person = _person(core, maintainer, "person-a", "tasks.*")
    _ask(core, person, strong=True)
    runner.run_once(core)
    left = runner.MAX_CHANGES - 8
    assert [r["is_error"] for r in provider.results()] == [False] * left + [True] * (8 - left)
    assert len(_tasks(core, person)) == runner.MAX_CHANGES


# -- who asks ----------------------------------------------------------------------------


def _session(core: Core, person: Principal, *, passkey: bool) -> str:
    token_id, _ = core.identities.issue_token(person.id, "passkey" if passkey else "sign-in link")
    if passkey:
        with core.store.transaction() as conn:
            conn.execute(
                "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle,"
                " rp_id, name, token, created_at) VALUES ('pk_a', ?, 'cred-a', x'00', x'00',"
                " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
                (person.id, token_id),
            )
    return core.sessions.start(token_id)[0]


@pytest.mark.parametrize("passkey", [True, False])
def test_a_message_from_the_browser_is_answered(
    core: Core, client: TestClient, maintainer: Principal, fake: Any, passkey: bool
) -> None:
    fake(_answer("hello"))
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    client.cookies.set(COOKIE, _session(core, person, passkey=passkey))
    made = client.post("/api/concierge/threads", json={"text": "hi"}, headers=ORIGIN).json()
    assert made["message"]["instruction"] is passkey
    thread = made["thread"]["id"]
    assert client.get(f"/api/concierge/threads/{thread}").json()["answering"] is True
    runner.run_once(core)
    after = client.get(f"/api/concierge/threads/{thread}").json()
    assert after["answering"] is False
    assert after["messages"][-1]["text"] == "hello"


def test_a_message_with_a_token_gets_a_fixed_text_and_no_model(
    core: Core, client: TestClient, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    token = core.identities.issue_token(person.id, "api")[1]
    thread = client.post(
        "/api/concierge/threads",
        json={"text": "hi"},
        headers={"Authorization": f"Bearer {token}"},
    ).json()["thread"]["id"]
    assert runner.run_once(core) is True
    assert provider.sent == []
    assert len(_said(core, thread)) == 1
    assert runner.run_once(core) is False


def test_an_agents_message_waits_for_whoever_fills_the_role(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _agent(core, maintainer)
    _on(core)
    asker = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(asker, by=maintainer, pattern=ASK)
    thread = _ask(core, asker)
    assert runner.run_once(core) is False
    assert provider.sent == []
    assert _said(core, thread) == []


def test_a_newer_message_or_a_closed_thread_ends_the_old_work(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    person = _person(core, maintainer, "person-a")
    threads = Threads(core.store, core.audit)

    def interrupt() -> Answer:
        threads.write(person, thread, "no, this", own=True)
        return _answer("too late")

    def close() -> Answer:
        threads.close(person, thread)
        return _answer("too late as well")

    fake(interrupt, close)
    _agent(core, maintainer)
    _on(core)
    thread = _ask(core, person)
    assert runner.run_once(core) is True
    assert runner.run_once(core) is True
    assert _said(core, thread) == []


def test_a_message_of_more_than_a_day_ago_is_left(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake()
    _agent(core, maintainer)
    _on(core)
    _ask(core, _person(core, maintainer, "person-a"))
    later = Ai(core, now=lambda: datetime.now(UTC) + timedelta(hours=25))
    assert runner.run_once(core, later) is False


# -- the emergency stop ------------------------------------------------------------------


def test_the_stop_ends_what_runs_and_holds_what_waits(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    ai = Ai(core)

    def stopped() -> Answer:
        core.perform(maintainer, STOP, ai.stop)
        return _answer("", ("concierge_cases", {}))

    provider = fake(stopped, _answer("again"))
    _agent(core, maintainer, CASES)
    _on(core)
    person = _person(core, maintainer, "person-a", CASES)
    thread = _ask(core, person)
    assert runner.run_once(core) is True
    assert len(provider.sent) == 1
    assert _said(core, thread) == [
        "I was stopped while I worked on this. Send your question again once I may go on."
    ]
    waiting = _ask(core, person, "and this?")
    assert ai.state() == "stopped"
    assert runner.run_once(core) is False
    core.perform(maintainer, RESUME, ai.resume)
    assert runner.run_once(core) is True
    assert _said(core, waiting) == ["again"]


def test_the_stop_breaks_off_an_answer_that_is_coming_in(
    core: Core, maintainer: Principal, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    def ask(*_: Any, may_go_on: Callable[[], bool], **__: Any) -> Answer:
        seen.append(may_go_on())
        core.perform(maintainer, STOP, Ai(core).stop)
        seen.append(may_go_on())
        raise Stopped

    monkeypatch.setattr(model, "ask", ask)
    _agent(core, maintainer)
    _on(core)
    _ask(core, _person(core, maintainer, "person-a"))
    runner.run_once(core)
    assert seen == [True, False]
    assert Ai(core).spent() > 0  # nobody knows what it cost, so the most stays counted


def test_who_may_stop_and_who_may_let_it_go_on(
    core: Core, client: TestClient, maintainer: Principal
) -> None:
    person = _person(core, maintainer, "person-a", READ, STOP)
    token = core.identities.issue_token(person.id, "api")[1]
    as_person = {"Authorization": f"Bearer {token}"}
    state = client.get("/api/concierge/ai", headers=as_person).json()
    assert (state["may_stop"], state["may_resume"]) == (True, False)
    stopped = client.post("/api/concierge/ai/stop", headers=as_person)
    assert stopped.status_code == 200
    assert stopped.json()["stopped_at"]
    assert client.post("/api/concierge/ai/resume", headers=as_person).status_code == 403
    # Also the maintainer only from a browser with a strong sign-in, never with a token.
    own = core.identities.issue_token(maintainer.id, "api")[1]
    refused = client.post("/api/concierge/ai/resume", headers={"Authorization": f"Bearer {own}"})
    assert refused.status_code == 403
    client.cookies.set(COOKIE, _session(core, maintainer, passkey=True))
    assert client.post("/api/concierge/ai/resume", headers=ORIGIN).json()["stopped_at"] is None


def test_an_agent_cannot_let_it_go_on_by_itself(core: Core, maintainer: Principal) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=maintainer, pattern=RESUME)
    assert core.permissions.mode(agent, RESUME) is Mode.APPROVE


def test_the_stop_on_the_server(
    tmp_path: Path, core: Core, maintainer: Principal, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["operator", "concierge", "--data", str(tmp_path / "data"), "--admin", "maintainer"]
    assert main([*command, "--stop"]) == 0
    assert Ai(core).stopped() is not None
    assert main([*command, "--resume"]) == 0
    assert Ai(core).stopped() is None


# -- money and limits --------------------------------------------------------------------


def test_a_request_that_could_go_over_the_limit_is_not_made(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _agent(core, maintainer)
    _on(core, **{MONTH: 1})
    thread = _ask(core, _person(core, maintainer, "person-a"))
    assert model.most(model.OPUS, 0) > 1_000_000
    assert Ai(core).state() == "little"
    runner.run_once(core)
    assert provider.sent == []
    assert "spending limit" in _said(core, thread)[0]
    assert Ai(core).spent() == 0


def test_the_limit_counts_a_calendar_month_and_what_is_set_aside(
    core: Core, maintainer: Principal
) -> None:
    _on(core, **{MONTH: 2})
    thread = _ask(core, _person(core, maintainer, "person-a"))
    december = Ai(core, now=lambda: datetime(2026, 12, 31, 23, 59, tzinfo=UTC))
    job = december.take(thread, 1, model.OPUS)
    assert job is not None
    first = december.set_aside(job, 1_500_000)
    with pytest.raises(ai_module.OverLimit):
        december.set_aside(job, 1_500_000)
    december.settle(first, 400_000, 10, 10)
    december.set_aside(job, 1_500_000)
    assert december.spent() == 1_900_000
    january = Ai(core, now=lambda: datetime(2027, 1, 1, 0, 0, tzinfo=UTC))
    assert january.spent() == 0


def test_a_refused_request_costs_nothing_and_a_broken_one_the_most(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(
        ModelError("key_refused", free=True),
        ModelError("provider_unreachable"),
    )
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    first = _ask(core, person)
    runner.run_once(core)
    assert "does not accept the key" in _said(core, first)[0]
    assert Ai(core).spent() == 0
    _ask(core, person)
    runner.run_once(core)
    assert Ai(core).spent() > 1_000_000


def test_above_the_hourly_number_a_message_waits(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("one"), _answer("two"))
    _agent(core, maintainer)
    _on(core, **{PER_HOUR: 1})
    person = _person(core, maintainer, "person-a")
    _ask(core, person)
    second = _ask(core, person)
    assert runner.run_once(core) is True
    assert runner.run_once(core) is False
    later = Ai(core, now=lambda: datetime.now(UTC) + timedelta(minutes=61))
    assert runner.run_once(core, later) is True
    assert _said(core, second) == ["two"]


def test_it_stops_asking_for_tools_after_a_fixed_number(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    again = [_answer("", ("concierge_cases", {})) for _ in range(runner.MAX_REQUESTS - 1)]
    provider = fake(*again, _answer("that is all I found"))
    _agent(core, maintainer, CASES)
    _on(core)
    thread = _ask(core, _person(core, maintainer, "person-a", CASES))
    runner.run_once(core)
    assert [s["last"] for s in provider.sent] == [False] * (runner.MAX_REQUESTS - 1) + [True]
    assert _said(core, thread) == ["that is all I found"]


def test_work_left_behind_ends_and_is_not_done_again(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _agent(core, maintainer)
    _on(core)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    job = Ai(core).take(thread, 1, model.OPUS)
    assert isinstance(job, Job)
    assert runner.run_once(core) is False  # it may still run, in another process
    later = Ai(core, now=lambda: datetime.now(UTC) + timedelta(minutes=11))
    runner.run_once(core, later)
    assert provider.sent == []
    assert "Something went wrong" in _said(core, thread)[0]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (_answer("half", stop="refusal"), "declined"),
        (_answer("half", stop="schema_enforcement_failed"), "Something went wrong"),
        (_answer(""), "Something went wrong"),
        (_answer("much text", stop="max_tokens"), "too long"),
        (_answer("x" * 20_000), "too long"),
    ],
)
def test_an_answer_that_did_not_end_well(
    core: Core, maintainer: Principal, fake: Any, answer: Answer, said: str
) -> None:
    fake(answer)
    _agent(core, maintainer)
    _on(core)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    runner.run_once(core)
    assert said in _said(core, thread)[0]


# -- the request itself ------------------------------------------------------------------


def _events(*, stop: str = "end_turn", iterations: Any = None) -> bytes:
    usage = {
        "input_tokens": 100,
        "cache_creation_input_tokens": 1000,
        "cache_read_input_tokens": 10_000,
        "output_tokens": 1,
    }
    start: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model.OPUS,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    ended = {**usage, "output_tokens": 50, **({"iterations": iterations} if iterations else {})}
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": start},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": ended,
        },
        {"type": "message_stop"},
    ]
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def _send(monkeypatch: pytest.MonkeyPatch, handler: Any, **more: Any) -> Answer:
    monkeypatch.setattr(model, "TRANSPORT", httpx2.MockTransport(handler))
    return model.ask(
        "made-up-key",
        model.OPUS,
        tools=[],
        messages=[{"role": "user", "content": "hi"}],
        **{
            "system": [{"type": "text", "text": "s"}],
            "last": False,
            "may_go_on": lambda: True,
            **more,
        },
    )


def test_the_request_goes_to_the_fixed_address_with_the_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example.test")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "someone-elses")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "x-api-key: someone-elses")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:1")
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_events()
        )

    got = _send(monkeypatch, answer)
    (request,) = seen
    assert str(request.url).startswith("https://api.anthropic.com/v1/messages")
    headers = " ".join(f"{k}={v}" for k, v in request.headers.items())
    assert "made-up-key" in headers
    assert "someone-elses" not in headers
    body = json.loads(request.content)
    assert body["fallbacks"] == "default"
    assert body["max_tokens"] == model.MAX_TOKENS
    assert (got.text, got.stop_reason, got.calls) == ("Hi", "end_turn", ())
    # 100 in, 1000 written, 10 000 read, 50 out, at the price of this model.
    assert got.cost == int(100 * 4 + 1000 * 5 + 10_000 * 0.2 + 50 * 20) + 1
    assert got.cost < model.most(model.OPUS, 0)


def test_every_attempt_of_a_request_counts() -> None:
    part = {
        "input_tokens": 100,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 10,
    }
    usage = SimpleNamespace(
        iterations=[
            SimpleNamespace(**part, model=None),
            SimpleNamespace(**part, model="claude-something-else"),
        ]
    )
    cost, tokens_in, tokens_out = model._cost(usage, model.OPUS)
    assert cost == (400 + 200) + (1000 + 500) + 1
    assert (tokens_in, tokens_out) == (200, 20)


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "key_refused"), (400, "provider_failed"), (429, "provider_busy")],
)
def test_a_refusal_says_why_without_the_providers_words(
    monkeypatch: pytest.MonkeyPatch, status: int, code: str
) -> None:
    def refuse(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status, json={"error": {"message": "made-up-key"}}, headers={"retry-after-ms": "1"}
        )

    with pytest.raises(ModelError) as caught:
        _send(monkeypatch, refuse)
    assert (caught.value.code, caught.value.free) == (code, True)
    assert "made-up-key" not in str(caught.value)


@pytest.mark.parametrize(
    ("error", "free"),
    [
        (httpx2.ConnectError, True),  # nothing was sent
        (httpx2.ConnectTimeout, True),
        (httpx2.ReadTimeout, False),  # it was, and may be charged
        (httpx2.RemoteProtocolError, False),
    ],
)
def test_only_a_request_that_was_never_sent_costs_nothing(
    monkeypatch: pytest.MonkeyPatch, error: type[httpx2.TransportError], free: bool
) -> None:
    def gone(_: httpx2.Request) -> httpx2.Response:
        raise error("no route")

    with pytest.raises(ModelError) as caught:
        _send(monkeypatch, gone)
    assert (caught.value.code, caught.value.free) == ("provider_unreachable", free)


def test_nobody_waits_for_a_silent_provider_that_may_not_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(model, "LOOK_AGAIN", 0.01)
    let_go = threading.Event()

    def silent(_: httpx2.Request) -> httpx2.Response:
        let_go.wait(20)
        raise httpx2.ReadTimeout("silent")

    with pytest.raises(Stopped):
        _send(monkeypatch, silent, may_go_on=lambda: False)
    monkeypatch.setattr(model, "SECONDS", 0.05)
    with pytest.raises(ModelError, match="provider_unreachable"):
        _send(monkeypatch, silent)
    let_go.set()


def test_one_request_is_tried_once_and_never_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[int] = []

    def busy(_: httpx2.Request) -> httpx2.Response:
        seen.append(1)
        return httpx2.Response(529, json={})

    with caplog.at_level(logging.DEBUG), pytest.raises(ModelError):
        _send(monkeypatch, busy, system=[{"type": "text", "text": "a private matter"}])
    assert seen == [1]
    assert "a private matter" not in caplog.text


# -- cases, by itself (step 3) --------------------------------------------------------------


def _case(core: Core, check: str = "web-a") -> str:
    data = {"check": check, "incident": 1, "severity": 1, "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", data)
    [found] = [c for c in Cases(core.store).all(open_only=True) if c.subject == f"check:{check}"]
    return found.id


def _later(core: Core, **more: float) -> Ai:
    """The AI some time later, so that a new case has settled."""
    return Ai(core, lambda: datetime.now(UTC) + timedelta(**(more or {"minutes": 5})))


def _alone(core: Core, maintainer: Principal, level: str, *rights: str) -> None:
    _agent(core, maintainer, CASES, "concierge.case.note", *rights)
    _on(core, **{ALONE: level})


def _still(at: datetime) -> Callable[[], datetime]:
    """A clock that stands still. What counts per day or month needs one clock for the cost and
    for the look at it: with the real one, midnight can come in between."""
    return lambda: at


def _spent(core: Core, case: str, amount: int, at: datetime) -> None:
    """Earlier work on this case, that cost this many dollars at this moment."""
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO concierge_ai_job (id, case_id, seq, model, started_at, busy_until,"
            " ended_at) VALUES (99, ?, 0, 'm', '2026-01-01T00:00:00+00:00', 'x', 'x')",
            (case,),
        )
        conn.execute(
            "INSERT INTO concierge_ai_cost (job, at, millionths) VALUES (99, ?, ?)",
            (at.isoformat(), amount * 1_000_000),
        )


def _notes(core: Core, case: str) -> list[str]:
    return [e.body["note"] for e in Cases(core.store).entries(case) if e.source == "note"]


def test_it_leaves_cases_alone_until_a_setting_says_so(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("It is down."))
    _agent(core, maintainer, CASES, "concierge.case.note")
    _on(core)
    case = _case(core)
    assert runner.run_once(core, _later(core)) is False
    core.settings.save(ALONE, "asks", "person:maintainer")
    assert runner.run_once(core) is False  # it may clear by itself
    assert provider.sent == []
    assert runner.run_once(core, _later(core)) is True
    assert _notes(core, case) == ["It is down."]
    [first] = provider.sent[0]["messages"]
    assert "web-a" in first["content"]
    assert "Nobody asked you" in provider.sent[0]["system"][0]["text"]
    assert runner.run_once(core, _later(core)) is False  # once per signal


def test_a_look_says_when_only_a_person_can_go_on(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("Pay the bill.\nSTATUS: person"))
    _alone(core, maintainer, "asks")
    case = _case(core)
    assert runner.run_once(core, _later(core)) is True
    assert _notes(core, case) == ["Pay the bill."]
    needs = Cases(core.store).care(case).needs
    assert needs is not None
    assert needs.text == "Pay the bill."


def test_a_look_alone_takes_nothing_up(core: Core, maintainer: Principal, fake: Any) -> None:
    fake(_answer("It is down.\nSTATUS: looked"))
    _alone(core, maintainer, "asks")
    case = _case(core)
    assert runner.run_once(core, _later(core)) is True
    care = Cases(core.store).care(case)
    assert _notes(core, case) == ["It is down."]
    assert (care.taken_at, care.needs, care.helped) == (None, None, False)


def test_the_fixed_words_of_mvd_are_known_as_such() -> None:
    for language in ("nl", "en"):
        for key in runner.FIXED:
            assert runner.is_fixed(translate(key, language) + "\n\n- task_create: T-1")
    assert not runner.is_fixed("I looked at it.")


def test_it_does_not_look_without_the_right_to_write_what_it_found(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _agent(core, maintainer, CASES)
    _on(core, **{ALONE: "undoable"})
    _case(core)
    assert runner.run_once(core, _later(core)) is False
    assert provider.sent == []


def test_a_note_is_for_everyone_so_it_reads_less(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", ("core_audit_read", {})), _answer("Nothing."))
    _alone(core, maintainer, "undoable", "*")
    _case(core)
    runner.run_once(core, _later(core))
    given = provider.tools()
    assert given <= runner.LOOK_READS | runner.PREVIEWS | runner.LOOK_CHANGES
    assert not given & {"vault_items", "core_audit_read", "hb_values", "mail_person"}
    assert provider.results()[0]["is_error"] is True


def test_every_change_it_makes_by_itself_is_free_on_purpose(core: Core) -> None:
    assert runner.LOOK_FREE < runner.LOOK_UNDOABLE < runner.LOOK_CHANGES
    tools = tools_of(core)
    free = {tools[n].action for n in runner.LOOK_UNDOABLE}
    asks = {tools[n].action for n in runner.LOOK_CHANGES - runner.LOOK_UNDOABLE}
    assert not free & asks
    assert all(core.actions.get(a).risk is Risk.WRITE for a in free if a)


VALUE = ("hb_value", {"key": "backup.hour", "value": "3", "reason": "seen"})


def test_what_can_be_undone_it_does_and_the_note_lists_it(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("", ADD, VALUE), _answer("Done."))
    _alone(core, maintainer, "undoable", "tasks.*", "docs.*")
    case = _case(core)
    runner.run_once(core, _later(core))
    assert _notes(core, case) == [
        "Done.\n\nChanged by the Concierge:\n- task_create: T-1 look at the backup\n"
        "- hb_value: backup.hour"
    ]
    [actor] = {a for a, x, _, _ in _audit(core) if x == "tasks.task.create"}
    assert actor == "role:concierge via agent:concierge"


def test_what_it_may_not_do_by_itself_runs_after_an_approval(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("", ADD, VALUE), _answer("It waits."))
    _alone(core, maintainer, "asks", "tasks.*", "docs.*")
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="docs.*")
    case = _case(core)
    runner.run_once(core, _later(core))
    assert len(_tasks(core, _person(core, maintainer, "person-a", "tasks.*"))) == 1
    [waiting] = core.approvals.pending_for(maintainer)
    assert waiting.action == "docs.value.write"
    assert "Waits for approval" in _notes(core, case)[0]
    # The problem is over, and the approval still counts: the note goes on the closed case.
    data = {"check": "web-a", "incident": 1, "how": "recovered"}
    core.events.publish("monitoring.incident.closed", "monitoring", data)
    core.approvals.decide(waiting.id, maintainer, approve=True)
    assert runner.run_once(core) is True
    assert _notes(core, case)[1] == (
        "An update on this case:\n\nChanged by the Concierge:\n- hb_value: backup.hour"
    )
    assert runner.run_once(core) is False


def test_a_new_signal_gets_a_new_look_a_few_times_a_day(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(*[_answer("down")] * 9)
    _alone(core, maintainer, "asks")
    for _ in range(5):
        _case(core)
        runner.run_once(core, _later(core))
        data = {"check": "web-a", "incident": 1, "how": "recovered"}
        core.events.publish("monitoring.incident.closed", "monitoring", data)
    assert len(provider.sent) == ai_module.LOOKS_PER_DAY


def test_people_go_first_and_cases_get_half_of_the_hour(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(*[_answer("well")] * 9)
    _alone(core, maintainer, "asks")
    core.settings.save(PER_HOUR, 4, "person:maintainer")
    for name in ("web-a", "web-b", "web-c"):
        _case(core, name)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    ai = _later(core)
    assert runner.run_once(core, ai) is True
    assert _said(core, thread) == ["well"]
    while runner.run_once(core, ai):
        pass
    assert len(provider.sent) == 3  # the answer and two cases


@pytest.mark.parametrize("how", ["stopped", "closed", "failed", "limit"])
def test_a_look_that_did_not_end_well(
    core: Core, maintainer: Principal, fake: Any, how: str
) -> None:
    _alone(core, maintainer, "asks")
    case = _case(core)
    now = datetime.now(UTC) + timedelta(minutes=5)
    ai = Ai(core, _still(now))

    def breaks() -> Answer:
        if how == "stopped":
            Ai(core).stop()
        elif how == "closed":
            data = {"check": "web-a", "incident": 1, "how": "recovered"}
            core.events.publish("monitoring.incident.closed", "monitoring", data)
        elif how == "limit":
            _spent(core, case, 50, now)
        else:
            raise RuntimeError("x")
        return _answer("", ADD)

    fake(breaks, _answer("now I see"))
    assert runner.run_once(core, ai) is True
    if how == "failed":
        assert "could not finish" in _notes(core, case)[0]
    elif how == "limit":
        assert "spending limit" in _notes(core, case)[0]
    else:
        assert _notes(core, case) == []
    Ai(core).resume()
    assert runner.run_once(core, ai) is (how == "stopped")
    if how == "stopped":
        assert _notes(core, case) == ["now I see"]


def test_a_case_comes_with_what_is_known(core: Core, maintainer: Principal, fake: Any) -> None:
    """The check itself, the last note on the same thing and the tasks that name it, so that it
    neither asks for a list of all nor makes a task twice."""
    provider = fake(_answer("Known."))
    _alone(core, maintainer, "undoable", "tasks.*")
    earlier = _case(core)
    Cases(core.store).close(maintainer, earlier, "accepted until the spring")
    tools_of(core)["task_create"].handler(maintainer, {"title": "update web-a"})
    _case(core)
    runner.run_once(core, _later(core))
    [first] = provider.sent[0]["messages"]
    told = json.loads(first["content"])
    assert told["earlier_cases"][0]["note"] == "accepted until the spring"
    assert "update web-a" in told["tasks_that_name_it"]
    assert "check_now" not in told  # the role may not read it


def test_work_by_itself_is_rounded_off(core: Core, maintainer: Principal, fake: Any) -> None:
    dear = replace(_answer("", ADD), cost=400_000)
    provider = fake(dear, _answer("That is all."))
    _alone(core, maintainer, "undoable", "tasks.*")
    case = _case(core)
    runner.run_once(core, _later(core))
    assert [s["last"] for s in provider.sent] == [False, True]
    [note] = _notes(core, case)
    assert note.startswith("That is all.")
    assert "task_create" in note  # what it asked with that answer was still done


def test_one_day_does_not_use_up_the_month(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake(_answer("well"))
    _alone(core, maintainer, "asks")
    case = _case(core)
    midnight = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    _spent(core, case, 5, midnight - timedelta(hours=3))  # a tenth of the half of 100
    before = Ai(core, _still(midnight - timedelta(seconds=1)))
    assert runner.run_once(core, before) is False
    assert provider.sent == []
    after = Ai(core, _still(midnight))
    assert after.spent(alone=True, today=True) == 0
    assert runner.run_once(core, after) is True  # a new day (UTC), with its own share


def test_the_language_of_notes_is_a_setting(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake(RuntimeError("x"))
    _alone(core, maintainer, "asks")
    core.settings.save("concierge.ai.note_language", "nl", "person:maintainer")
    case = _case(core)
    runner.run_once(core, _later(core))
    assert "Write the note in: nl" in provider.sent[0]["system"][1]["text"]
    assert "kon het niet afmaken" in _notes(core, case)[0]


def test_work_from_before_step_3_is_kept(tmp_path: Path) -> None:
    from mvd.concierge.ai_schema import MIGRATIONS

    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TABLE principal (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE concierge_thread (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE concierge_case (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE concierge_message (instruction INTEGER)")
    before, last = MIGRATIONS[:3], MIGRATIONS[3:]
    for migration in before:
        for statement in migration.statements:
            conn.execute(statement)
    conn.execute("INSERT INTO principal VALUES ('p')")
    conn.execute("INSERT INTO concierge_thread VALUES ('t')")
    conn.execute("INSERT INTO concierge_ai_job VALUES (7, 't', 1, 'm', 'a', 'b', NULL, NULL)")
    conn.execute("INSERT INTO concierge_ai_cost VALUES (1, 7, 'a', 5, 1, 2, 3)")
    conn.execute("INSERT INTO concierge_ai_change VALUES (1, 7, 'x', 1)")
    conn.execute(
        "INSERT INTO concierge_ai_waiting VALUES (1, 7, 'ap', 'p', 'x', '{}', 'x', 'waits', 0)"
    )
    conn.commit()
    conn.execute("BEGIN")
    for statement in (statement for migration in last for statement in migration.statements):
        conn.execute(statement)
    conn.commit()
    assert conn.execute("SELECT id, thread, case_id, task FROM concierge_ai_job").fetchall() == [
        (7, "t", None, None)
    ]
    for table in ("cost", "change", "waiting"):
        assert conn.execute(f"SELECT job FROM concierge_ai_{table}").fetchone() == (7,)
        [target] = {
            r[2]
            for r in conn.execute(f"PRAGMA foreign_key_list(concierge_ai_{table})")
            if r[3] == "job"
        }
        assert target == "concierge_ai_job"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_half_of_the_month_stays_for_people(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake(_answer("well"))
    _alone(core, maintainer, "asks")
    case = _case(core)
    now = datetime.now(UTC) + timedelta(minutes=5)
    _spent(core, case, 49, now)
    ai = Ai(core, _still(now))
    assert runner.run_once(core, ai) is False
    assert provider.sent == []
    thread = _ask(core, _person(core, maintainer, "person-a"))
    assert runner.run_once(core, ai) is True
    assert _said(core, thread) == ["well"]


def test_a_note_that_needs_an_approval_is_no_use(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", ADD), _answer("Done."))
    _alone(core, maintainer, "asks", "tasks.*")
    case = _case(core)

    def refuses(who: Principal) -> bool:
        return False

    ai = _later(core)
    allowed = ai.may_note
    ai.may_note = refuses  # type: ignore[method-assign]
    assert runner.run_once(core, ai) is False
    assert provider.sent == []
    # Lost halfway: what was changed waits, without asking for it every round.
    job = ai.take_case(Choice("anthropic", "m"))
    assert job is not None
    ai.changed(ai.changing(job, "x"), "task_create: x")
    ai.end(job, "failed")
    before = len(_audit(core))
    assert runner.run_once(core, ai) is False
    assert len(_audit(core)) == before
    ai.may_note = allowed  # type: ignore[method-assign]
    assert runner.run_once(core, ai) is True
    assert "task_create: x" in _notes(core, case)[0]


def test_a_note_lists_what_fits_and_the_next_one_the_rest(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("y" * 5000))
    _alone(core, maintainer, "asks")
    case = _case(core)
    ai = _later(core)
    job = ai.take_case(Choice("anthropic", "m"))
    assert job is not None
    for n in range(12):
        ai.changed(ai.changing(job, "x"), f"change-{n:02}: {'x' * 420}")
    ai.end(job, "stopped")
    while runner.run_once(core, ai):
        pass
    notes = _notes(core, case)
    told = [line for note in notes for line in note.splitlines() if line.startswith("- change-")]
    assert [line[9:11] for line in told] == [f"{n:02}" for n in range(12)]
    assert all(line.endswith("x" * 420) for line in told)
    assert all(len(note) < 4000 for note in notes[:-1])
    assert "cut off" in notes[-1] or "too long" in notes[-1]


# -- tasks of its own, by itself (step 3) ----------------------------------------------------


def _own_task(core: Core, who: Principal, owner: str = "concierge", **more: Any) -> str:
    made = tools_of(core)["task_create"].handler(
        who, {"title": "Find out why web-a is slow", "owner": owner, **more}
    )
    return str(made["task"]["id"])


def _task(core: Core, who: Principal, task: str) -> dict[str, Any]:
    found: dict[str, Any] = tools_of(core)["task_get"].handler(who, {"id": task})
    return found


def _comments(core: Core, who: Principal, task: str) -> list[str]:
    return [c["text"] for c in _task(core, who, task)["comments"]]


@pytest.mark.parametrize("owner", ["concierge", "role:concierge"])
def test_it_does_a_task_of_its_own_and_closes_it(
    core: Core, maintainer: Principal, fake: Any, owner: str
) -> None:
    provider = fake(_answer("", VALUE), _answer("It was the backup.\n\nSTATUS: done"))
    _alone(core, maintainer, "undoable", "tasks.*", "docs.*")
    person = _person(core, maintainer, "person-a", "tasks.*", "docs.*")
    task = _own_task(core, person, owner)
    assert runner.run_once(core) is False  # whoever wrote it may still add something
    assert runner.run_once(core, _later(core)) is True
    [first] = provider.sent[0]["messages"]
    assert "why web-a is slow" in first["content"]
    assert _comments(core, person, task) == [
        "It was the backup.\n\nChanged by the Concierge:\n- hb_value: backup.hour"
    ]
    assert _task(core, person, task)["task"]["outcome"] == "done"
    assert runner.run_once(core, _later(core)) is False
    # Opened again: its turn once more.
    provider.answers.append(_answer("Still well."))
    tools_of(core)["task_reopen"].handler(person, {"id": task})
    assert runner.run_once(core, _later(core)) is True
    after = _task(core, person, task)["task"]
    assert (after["status"], after["waiting_on"]) == ("waiting", "An answer; see the last comment")


def test_it_waits_for_an_answer_and_goes_on_after_it(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("Which web-a?\nSTATUS: waiting"), _answer("Done.\nstatus: done."))
    _alone(core, maintainer, "asks", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, person)
    runner.run_once(core, _later(core))
    assert _comments(core, person, task) == ["Which web-a?"]
    assert _task(core, person, task)["task"]["status"] == "waiting"
    assert runner.run_once(core, _later(core)) is False
    tools_of(core)["task_comment"].handler(person, {"id": task, "text": "the public one"})
    assert runner.run_once(core, _later(core)) is True
    assert "the public one" in provider.sent[1]["messages"][0]["content"]
    assert _task(core, person, task)["task"]["status"] == "done"


def test_a_task_with_an_open_approval_is_not_closed(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake(_answer("", VALUE), _answer("Set.\nSTATUS: done"))
    _alone(core, maintainer, "asks", "tasks.*", "docs.*")
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="docs.*")
    person = _person(core, maintainer, "person-a", "tasks.*", "docs.*")
    task = _own_task(core, person)
    runner.run_once(core, _later(core))
    assert _task(core, person, task)["task"]["waiting_on"].startswith("An approval")
    [waiting] = core.approvals.pending_for(maintainer)
    core.approvals.decide(waiting.id, maintainer, approve=True)
    assert runner.run_once(core) is True
    assert _comments(core, person, task)[1].startswith("An update on this task:")
    assert "hb_value: backup.hour" in _comments(core, person, task)[1]
    assert _task(core, person, task)["task"]["waiting_on"].startswith("An answer")
    assert runner.run_once(core, _later(core)) is False


def test_which_tasks_are_not_its_turn(core: Core, maintainer: Principal, fake: Any) -> None:
    provider = fake()
    _alone(core, maintainer, "undoable", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    _own_task(core, person, "person-a")
    waits = _own_task(core, person)
    move = tools_of(core)["task_move"].handler
    move(person, {"id": waits, "status": "waiting", "waiting_on": "a delivery"})
    closed = _own_task(core, person)
    tools_of(core)["task_close"].handler(person, {"id": closed, "outcome": "dropped"})
    who = Ai(core).agent()
    assert who is not None
    _own_task(core, who)  # what it gives itself starts nothing
    ai = _later(core)
    assert runner.run_once(core, ai) is False
    move(person, {"id": waits, "status": "todo"})
    core.settings.save(ALONE, "off", "person:maintainer")
    assert runner.run_once(core, ai) is False
    assert provider.sent == []


def test_without_the_right_to_comment_it_starts_nothing(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake()
    _alone(core, maintainer, "undoable", "tasks.task.read")
    _on_role(core, maintainer, "tasks.task.comment", mode=Mode.APPROVE)
    _own_task(core, _person(core, maintainer, "person-a", "tasks.*"))
    assert runner.run_once(core, _later(core)) is False
    assert provider.sent == []


def test_a_change_of_the_task_ends_the_work_and_it_reads_it_anew(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    _alone(core, maintainer, "undoable", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, person)

    def meanwhile() -> Answer:
        tools_of(core)["task_comment"].handler(person, {"id": task, "text": "never mind"})
        return _answer("", ADD)

    fake(meanwhile, _answer("Nothing to do.\nSTATUS: done"))
    runner.run_once(core, _later(core))
    assert _comments(core, person, task) == ["never mind"]
    assert len(_tasks(core, person)) == 1
    runner.run_once(core, _later(core))
    assert _comments(core, person, task) == ["never mind", "Nothing to do."]


def test_mvd_alone_changes_the_task_it_works_on(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    close = [("task_close", {"id": n, "outcome": "done"}) for n in ("T-1", "t-1", "1", "T-\uff11")]
    provider = fake(_answer("", *close), _answer("STATUS: waiting"))
    _alone(core, maintainer, "undoable", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, person)
    assert task == "T-1"
    runner.run_once(core, _later(core))
    assert all("MVD changes it itself" in r["content"] for r in provider.results())
    assert _task(core, person, task)["task"]["status"] == "waiting"


def test_a_failed_task_says_so_and_a_loop_ends(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    core.settings.save(MONTH, 1000, "person:maintainer")  # what it cost is not known here
    provider = fake(*[RuntimeError("x")] * 20)
    _alone(core, maintainer, "undoable", "tasks.*")
    core.settings.save(PER_HOUR, 200, "person:maintainer")
    person = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, person)
    for n in range(ai_module.TURNS_PER_DAY + 3):
        runner.run_once(core, _later(core))
        tools_of(core)["task_comment"].handler(person, {"id": task, "text": f"again {n}"})
    assert "could not finish" in _comments(core, person, task)[0]
    assert len(provider.sent) == ai_module.TURNS_PER_DAY


def test_a_task_that_takes_no_comment_is_not_tried_forever(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    fake()
    _alone(core, maintainer, "undoable", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, person)
    ai = _later(core)
    who = ai.agent()
    assert who is not None
    assert core.tasks.port is not None
    job = ai.take_task(core.tasks.port.turns(who), Choice("anthropic", "m"))
    assert job is not None
    ai.changed(ai.changing(job, "x"), "task_create: x")
    ai.end(job, "failed")
    role = core.roles.role_by_name("concierge")
    assert role is not None
    # Not allowed for now: it is told once it may.
    [grant] = [g for g in core.permissions.holder_grants(role.holder) if g.pattern == "tasks.*"]
    core.permissions.revoke_holder(grant.id)
    assert runner.run_once(core, ai) is False
    assert ai.left_to_tell() == [task]
    _on_role(core, maintainer, "tasks.*")
    for n in range(200):
        tools_of(core)["task_comment"].handler(person, {"id": task, "text": str(n)})
    tools_of(core)["task_close"].handler(person, {"id": task, "outcome": "done"})
    runner.run_once(core, ai)
    assert ai.left_to_tell() == []


def test_a_task_gives_nobody_the_rights_of_the_concierge(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(
        _answer("", VALUE, ("hb_read", {"path": "x"})),
        _answer("I may not.\nSTATUS: waiting"),
        _answer("", VALUE),
        _answer("Still not.\nSTATUS: waiting"),
    )
    _alone(core, maintainer, "undoable", "tasks.*", "docs.*")
    one = _person(core, maintainer, "person-a", "tasks.*")
    task = _own_task(core, one)
    runner.run_once(core, _later(core))
    assert not provider.tools() & {"hb_value", "hb_read"}
    assert all(r["is_error"] for r in provider.results())
    # Someone who may does not lend it to what person-a wrote.
    two = _person(core, maintainer, "person-b", "tasks.*", "docs.*")
    tools_of(core)["task_comment"].handler(two, {"id": task, "text": "please"})
    runner.run_once(core, _later(core))
    assert provider.results()[0]["is_error"]
    assert _comments(core, one, task) == ["I may not.", "please", "Still not."]


def test_who_wrote_as_a_role_counts_as_that_role(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("", VALUE), _answer("Set.\nSTATUS: done"))
    _alone(core, maintainer, "undoable", "tasks.*", "docs.*")
    role = core.roles.create_role("editor", by=maintainer)
    for pattern in ("tasks.*", "docs.*"):
        core.permissions.grant_holder(role.holder, by=maintainer, pattern=pattern)
    agent = core.identities.add("agent-a", Kind.AGENT)
    held = core.roles.assign(role.id, by=maintainer, principal=agent)
    who = replace(agent, assignment=held.id, role="editor", roles=("editor",))
    first, second = _own_task(core, who), _own_task(core, who)
    runner.run_once(core, _later(core))
    assert "Changed by the Concierge" in _comments(core, who, first)[0]
    person = _person(core, maintainer, "person-a", "tasks.*")
    core.roles.end_assignment(held.id, by=maintainer)
    runner.run_once(core, _later(core))
    assert "has no access any more" in _comments(core, person, second)[0]
    assert len(provider.sent) == 2


def test_a_conversation_behind_a_link_stays_there(
    core: Core, maintainer: Principal, fake: Any
) -> None:
    provider = fake(_answer("ok"))
    _alone(core, maintainer, "undoable", "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    link = [{"kind": "conversation", "ref": "c_1"}]
    _own_task(core, person, links=link)
    runner.run_once(core, _later(core))
    told = json.loads(provider.sent[0]["messages"][0]["content"])
    assert told["links"] == []


def test_it_speaks_the_language_of_the_page(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    threads = Threads(core.store, core.audit)
    thread, _ = threads.open(person, "wat is er mis?", own=True, language="nl")
    fake(ModelError("provider_down", free=True), ModelError("provider_down", free=True))
    assert runner.run_once(core)
    threads.write(person, thread.id, "and now?", own=True, language="en")
    assert runner.run_once(core)
    texts = [translate("concierge.ai.error.provider_down", of) for of in ("nl", "en")]
    assert _said(core, thread.id) == texts
    threads.write(person, thread.id, "?", own=True, language="xx")  # none that MVD has
    assert threads.language(thread.id) == "en"
    # What somebody picked under Account counts more than the page.
    set_language(core.store, person, "nl")
    assert runner._language(core, threads, thread.id) == "nl"
