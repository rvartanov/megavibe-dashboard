"""The MCP tools for machines (ADR 0016 decision 9): the same checks as the API."""

from __future__ import annotations

import base64
import threading
import time
from typing import Any

import pytest
from test_system_orders import ACCESS, World, add_machine, opened, world

from mvd.core.identity import Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.core.permissions import Mode
from mvd.system import machine_tools

__all__ = ["world"]

RESTART = {
    "machine": "server-a",
    "action": "restart-service",
    "parameters": {"service": "web-app.service"},
    "reason": "it hangs",
    "wait": 0,
}


def as_role(world: World) -> Principal:
    token = world.token["Authorization"].removeprefix("Bearer ")
    who = world.core.identities.authenticate(token)
    assert who is not None
    return who


class Tools:
    """The tools as the app offers them, sharing the orders with the app's own API."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.who = as_role(world)
        self.tools = tools_of(world.core)

    def call(self, name: str, args: dict[str, Any] | None = None) -> Any:
        return run_tool(self.world.core, self.who, self.tools[name], args or {})

    def good(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        answer = self.call(name, args)
        assert not answer.is_error, answer.content
        return dict(answer.structured_content)

    def bad(self, name: str, args: dict[str, Any] | None = None) -> str:
        answer = self.call(name, args)
        assert answer.is_error, answer.structured_content
        return str(answer.content[0].text)


@pytest.fixture
def tools(world: World) -> Tools:
    return Tools(world)


def test_a_role_sees_only_its_machines_and_what_it_may_do(tools: Tools) -> None:
    add_machine(tools.world.client, tools.world.admin, "server-b")
    found = tools.good("machine_list")
    assert [(m["name"], m["takes_orders"]) for m in found["machines"]] == [("server-a", True)]
    assert found["stopped"] is False
    offered = tools.good("machine_actions", {"machine": "server-a"})["actions"]
    assert [(a["name"], a["usable"]) for a in offered] == [
        ("restart-service", True),
        ("upgrade", True),
    ]
    assert offered[0]["parameters"] == {"service": {"values": ["web-app.service"]}}
    assert "not allowed" in tools.bad("machine_actions", {"machine": "server-b"})


def test_why_an_action_cannot_be_used_is_said(tools: Tools) -> None:
    tools.world.revoke("system.machine.sudo")
    less = {**ACCESS, "roles": {"director": {"allow": ["sudo"], "max_minutes": 60}}}
    tools.world.client.post(
        "/api/system/agent/access", json={"access": less}, headers=tools.world.agent
    )
    offered = tools.good("machine_actions", {"machine": "server-a"})["actions"]
    assert [(a["usable"], a["why_not"]) for a in offered] == [
        (False, "order_not_allowed_there"),
        (False, "order_role_only"),
    ]


def test_an_action_runs_and_its_output_comes_back(tools: Tools) -> None:
    asked = tools.good("machine_action_run", RESTART)
    assert (asked["status"], asked["output"]) == ("waiting", None)
    number = tools.world.claimed()["number"]
    tools.world.finish(number, output=base64.b64encode(b"restarted\n").decode())
    done = tools.good("machine_output", {"order": asked["id"]})
    assert (done["status"], done["exit_code"]) == ("done", 0)
    assert done["output"] == {"text": "restarted\n", "truncated": False}
    # The API shows the same: one set of orders per core.
    assert tools.world.follow(asked["id"])["output"] == done["output"]


def test_a_call_waits_for_the_result(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(machine_tools, "LOOK_EVERY", 0.02)
    answers: list[dict[str, Any]] = []
    call = threading.Thread(
        target=lambda: answers.append(tools.good("machine_action_run", {**RESTART, "wait": 20}))
    )
    call.start()
    until = time.monotonic() + 10
    message = None
    while message is None and time.monotonic() < until:
        message = tools.world.claim()["order"]
    assert message is not None
    tools.world.finish(opened(message)["number"])
    call.join(10)
    assert [a["status"] for a in answers] == ["done"]


def test_too_many_waiting_calls_answer_at_once(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(machine_tools, "MAX_WAITING", 0)
    tools.world.core.tools = None  # made again, now with no room for a waiting call
    fresh = Tools(tools.world)
    began = time.monotonic()
    assert fresh.good("machine_action_run", {**RESTART, "wait": 50})["status"] == "waiting"
    assert time.monotonic() - began < 5


def test_a_token_that_ended_ends_the_wait(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(machine_tools, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(machine_tools, "credential_still_valid", lambda: False)
    said = tools.bad("machine_action_run", {**RESTART, "wait": 5})
    # The order stands, so the answer names it, and it can be found again.
    (mine,) = tools.good("machine_output")["orders"]
    assert "sign in again" in said
    assert mine["id"] in said
    assert mine["status"] == "waiting"


def test_a_right_to_look_that_ends_ends_the_wait(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(machine_tools, "LOOK_EVERY", 0.01)
    order = tools.good("machine_action_run", RESTART)["id"]
    tools.world.revoke("system.machine.read")
    began = time.monotonic()
    assert "not allowed" in tools.bad("machine_output", {"order": order, "wait": 20})
    assert time.monotonic() - began < 5
    assert "not allowed" in tools.bad("machine_list")


def test_a_right_on_a_machine_that_is_gone_shows_nothing(tools: Tools) -> None:
    tools.world.revoke("system.machine.read")
    tools.world.grant("system.machine.read", "machine:server-z")
    assert tools.good("machine_list")["machines"] == []


def test_a_secret_never_reaches_the_approver(tools: Tools) -> None:
    tools.world.revoke("system.machine.actions")
    tools.world.grant("system.machine.actions", "machine:server-a", Mode.APPROVE)
    leaking = {**RESTART, "reason": "use sk-made-up-example"}
    assert "order_hidden_parameter" in tools.bad("machine_action_run", leaking)


def test_who_acts_for_a_person_does_not_stop_everything(tools: Tools) -> None:
    acting = tools.world.core.on_behalf(tools.world.person.id, "agent-a instruction=x#1")
    assert acting is not None
    tools.who = acting
    assert "stop_by_person" in tools.bad("machine_stop", {"all": True})


def test_what_the_api_refuses_the_tool_refuses(tools: Tools) -> None:
    assert "not allowed" in tools.bad("machine_action_run", {**RESTART, "machine": "server-b"})
    assert "order_action_unknown" in tools.bad("machine_action_run", {**RESTART, "action": "none"})
    missing = {k: v for k, v in RESTART.items() if k != "parameters"}
    assert "order_parameters_invalid" in tools.bad("machine_action_run", missing)
    assert "all text" in tools.bad("machine_action_run", {**RESTART, "parameters": {"service": 1}})
    assert "all text" in tools.bad("machine_action_run", {**RESTART, "reason": ""})
    assert "wait" in tools.bad("machine_action_run", {**RESTART, "wait": 51})
    tools.world.revoke("system.machine.actions")
    assert "not allowed" in tools.bad("machine_action_run", RESTART)
    assert tools.world.claim()["order"] is None


def test_an_approval_is_asked_once_and_carried_by_the_same_call(tools: Tools) -> None:
    tools.world.revoke("system.machine.actions")
    tools.world.grant("system.machine.actions", "machine:server-a", Mode.APPROVE)
    offered = tools.good("machine_actions", {"machine": "server-a"})["actions"]
    assert offered[0]["needs_approval"] is True
    waits = tools.call("machine_action_run", RESTART)
    assert waits.is_error
    assert waits.structured_content["status"] == "approval_required"
    assert tools.world.claim()["order"] is None


def test_an_order_of_another_is_unknown(tools: Tools) -> None:
    order = tools.good("machine_action_run", RESTART)["id"]
    other = Tools(tools.world)
    other.who = tools.world.person
    assert other.good("machine_output") == {"orders": []}
    assert "order_unknown" in other.bad("machine_output", {"order": order, "wait": 0})
    assert "order_unknown" in other.bad("machine_stop", {"order": order})


def test_stopping_one_order_or_everything(tools: Tools) -> None:
    order = tools.good("machine_action_run", RESTART)["id"]
    assert tools.good("machine_stop", {"order": order})["status"] == "stopped"
    assert "either" in tools.bad("machine_stop", {})
    assert "either" in tools.bad("machine_stop", {"order": order, "all": True})
    # Only by name for an assistant: a person has to start everything again.
    tools.bad("machine_stop", {"all": True})
    assert tools.good("machine_list")["stopped"] is False
    tools.world.grant("system.machine.stop", None)
    tools.good("machine_action_run", RESTART)
    assert tools.good("machine_stop", {"all": True}) == {"waiting": 1, "running": 0}
    assert tools.good("machine_list")["stopped"] is True
    assert "machines_stopped" in tools.bad("machine_action_run", RESTART)
