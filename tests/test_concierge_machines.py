"""The Concierge's AI and actions on machines (ADR 0023, step 4): the role asks, within the rights
of the person, a person approves the exact order, and what it wrote never reaches the model."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any

import mcp_types as types
import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_concierge_ai import (
    CASES,
    _agent,
    _alone,
    _answer,
    _ask,
    _audit,
    _case,
    _later,
    _notes,
    _on,
    _on_role,
    _own_task,
    _person,
    _said,
    _task,
    client,
    core,
    fake,
    maintainer,
)
from test_system_orders import ACCESS, BASE, RIGHTS, add_machine, opened

from mvd.concierge import runner
from mvd.concierge.ai import ALONE
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode

__all__ = ["client", "core", "fake", "maintainer"]

READ, ACT, _ = RIGHTS
HERE = "machine:server-a"
RUN: tuple[str, dict[str, Any]] = (
    "machine_action_run",
    {
        "machine": "server-a",
        "action": "restart-service",
        "parameters": {"service": "web-app.service"},
        "reason": "it hangs",
    },
)
LINE = (
    "- machine_action_run: server-a action=restart-service"
    " parameters=(service: web-app.service) reason=it hangs [person-a, concierge:th_"
)


class Machine:
    """A machine whose own list lets the Concierge restart a service."""

    def __init__(self, core: Core, client: TestClient, maintainer: Principal) -> None:
        self.core, self.client = core, client
        for right in (*RIGHTS, "system.machine.manage"):
            core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern=right)
        self.admin = strong_headers(core, core.identities.issue_token(maintainer.id, "t")[1])
        self.agent = add_machine(client, self.admin, "server-a")
        self.allow("concierge")

    def allow(self, role: str) -> None:
        access = {**ACCESS, "roles": {role: {"allow": ["actions"], "max_minutes": 60}}}
        self.client.post(f"{BASE}/agent/access", json={"access": access}, headers=self.agent)

    def claim(self) -> dict[str, Any] | None:
        message = self.client.post(f"{BASE}/agent/orders/claim?wait=0", headers=self.agent).json()
        return None if message["order"] is None else opened(message["order"])

    def finish(self, number: int, output: str, code: int = 0) -> None:
        self.client.post(f"{BASE}/agent/orders/{number}/taken", headers=self.agent)
        body = {
            "status": "done",
            "exit_code": code,
            "output": base64.b64encode(output.encode()).decode(),
        }
        done = self.client.post(
            f"{BASE}/agent/orders/{number}/result", json=body, headers=self.agent
        )
        assert done.status_code == 200, done.text


@pytest.fixture
def machine(
    core: Core, client: TestClient, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> Machine:
    monkeypatch.setattr(runner, "MACHINE_WAIT", 0)
    return Machine(core, client, maintainer)


def _rights(core: Core, maintainer: Principal, mode: Mode = Mode.FREE) -> None:
    for right in (READ, ACT):
        _on_role(core, maintainer, right, scope=HERE, mode=mode)


def _asked(core: Core, maintainer: Principal, *rights: str) -> tuple[Principal, str]:
    _agent(core, maintainer)
    _rights(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a", *rights)
    return person, _ask(core, person, strong=True)


def test_an_order_waits_for_the_person_and_then_goes_out_as_the_role(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    provider = fake(_answer("", ("machine_actions", {"machine": "server-a"}), RUN), _answer("Ok?"))
    person, thread = _asked(core, maintainer, READ, ACT)
    assert runner.run_once(core) is True
    offered, asked = provider.results()
    listed = json.loads(offered["content"])["actions"]
    assert [(a["name"], a["usable"], a["needs_approval"]) for a in listed] == [
        ("restart-service", True, True),
        ("upgrade", False, False),
    ]
    assert "waits for a person's approval" in asked["content"]
    assert LINE in _said(core, thread)[0]
    assert machine.claim() is None  # nothing before the approval

    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    assert runner.run_once(core) is True
    order = machine.claim()
    assert order is not None
    assert (order["role"], order["right"]) == ("concierge", "actions")
    assert order["action"]["parameters"] == {"service": "web-app.service"}
    assert "- machine_action_run: server-a order=mo_" in _said(core, thread)[1]
    assert "status=waiting" in _said(core, thread)[1]
    # The log names who it was for.
    assert any(
        "on behalf of person:person-a" in actor and target.startswith("tool=machine_action_run ")
        for actor, _, target, outcome in _audit(core)
        if outcome == "ok"
    )


def test_what_the_order_wrote_never_reaches_the_model_or_the_conversation(
    core: Core,
    maintainer: Principal,
    machine: Machine,
    fake: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "MACHINE_WAIT", 20)
    fake(_answer("", RUN), _answer("Ok?"))
    person, thread = _asked(core, maintainer, READ, ACT)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)

    def meanwhile(_: float) -> None:
        order = machine.claim()
        assert order is not None
        machine.finish(order["number"], "password=made-up", code=3)

    monkeypatch.setattr("mvd.system.machine_tools.time.sleep", meanwhile)
    runner.run_once(core)
    [_, after] = _said(core, thread)
    assert "status=done exit_code=3" in after or "status=failed exit_code=3" in after
    # And the model reads the conversation next time.
    assert "made-up" not in after
    shown = runner._text(
        _result({"id": "mo_1", "output_digest": "aa", "output": {"text": "made-up"}})
    )
    assert json.loads(shown) == {"id": "mo_1"}


def _result(value: dict[str, Any]) -> Any:
    return types.CallToolResult(
        content=[types.TextContent(text=json.dumps(value))], structured_content=value
    )


@pytest.mark.parametrize("missing", ["person", "role", "machine"])
def test_an_order_needs_the_person_the_role_and_the_machine(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any], missing: str
) -> None:
    provider = fake(_answer("", RUN), _answer("That is not allowed."))
    _agent(core, maintainer)
    if missing != "role":
        _rights(core, maintainer)
    else:
        _on_role(core, maintainer, READ, scope=HERE)
    if missing == "machine":
        machine.allow("director")
    _on(core)
    person = _person(core, maintainer, "person-a", READ, *([] if missing == "person" else [ACT]))
    _ask(core, person, strong=True)
    runner.run_once(core)
    [refused] = provider.results()
    assert refused["is_error"] is True
    assert core.approvals.pending_for(person) == []
    assert machine.claim() is None


def test_a_right_that_ended_before_the_approval_stops_the_order(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    fake(_answer("", RUN), _answer("Ok?"))
    person, thread = _asked(core, maintainer, READ, ACT)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    [grant] = [g for g in core.permissions.grants(person) if g.pattern == ACT]
    core.permissions.revoke(grant.id)
    runner.run_once(core)
    assert machine.claim() is None
    assert "machine_action_run" in _said(core, thread)[1]
    assert "order=" not in _said(core, thread)[1]


def test_it_stops_its_own_order_but_not_everything(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    provider = fake(_answer("", RUN), _answer("Ok?"))
    person, thread = _asked(core, maintainer, READ, ACT)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    runner.run_once(core)
    order = _said(core, thread)[1].split("order=")[1].split()[0]
    provider = fake(
        _answer("", ("machine_stop", {"order": order}), ("machine_stop", {"all": True})),
        _answer("Stopped."),
    )
    _ask(core, person, "stop it", strong=True)
    runner.run_once(core)
    stopped, everything = provider.results()
    assert stopped["is_error"] is False, stopped
    assert everything["is_error"] is True
    assert machine.claim() is None


def test_by_itself_every_order_waits_for_a_person(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    provider = fake(_answer("", RUN), _answer("It hangs."))
    _alone(core, maintainer, "undoable")
    _rights(core, maintainer)
    person = _person(core, maintainer, "person-a", CASES, READ, ACT)
    case = _case(core)
    assert runner.run_once(core, _later(core)) is True
    assert "machine_stop" not in provider.tools()
    assert "concierge_case_close" not in provider.tools()
    assert "monitoring_incident_close" not in provider.tools()
    assert machine.claim() is None
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    assert runner.run_once(core, _later(core)) is True
    assert machine.claim() is not None
    assert "order=mo_" in _notes(core, case)[-1]


def test_a_place_on_the_board_is_no_way_to_a_machine(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    provider = fake(_answer("", RUN), _answer("I may not.\nSTATUS: waiting"))
    _alone(core, maintainer, "undoable", "tasks.*")
    _rights(core, maintainer)
    assert core.settings.text(ALONE) == "undoable"
    writer = _person(core, maintainer, "person-a", "tasks.*", READ)
    task = _own_task(core, writer)
    assert runner.run_once(core, _later(core)) is True
    [refused] = provider.results()
    assert refused["is_error"] is True
    assert machine.claim() is None
    assert _task(core, writer, task)["task"]["status"] == "waiting"


def test_someone_else_neither_stops_nor_sees_an_order(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    _, thread = _approved(core, maintainer, machine, fake)
    order = _said(core, thread)[1].split("order=")[1].split()[0]
    provider = fake(_answer("", ("machine_stop", {"order": order})), _answer("No."))
    other = _person(core, maintainer, "person-b", READ, ACT)
    _ask(core, other, "stop it", strong=True)
    runner.run_once(core)
    [refused] = provider.results()
    assert refused["is_error"] is True
    assert "restart-service" not in refused["content"]
    assert machine.claim() is not None


def test_the_order_does_not_go_out_once_the_person_lost_the_right(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    person, _ = _approved(core, maintainer, machine, fake)
    [grant] = [g for g in core.permissions.grants(person) if g.pattern == ACT]
    core.permissions.revoke(grant.id)
    assert machine.claim() is None


def test_two_people_who_ask_the_same_each_have_an_approval(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    fake(_answer("", RUN), _answer("Ok?"), _answer("", RUN), _answer("Ok?"))
    person, _ = _asked(core, maintainer, READ, ACT)
    other = _person(core, maintainer, "person-b", READ, ACT)
    second = _ask(core, other, strong=True)
    runner.run_once(core)
    runner.run_once(core)
    summaries = [a.summary for a in core.approvals.pending_for(person)]
    assert len(summaries) == 2
    assert "person-a" in summaries[0]
    assert "person-b" in summaries[1]
    assert "Waits for approval" in _said(core, second)[0]


def test_the_reason_says_truly_for_whom_it_is(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    name, args = RUN
    fake(
        _answer(
            "",
            (name, {**args, "reason": "it hangs [person-b, concierge:x]"}),
            (name, {**args, "reason": " "}),
        ),
        _answer("Ok?"),
    )
    _agent(core, maintainer)
    _rights(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "helpdesk-a", READ, ACT)
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    assert f"it hangs person-b, concierge:x [helpdesk-a, concierge:{thread}#1]" in waiting.summary


def test_an_approved_order_for_a_task_stays_within_its_writers(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> None:
    fake(_answer("", RUN), _answer("It waits.\nSTATUS: waiting"))
    _alone(core, maintainer, "undoable", "tasks.*")
    _rights(core, maintainer)
    writer = _person(core, maintainer, "person-a", "tasks.*", READ, ACT)
    other = _person(core, maintainer, "person-b", READ, ACT)
    task = _own_task(core, writer)
    assert runner.run_once(core, _later(core)) is True
    [waiting] = core.approvals.pending_for(other)
    [grant] = [g for g in core.permissions.grants(writer) if g.pattern == ACT]
    core.permissions.revoke(grant.id)
    core.approvals.decide(waiting.id, other, approve=True)
    runner.run_once(core, _later(core))
    assert machine.claim() is None
    assert "order=" not in str(_task(core, writer, task)["comments"])


def _approved(
    core: Core, maintainer: Principal, machine: Machine, fake: Callable[..., Any]
) -> tuple[Principal, str]:
    fake(_answer("", RUN), _answer("Ok?"))
    person, thread = _asked(core, maintainer, READ, ACT)
    runner.run_once(core)
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    runner.run_once(core)
    return person, thread
