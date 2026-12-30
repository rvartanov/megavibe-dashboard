"""The Concierge's AI and what the pages of the estate do (ADR 0023, step 4): routes, domains,
machines, boards, roles and settings, with the same checks as the pages."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_concierge_ai import (
    CASES,
    _agent,
    _alone,
    _answer,
    _ask,
    _case,
    _later,
    _on,
    _person,
    _said,
    client,
    core,
    fake,
    maintainer,
)

from mvd.concierge import runner
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.system import model

__all__ = ["client", "core", "fake", "maintainer"]

BASE = "/api/system"
ROUTES = tuple(f"system.route.{name}" for name in ("read", "preview", "apply", "publish"))


@pytest.fixture
def machine(core: Core, client: TestClient, maintainer: Principal) -> dict[str, str]:
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="*")
    for right in (*ROUTES, "system.machine.manage", "core.settings.manage", "security.secret.move"):
        core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern=right)
    admin = strong_headers(core, core.identities.issue_token(maintainer.id, "t")[1])
    code = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin).json()["code"]
    enrol = {"machine": "server-a", "code": code, "version": "0.1"}
    token = client.post(f"{BASE}/agent/enrol", json=enrol).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _route(core: Core, who: Principal, domain: str, access: str) -> tuple[dict[str, Any], str]:
    """The change of a route and the plan it gets, as the model would read it."""
    body = {
        "machine": "server-a",
        "action": "save_route",
        "route": {"domain": domain, "port": 8080, "access": access},
        "revision": 0,
    }
    seen = run_tool(core, who, tools_of(core)["machine_route_preview"], body)
    assert not seen.is_error, seen.content
    return body, seen.structured_content["plan_id"]


def _has(core: Core, who: Principal) -> list[str]:
    read = run_tool(core, who, tools_of(core)["machine_routes"], {"machine": "server-a"})
    return [r["domain"] for r in read.structured_content["routes"]]


def test_a_private_route_is_made_and_a_public_one_waits(
    core: Core, maintainer: Principal, machine: dict[str, str], fake: Callable[..., Any]
) -> None:
    person = _person(core, maintainer, "person-a", *ROUTES)
    _agent(core, maintainer, *ROUTES)
    _on(core)
    body, plan = _route(core, person, "app.example.test", model.LOCAL_HTTPS)
    provider = fake(
        _answer("", ("machine_route_apply", {**body, "plan_id": plan})), _answer("Done.")
    )
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    assert provider.results()[0]["is_error"] is False, provider.results()
    assert _has(core, person) == ["app.example.test"]
    assert (
        "machine_route_apply: server-a action=save_route route=(domain: app"
        in (_said(core, thread)[0])
    )

    public = {**body, "revision": 1}
    public["route"] = {"domain": "www.example.nl", "port": 8080, "access": model.PUBLIC}
    seen = run_tool(core, person, tools_of(core)["machine_route_preview"], public)
    assert not seen.is_error, seen.content
    assert seen.structured_content["public"] is True
    public |= {"plan_id": seen.structured_content["plan_id"], "acknowledge_public": True}
    fake(_answer("", ("machine_route_apply", public)), _answer("It waits."))
    _ask(core, person, "and the public one", strong=True)
    runner.run_once(core)
    assert _has(core, person) == ["app.example.test"]
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    runner.run_once(core)
    assert sorted(_has(core, person)) == ["app.example.test", "www.example.nl"]


def test_what_is_new_on_a_machine_and_a_board(
    core: Core,
    client: TestClient,
    maintainer: Principal,
    machine: dict[str, str],
    fake: Callable[..., Any],
) -> None:
    def report(*services: str) -> None:
        running = [{"name": name, "state": "active"} for name in services]
        parts = {"services": running, "timers": [], "containers": [], "apps": []}
        body = {"version": "0.1", "listeners": [], "inventory": parts}
        sent = client.post(f"{BASE}/agent/report", json=body, headers=machine)
        assert sent.status_code == 200, sent.text

    report("web.service")
    report("web.service", "new.service")
    rights = ("system.machine.read", "system.inventory.expect", "tasks.*")
    person = _person(core, maintainer, "person-a", *rights)
    _agent(core, maintainer, *rights)
    _on(core)
    item = {"kind": "service", "name": "new.service"}
    provider = fake(
        _answer(
            "",
            ("machine_details", {"machine": "server-a"}),
            ("machine_expect", {"machine": "server-a", "items": [item]}),
            ("board_create", {"name": "garden", "title": "Garden"}),
            ("board_change", {"name": "garden", "archived": True}),
        ),
        _answer("Done."),
    )
    _ask(core, person, strong=True)
    runner.run_once(core)
    details, *rest = provider.results()
    assert "new.service" in str(json.loads(details["content"])["new"])
    assert [r["is_error"] for r in rest] == [False, False, False], rest
    now = run_tool(core, person, tools_of(core)["machine_details"], {"machine": "server-a"})
    assert "new.service" in str(now.structured_content["new"])  # nothing brings it back: it waits
    [waiting] = core.approvals.pending_for(person)
    core.approvals.decide(waiting.id, person, approve=True)
    runner.run_once(core)
    after = run_tool(core, person, tools_of(core)["machine_details"], {"machine": "server-a"})
    assert "new.service" not in str(after.structured_content["new"])


def test_a_person_marks_a_machine_in_the_browser_only(
    core: Core, maintainer: Principal, machine: dict[str, str]
) -> None:
    item = {"kind": "service", "name": "new.service"}
    said = run_tool(
        core,
        maintainer,
        tools_of(core)["machine_expect"],
        {"machine": "server-a", "items": [item]},
    )
    assert said.is_error
    assert "browser" in said.content[0].text


def test_settings_and_roles_go_along_without_secrets_and_not_to_a_case(
    core: Core, maintainer: Principal, machine: dict[str, str], fake: Callable[..., Any]
) -> None:
    reads = ("core.settings.read", "core.role.read", "core.principal.read", "core.service.read")
    person = _person(core, maintainer, "person-a", CASES, *reads)
    provider = fake(
        _answer(
            "",
            ("core_settings", {}),
            ("core_settings_status", {}),
            ("core_roles", {}),
            ("core_principals", {}),
            ("core_services", {}),
        ),
        _answer("Done."),
    )
    _alone(core, maintainer, "asks", *reads)
    _ask(core, person)
    runner.run_once(core)
    results = provider.results()
    assert [r["is_error"] for r in results] == [False] * 5, results
    assert "made-up-key" not in str(results)  # the key of the AI itself
    assert len(results[0]["content"]) < runner.MAX_RESULT * 0.8  # there is room for more
    settings = {s["key"]: s for s in json.loads(results[0]["content"])["settings"]}
    assert all("value" not in s or s["value"] in (None, "") for s in _secrets(settings))
    assert "person-a" in results[3]["content"]

    provider = fake(_answer("Nothing."))
    _case(core)
    runner.run_once(core, _later(core))
    assert not any(name.startswith("core_") for name in provider.tools())


def _secrets(settings: dict[str, Any]) -> list[dict[str, Any]]:
    found = [s for s in settings.values() if s["kind"] == "secret"]
    assert found
    return found


def test_a_plan_is_no_change_and_one_check_runs_at_a_time(
    core: Core,
    maintainer: Principal,
    machine: dict[str, str],
    fake: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = _person(
        core, maintainer, "person-a", "security.secret.move", "monitoring.check.run", "tasks.*"
    )
    _agent(core, maintainer, "security.secret.move", "monitoring.check.run", "tasks.*")
    _on(core)
    ran: list[str] = []

    def run(on: Core, who: Principal, tool: Any, args: Any, **_: Any) -> Any:
        ran.append(tool.name)  # the answer of a tool that works stands in for the vault's
        return run_tool(on, who, tools_of(on)["board_list"], {})

    monkeypatch.setattr(runner, "run_tool", run)
    move = {"folder": "a", "name": "x", "to_folder": "b"}
    provider = fake(
        _answer("", ("vault_move", move)),
        _answer("", ("vault_move", {**move, "plan_only": False}), ("monitoring_run", {})),
        _answer("Done."),
    )
    thread = _ask(core, person, strong=True)
    runner.run_once(core)
    assert ran == ["vault_move", "vault_move"]
    assert "name one check" in str(provider.results())
    assert _said(core, thread)[0].count("vault_move") == 1


def test_an_agent_announces_what_it_is_about_to_start(
    core: Core, maintainer: Principal, machine: dict[str, str]
) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=maintainer, pattern="system.inventory.expect")
    given = {"machine": "server-a", "items": [{"kind": "service", "name": "job.service"}]}
    tool = tools_of(core)["machine_expect"]
    first = run_tool(core, agent, tool, given)
    assert not first.is_error, first.content
    assert first.structured_content["announced"] == []
    done = run_tool(core, agent, tool, given | {"ahead": True})
    assert done.structured_content["announced"] == ["service job.service"]
    wrong = run_tool(core, agent, tool, given | {"ahead": "yes"})
    assert wrong.is_error


def test_the_concierge_cannot_announce(
    core: Core, maintainer: Principal, machine: dict[str, str], fake: Callable[..., Any]
) -> None:
    right = "system.inventory.expect"
    person = _person(core, maintainer, "person-a", right)
    _agent(core, maintainer, right)
    _on(core)
    given = {"machine": "server-a", "items": [{"kind": "service", "name": "job.service"}]}
    provider = fake(_answer("", ("machine_expect", given | {"ahead": True})), _answer("No."))
    _ask(core, person, strong=True)
    runner.run_once(core)
    (result,) = provider.results()
    assert result["is_error"]
    assert "ahead" in result["content"]
    assert core.approvals.pending_for(person) == []
