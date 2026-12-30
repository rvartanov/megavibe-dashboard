"""Taking over a hand-written site (ADR 0006 decision 5): what the agent reports is matched
with the routes it applied, and a route for a name in a hand-written block needs a word of
confirmation. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_system_machine_routes import BASE, change, machine, operator, save

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.system import model
from mvd.system.store import SCHEMA
from mvd.system.take_over import suggestion


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core))
    core.store.close()


def report(client: TestClient, agent: dict[str, str], *hosts: str) -> None:
    found = [{"host": h, "managed": False, "upstreams": ["127.0.0.1:8080"]} for h in hosts]
    body = {"version": "0.1", "caddy": {"version": "v2", "sites": found}}
    answer = client.post(f"{BASE}/agent/report", json=body, headers=agent)
    assert answer.status_code == 200, answer.text


def applied(client: TestClient, agent: dict[str, str], revision: int, code: str = "") -> None:
    body: dict[str, Any] = {"revision": revision, "ok": not code}
    if code:
        body["code"] = code
    assert client.post(f"{BASE}/agent/applied", json=body, headers=agent).status_code == 200


def sites(client: TestClient, who: dict[str, str]) -> dict[str, dict[str, Any]]:
    shown = client.get(f"{BASE}/machines/server-a", headers=who).json()
    return {s["host"]: s for s in shown["report"]["caddy"]["sites"]}


def preview(client: TestClient, who: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    seen = client.post(f"{BASE}/machines/server-a/routes/preview", json=body, headers=who)
    assert seen.status_code == 200, seen.text
    return dict(seen.json())


def test_a_site_counts_as_managed_once_the_agent_applied_its_route(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "app.example.test", "old.example.test")
    assert sites(client, who)["app.example.test"]["managed"] is False
    change(client, who, save(0), acknowledge_handwritten=True)
    assert sites(client, who)["app.example.test"]["managed"] is False  # not applied yet
    applied(client, agent, 1)
    shown = sites(client, who)
    assert shown["app.example.test"]["managed"] is True
    assert shown["old.example.test"]["managed"] is False


def test_a_failed_change_leaves_the_earlier_routes_managed(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    applied(client, agent, 1)
    report(client, agent, "app.example.test", "old.example.test")
    change(client, who, save(1, domain="old.example.test"), acknowledge_handwritten=True)
    applied(client, agent, 2, "caddy_invalid")
    shown = sites(client, who)
    assert shown["app.example.test"]["managed"] is True
    assert shown["old.example.test"]["managed"] is False


def test_a_route_for_a_hand_written_name_needs_a_confirmation(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "app.example.test", "old.example.test")
    assert preview(client, who, save(0))["handwritten"] == ["app.example.test"]
    refused = change(client, who, save(0))
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "acknowledge_handwritten"
    routes = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()
    assert routes["revision"] == 0
    assert change(client, who, save(0), acknowledge_handwritten=True).status_code == 200


def test_a_name_that_mvd_already_serves_or_nobody_serves_needs_none(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    assert preview(client, who, save(0))["handwritten"] == []  # no report yet
    change(client, who, save(0))
    applied(client, agent, 1)
    report(client, agent, "app.example.test", "old.example.test")
    assert preview(client, who, save(1, path="/b", port=8082))["handwritten"] == []
    assert preview(client, who, save(1, domain="new.example.test"))["handwritten"] == []


def test_a_name_that_a_wildcard_site_answers_for_needs_a_confirmation(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "*.example.test", "*.other.test")
    seen = preview(client, who, save(0))
    assert (seen["handwritten"], seen["wildcards"]) == ([], ["*.example.test"])
    refused = change(client, who, save(0))
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "acknowledge_wildcard"
    # The word for a block of its own is not the word for this.
    assert change(client, who, save(0), acknowledge_handwritten=True).status_code == 409
    assert change(client, who, save(0), acknowledge_wildcard=True).status_code == 200
    applied(client, agent, 1)
    # Served by MVD now, so another path of the same name asks nothing.
    assert preview(client, who, save(1, path="/b", port=8082))["wildcards"] == []
    # A star stands for one label.
    assert preview(client, who, save(1, domain="a.b.example.test"))["wildcards"] == []


def test_going_back_to_a_route_whose_block_is_back_needs_a_confirmation(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    applied(client, agent, 1)
    rid = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()["routes"][0]["id"]
    change(client, who, {"action": "remove_route", "route_id": rid, "revision": 1})
    applied(client, agent, 2)
    report(client, agent, "app.example.test")  # put back by hand
    back = {"action": "rollback", "revision": 2}
    assert preview(client, who, back)["handwritten"] == ["app.example.test"]


def test_the_site_says_which_service_a_route_would_point_at(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "app.example.test", "*.example.test")
    shown = sites(client, who)
    assert shown["app.example.test"]["take_over"] == {"domain": "app.example.test", "port": 8080}
    assert shown["*.example.test"]["take_over"] is None


@pytest.mark.parametrize(
    ("upstreams", "port"),
    [
        (["127.0.0.1:8080"], 8080),
        (["localhost:9000"], 9000),
        ([":3000"], 3000),
        ([], None),  # files, a redirect
        (["127.0.0.1:8080", "127.0.0.1:8081"], None),
        (["192.0.2.7:8080"], None),  # another machine
        (["unix//run/app.sock"], None),
        (["127.0.0.1:443"], None),  # the machine's Caddy itself
        (["127.0.0.1:2019"], None),  # an admin port
        (["127.0.0.1:x"], None),
    ],
)
def test_only_one_service_on_this_machine_can_be_taken_over(
    upstreams: list[str], port: int | None
) -> None:
    found = suggestion("app.example.test", upstreams)
    assert (found and found["port"]) == port


def test_a_route_mvd_wants_already_is_not_offered_again(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "app.example.test")
    change(client, who, save(0, access=model.LOCAL_HTTPS), acknowledge_handwritten=True)
    assert sites(client, who)["app.example.test"]["take_over"] is None


def test_a_name_that_was_never_applied_keeps_asking_after_more_changes(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    applied(client, agent, 1)
    report(client, agent, "app.example.test", "old.example.test")
    old = save(1, domain="old.example.test")
    change(client, who, old, acknowledge_handwritten=True)
    applied(client, agent, 2, "caddy_invalid")
    client.post(f"{BASE}/machines/server-a/routes/resume", headers=who)
    again = save(2, domain="old.example.test", path="/b")
    change(client, who, again, acknowledge_handwritten=True)
    # Neither kept version is the applied one now.
    assert sites(client, who)["old.example.test"]["managed"] is False
    assert sites(client, who)["app.example.test"]["managed"] is True
    more = save(3, domain="new.example.test")
    assert preview(client, who, more)["handwritten"] == ["old.example.test"]


def test_a_late_answer_for_an_older_version_does_not_change_the_names(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    report(client, agent, "app.example.test", "new.example.test")
    change(client, who, save(0), acknowledge_handwritten=True)
    change(client, who, save(1, domain="new.example.test"), acknowledge_handwritten=True)
    applied(client, agent, 2)
    applied(client, agent, 1)
    assert all(site["managed"] for site in sites(client, who).values())


def test_the_migration_reads_the_names_from_the_applied_version(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    applied(client, agent, 1)
    change(client, who, save(1, domain="new.example.test"))
    report(client, agent, "app.example.test", "new.example.test")
    fill = next(m for m in SCHEMA.migrations if "last applied" in m.name).statements[1]
    with core.store.transaction() as conn:
        conn.execute("UPDATE system_machine SET applied_names = NULL")
        conn.execute(fill)
    shown = sites(client, who)
    assert shown["app.example.test"]["managed"] is True
    assert shown["new.example.test"]["managed"] is False
