"""Editing what is watched (plan step 17): systems and checks over the API, trying a check
without storing it, pausing, and the server-only settings. Synthetic data only."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_monitoring_registry_db import World, bearer, person, signed_in

from mvd import cli
from mvd.app import create_app
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.core.tools import ToolError
from mvd.monitoring import web
from mvd.monitoring.agents import AgentChecks
from mvd.monitoring.catalog import Catalog
from mvd.monitoring.editor import EditError, Merge, _reachable
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import AGENT_EDITABLE, PULL, PullType, validate_check
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.common import Field
from mvd.monitoring.notify import build
from mvd.monitoring.registry import Check, Registry
from mvd.monitoring.rules import Policy
from mvd.monitoring.service import Service
from mvd.monitoring.store import CHANGED, Notice

BASE = "/api/monitoring"
MANAGE = "monitoring.registry.manage"
READ = "monitoring.registry.read"
EN = {"MVD_LANG": "en"}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    built = World(tmp_path)
    built.service.import_registry("operator:cli")
    yield built
    built.core.store.close()


@pytest.fixture
def client(world: World) -> TestClient:
    return signed_in(world.core, person(world.core, MANAGE, READ, "monitoring.status.read"))


def check(world: World, check_id: str) -> Any:
    return world.service.require_registry().checks[check_id]


def code(answer: Any) -> str:
    return str(answer.json()["detail"]["code"])


# -- checks ------------------------------------------------------------------------------


def test_add_a_check_with_an_id_of_its_own(world: World, client: TestClient) -> None:
    body = {"system": "web-app", "type": "tls", "settings": {"host": "app.example.test"}}
    made = client.post(f"{BASE}/checks", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["id"] == "web-app.tls"
    assert client.post(f"{BASE}/checks", json=body).json()["id"] == "web-app.tls-2"
    found = check(world, "web-app.tls")
    assert (found.interval_seconds, found.severity) == (300, 2)
    assert found.settings == {"host": "app.example.test"}
    entry = world.core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == (MANAGE, "ok")
    assert "check:web-app.tls-2 type=tls target=app.example.test" in entry.target


@pytest.mark.parametrize(
    ("type_", "settings", "expected"),
    [
        ("tls", {}, "required"),
        ("tls", {"host": "a.example.test", "command": "rm"}, "unknown_setting"),
        ("tls", {"host": "a.example.test", "port": "443"}, "wrong_kind"),
        ("tls", {"host": "a.example.test", "port": 0}, "out_of_range"),
        ("tls", {"host": "a.example.test", "warn_days": 3, "fail_days": 9}, "invalid"),
        ("http", {"url": "ftp://a.example.test"}, "invalid"),
        ("http", {"url": "https://not a url with spaces"}, "wrong_kind"),
        ("http", {"url": "https://a..example.test"}, "wrong_kind"),
        ("tls", {"host": "a host.example.test"}, "wrong_kind"),
        ("http", {"url": "https://a.example.test/\nx"}, "wrong_kind"),
        ("domain", {"name": "example.test", "rdap_base": "http://10.0.0.1"}, "server_only"),
        ("usage", {"provider": "elsewhere"}, "wrong_kind"),
        ("github", {"repository": "no-owner"}, "invalid"),
        ("usage_push", {"warn_percent": 0}, "out_of_range"),
        ("shell", {}, "unknown_type"),
        ("push", {"url": "https://a.example.test"}, "unknown_setting"),
    ],
)
def test_a_check_that_cannot_work_is_refused(
    world: World, client: TestClient, type_: str, settings: dict[str, Any], expected: str
) -> None:
    before = world.service.require_registry()
    refused = client.post(
        f"{BASE}/checks", json={"system": "web-app", "type": type_, "settings": settings}
    )
    assert (refused.status_code, code(refused)) == (422, expected)
    assert world.service.require_registry() == before


@pytest.mark.parametrize(
    ("type_", "settings"),
    [
        ("http", {"url": "https://a.example.test", "health": True}),
        ("github", {"repository": "example-org/app", "stale_days": 7}),
        ("usage", {"provider": "deepseek", "minimum": 10}),
        ("usage_push", {"warn_percent": 90}),
    ],
)
def test_every_kind_the_page_offers_can_be_added(
    world: World, client: TestClient, type_: str, settings: dict[str, Any]
) -> None:
    offered = {t["type"]: t["fields"] for t in client.get(f"{BASE}/checks").json()["types"]}
    assert set(settings) <= {f["name"] for f in offered[type_]}
    made = client.post(
        f"{BASE}/checks", json={"system": "web-app", "type": type_, "settings": settings}
    )
    assert made.status_code == 201, made.text
    assert check(world, made.json()["id"]).settings == settings


def test_change_a_check_and_keep_its_history(world: World, client: TestClient) -> None:
    world.run(2)
    done = client.put(
        f"{BASE}/checks/web-app.http",
        json={
            "interval_seconds": 3600,
            "severity": 3,
            "settings": {"url": "https://new.example.test"},
        },
    )
    assert done.status_code == 200, done.text
    found = check(world, "web-app.http")
    assert (found.interval_seconds, found.severity) == (3600, 3)
    assert found.settings == {"url": "https://new.example.test"}
    assert len(world.service.incidents("open")) == 2
    assert client.put(f"{BASE}/checks/nope", json={}).status_code == 404


def test_settings_set_on_the_server_stay_and_cannot_be_changed(
    world: World, client: TestClient
) -> None:
    with world.core.store.transaction() as conn:
        conn.execute(
            "UPDATE monitoring_check SET settings = json_set(settings, '$.odd', 'kept')"
            " WHERE id = 'web-app.http'"
        )
    same = {"url": "https://new.example.test", "odd": "kept"}
    url = f"{BASE}/checks/web-app.http"
    assert client.put(url, json={"settings": {"url": same["url"]}}).status_code == 200
    assert check(world, "web-app.http").settings == same
    assert client.put(url, json={"settings": same}).status_code == 200
    changed = client.put(url, json={"settings": {**same, "odd": "other"}})
    assert code(changed) == "unknown_setting"


def test_remove_a_check_only_without_an_open_problem(world: World, client: TestClient) -> None:
    world.run(2)
    refused = client.delete(f"{BASE}/checks/web-app.http")
    assert (refused.status_code, code(refused)) == (409, "open_incident")
    world.status = Status.HEALTHY
    world.run(2)
    assert client.delete(f"{BASE}/checks/web-app.http").status_code == 200
    assert "web-app.http" not in world.service.require_registry().checks
    assert len(world.service.incidents("closed")) == 2  # what happened stays


def test_a_measurement_of_a_check_that_changed_meanwhile_is_dropped(
    world: World, client: TestClient
) -> None:
    world.now += timedelta(hours=1)
    batch = world.service.measure()
    assert client.delete(f"{BASE}/checks/server-a.dns").status_code == 200
    done = client.put(
        f"{BASE}/checks/web-app.http", json={"settings": {"url": "https://new.example.test"}}
    )
    assert done.status_code == 200
    outcomes = world.service.apply(batch)
    assert [o.check.id for o in outcomes] == ["web-app.backup"]


# -- systems -----------------------------------------------------------------------------


def test_add_change_and_remove_a_system(world: World, client: TestClient) -> None:
    made = client.post(
        f"{BASE}/systems", json={"name": "Föto's & more", "kind": "service", "parent": "server-a"}
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    assert sid == "foto-s-more"
    done = client.put(f"{BASE}/systems/{sid}", json={"name": "Photos", "parent": None})
    assert done.status_code == 200, done.text
    found = world.service.require_registry().systems[sid]
    assert (found.name, found.kind, found.parent) == ("Photos", "service", None)
    assert client.delete(f"{BASE}/systems/{sid}").status_code == 200
    assert sid not in world.service.require_registry().systems


def test_a_system_in_use_or_in_a_loop_is_refused(world: World, client: TestClient) -> None:
    assert code(client.delete(f"{BASE}/systems/web-app")) == "has_checks"
    assert client.delete(f"{BASE}/checks/server-a.dns").status_code == 200
    assert code(client.delete(f"{BASE}/systems/server-a")) == "has_systems"
    loop = client.put(f"{BASE}/systems/server-a", json={"parent": "web-app"})
    assert (loop.status_code, code(loop)) == (422, "invalid")
    bad = client.post(f"{BASE}/systems", json={"name": "A", "kind": "planet"})
    assert (bad.status_code, code(bad)) == (422, "invalid")


# -- the list for the editor -------------------------------------------------------------


def test_the_list_shows_keys_only_to_who_may_change_them(world: World, client: TestClient) -> None:
    whole = "https://me:made-up@app.example.test/h?key=made-up"
    client.put(f"{BASE}/checks/web-app.http", json={"settings": {"url": whole}})
    seen = client.get(f"{BASE}/checks").json()
    found = {c["id"]: c for c in seen["checks"]}["web-app.http"]
    assert found["settings"]["url"] == whole
    assert seen["can_manage"] is True
    tls = {t["type"]: t for t in seen["types"]}["tls"]
    assert {f["name"] for f in tls["fields"]} >= {"host", "port", "warn_days"}
    reader = bearer(world.core, person(world.core, READ))
    answer = TestClient(create_app(world.core)).get(f"{BASE}/checks", headers=reader)
    assert answer.status_code == 200
    assert "made-up" not in answer.text
    assert answer.json()["can_manage"] is False


# -- first steps -------------------------------------------------------------------------


def test_while_the_file_decides_nothing_can_be_edited(tmp_path: Path) -> None:
    world = World(tmp_path)
    try:
        client = signed_in(world.core, person(world.core, MANAGE))
        refused = client.post(f"{BASE}/systems", json={"name": "A", "kind": "service"})
        assert (refused.status_code, code(refused)) == (409, "import_first")
    finally:
        world.core.store.close()


def test_without_a_file_the_first_system_starts_the_list(tmp_path: Path) -> None:
    world = World(tmp_path, registry=None)
    try:
        client = signed_in(world.core, person(world.core, MANAGE))
        made = client.post(f"{BASE}/systems", json={"name": "A", "kind": "service"})
        assert made.status_code == 201, made.text
        assert world.service.registry_source() == "database"
    finally:
        world.core.store.close()


# -- trying a check ----------------------------------------------------------------------


def test_try_a_check_without_storing_anything(world: World, client: TestClient) -> None:
    body = {"type": "http", "settings": {"url": "https://new.example.test"}}
    done = client.post(f"{BASE}/checks/test", json=body)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "failed"
    assert done.json()["summary"] == {"en": "Said", "nl": "Gezegd"}
    assert world.service.require_registry().checks.keys() == {
        "web-app.http",
        "server-a.dns",
        "web-app.backup",
    }
    with world.core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM monitoring_observation").fetchone()[0] == 0
    assert code(client.post(f"{BASE}/checks/test", json={"type": "push"})) == "not_measured"


def test_without_the_right_the_network_is_never_touched(world: World) -> None:
    client = signed_in(world.core, person(world.core, "monitoring.*"))
    body = {"type": "http", "settings": {"url": "https://new.example.test"}}
    assert client.post(f"{BASE}/checks/test", json=body).status_code == 403
    assert world.measured == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/systems", {"name": "A", "kind": "service"}),
        ("PUT", "/systems/web-app", {"name": "A"}),
        ("DELETE", "/systems/web-app", None),
        ("POST", "/checks", {"system": "web-app", "type": "push"}),
        ("PUT", "/checks/web-app.http", {"severity": 3}),
        ("DELETE", "/checks/web-app.http", None),
        ("PUT", "/checks/web-app.http/pause", {"until": None}),
        ("POST", "/checks/test", {"type": "http", "settings": {"url": "https://a.example.test"}}),
    ],
)
def test_every_change_needs_the_exact_right_and_an_own_session(
    world: World, method: str, path: str, body: Any
) -> None:
    before = world.service.require_registry()
    broad = signed_in(world.core, person(world.core, "monitoring.*"))
    assert broad.request(method, BASE + path, json=body).status_code == 403
    holder = bearer(world.core, person(world.core, MANAGE))
    plain = TestClient(create_app(world.core))
    assert plain.request(method, BASE + path, json=body, headers=holder).status_code == 403
    assert world.service.require_registry() == before
    assert world.measured == []


# -- pausing -----------------------------------------------------------------------------


def pause(client: TestClient, world: World, check_id: str, **ahead: float) -> Any:
    until = (world.now + timedelta(**ahead)).isoformat()
    return client.put(f"{BASE}/checks/{check_id}/pause", json={"until": until})


def test_a_paused_check_is_not_measured_and_opens_nothing(world: World, client: TestClient) -> None:
    assert pause(client, world, "web-app.http", hours=1).status_code == 200
    world.run(3)
    assert "web-app.http" not in world.measured
    report = client.get(f"{BASE}/status").json()
    assert [i["check"] for i in report["incidents"]] == ["server-a.dns"]
    entry = next(
        c
        for n in report["tree"]
        for k in n["children"]
        for c in k["checks"]
        if c["id"] == "web-app.http"
    )
    assert entry["paused_until"] is not None
    assert sum(report["counts"].values()) == 2  # a paused check is not counted
    world.now += timedelta(hours=1)
    world.run()
    assert "web-app.http" in world.measured  # it goes on by itself
    entry = client.get(f"{BASE}/checks").json()["checks"][0]
    assert entry["paused_until"] is None


def test_a_report_during_a_pause_is_kept_but_opens_nothing(
    world: World, client: TestClient
) -> None:
    pause(client, world, "web-app.backup", hours=6)
    for _ in range(3):
        body = Observation("web-app", "script", world.now, 600, Status.FAILED, "Bad", "Mis")
        _, outcome = world.service.record("web-app.backup", body.to_dict())
        assert outcome.events == []
        world.now += timedelta(hours=1)
    assert world.service.incidents("open") == []
    assert world.service.ledger.latest("web-app.backup") is not None


def test_ending_a_pause_and_refusing_a_strange_one(world: World, client: TestClient) -> None:
    pause(client, world, "web-app.http", hours=1)
    ended = client.put(f"{BASE}/checks/web-app.http/pause", json={"until": None})
    assert ended.status_code == 200
    world.run()
    assert "web-app.http" in world.measured
    assert code(pause(client, world, "web-app.http", hours=-1)) == "out_of_range"
    assert code(pause(client, world, "web-app.http", days=400)) == "out_of_range"
    naive = client.put(f"{BASE}/checks/web-app.http/pause", json={"until": "2026-12-12T00:00"})
    assert naive.status_code == 422


def test_a_change_keeps_the_pause(world: World, client: TestClient) -> None:
    pause(client, world, "web-app.http", hours=1)
    client.put(f"{BASE}/checks/web-app.http", json={"severity": 3})
    assert check(world, "web-app.http").paused_until is not None


# -- agents ------------------------------------------------------------------------------


def test_an_agent_edits_through_the_tools_with_its_own_right(world: World) -> None:
    core = world.core
    agent = core.identities.add("helper", Kind.AGENT)
    tools = {t.name: t for t in web.tools(core, world.settings)}
    save = {"system": "web-app", "type": "push"}
    with pytest.raises(Exception, match="not allowed"):
        tools["monitoring_check_save"].handler(agent, save)
    for pattern in (MANAGE, READ):
        core.permissions.grant(agent, by=agent, bootstrap=True, pattern=pattern)
    assert tools["monitoring_check_save"].handler(agent, save)["id"] == "web-app.push"
    changed = {"id": "web-app.push", "severity": 1}
    assert tools["monitoring_check_save"].handler(agent, changed)["severity"] == 1
    assert tools["monitoring_check_remove"].handler(agent, {"id": "web-app.push"}) == {
        "removed": "web-app.push"
    }
    keeper = person(core, MANAGE)
    with pytest.raises(Exception, match="browser"):
        tools["monitoring_check_save"].handler(keeper, save)


# -- on the server -----------------------------------------------------------------------


def test_every_type_that_can_be_added_here_names_its_fields() -> None:
    for name, kind in PULL.items():
        assert kind.fields, name


def test_a_type_without_fields_cannot_be_added_here(world: World, client: TestClient) -> None:
    world.settings.pull["later"] = PullType(world.measure, lambda c: None)  # type: ignore[index]
    refused = client.post(f"{BASE}/checks", json={"system": "web-app", "type": "later"})
    assert code(refused) == "server_only"
    locked = Field("host", "text", required=True, server_only=True)
    world.settings.pull["later"] = PullType(  # type: ignore[index]
        world.measure, lambda c: None, (locked,)
    )
    refused = client.post(f"{BASE}/checks", json={"system": "web-app", "type": "later"})
    assert code(refused) == "server_only"


def test_the_operator_merges_a_file_into_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The way to set what only the server may set, once the file no longer counts."""
    monkeypatch.delenv("MVD_MONITORING_REGISTRY", raising=False)
    world = World(tmp_path)
    world.service.import_registry("operator:cli")
    world.core.store.close()
    extra = tmp_path / "extra.toml"
    extra.write_text(
        '[[system]]\nid = "web-app"\nkind = "service"\nname = "Renamed"\nparent = "server-a"\n'
        '[[check]]\nid = "web-app.domain"\nsystem = "web-app"\ntype = "domain"\n'
        'name = "example.test"\nrdap_base = "https://rdap.example.test"\n',
        encoding="utf-8",
    )
    merge = ["monitoring", "merge", str(extra), "--data", str(tmp_path / "data")]
    assert cli.main(merge, EN) == cli.EXIT_OK
    assert "web-app.domain" in capsys.readouterr().out
    assert cli.main([*merge, "--apply"], EN) == cli.EXIT_OK
    again = World(tmp_path)
    try:
        found = Catalog(again.core.store).read()
        assert found is not None
        assert len(found.checks) == 4
        assert found.checks["web-app.domain"].settings["rdap_base"] == "https://rdap.example.test"
        assert found.systems["web-app"].name == "Renamed"
    finally:
        again.core.store.close()
    extra.write_text(
        extra.read_text(encoding="utf-8")
        .replace('"domain"\n', '"push"\n')
        .replace("rdap_base", "other"),
        encoding="utf-8",
    )
    assert cli.main([*merge, "--apply"], EN) == cli.EXIT_PROBLEMS  # a type never changes


# -- from the review -----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["page", "merge"])
def test_a_server_that_does_not_know_the_file_cannot_end_its_checks(
    tmp_path: Path, how: str
) -> None:
    timer = World(tmp_path)
    timer.run()
    # The web server or a shell without the registry file of the scheduled run.
    other = replace(timer.settings, registry=None)
    service = Service(timer.core, other)
    small = tmp_path / "small.toml"
    small.write_text('[[system]]\nid = "x"\nkind = "service"\nname = "X"\n', encoding="utf-8")
    calls: dict[str, Callable[[], object]] = {
        "merge": lambda: service.merge_file(small, "operator:cli", apply=True),
        "page": lambda: service.editor().add_system(
            name="X", kind="service", parent=None, by="x", at=timer.now
        ),
    }
    with pytest.raises(EditError) as refused:
        calls[how]()
    assert refused.value.code == "file_elsewhere"
    assert len(timer.service.require_registry().checks) == 3
    timer.core.store.close()


SECRET = "https://user:pw@app.example.test/hook/TOKEN123?key=abc"


def url_in(listing: Any) -> str:
    return str(next(c for c in listing["checks"] if c["id"] == "web-app.http")["settings"]["url"])


def test_the_tools_give_one_check(world: World) -> None:
    tools = {t.name: t for t in web.tools(world.core, world.settings)}
    agent = world.core.identities.add("helper", Kind.AGENT)
    world.core.permissions.grant(agent, by=agent, bootstrap=True, pattern="monitoring.*")
    one = tools["monitoring_checks"].handler(agent, {"check": "web-app.http"})
    assert one["check"]["id"] == "web-app.http"
    assert [k["type"] for k in one["types"]] == [one["check"]["type"]]
    now = tools["monitoring_status"].handler(agent, {"check": "web-app.http"})
    assert (now["id"], "tree" in now) == ("web-app.http", False)
    for name in ("monitoring_checks", "monitoring_status"):
        for wrong in ("nothing.here", "No Id", 3):
            with pytest.raises(ToolError):
                tools[name].handler(agent, {"check": wrong})


def test_whole_addresses_only_for_who_may_change_them_now(world: World, client: TestClient) -> None:
    core = world.core
    done = client.put(f"{BASE}/checks/web-app.http", json={"settings": {"url": SECRET}})
    assert done.status_code == 200
    assert url_in(client.get(f"{BASE}/checks").json()) == SECRET
    tools = {t.name: t for t in web.tools(core, world.settings)}
    agent = core.identities.add("helper", Kind.AGENT)
    core.permissions.grant(agent, by=agent, bootstrap=True, pattern=READ)
    hidden = "https://app.example.test/removed"
    assert url_in(tools["monitoring_checks"].handler(agent, {})) == hidden
    core.permissions.grant(agent, by=agent, bootstrap=True, pattern=MANAGE, mode=Mode.APPROVE)
    assert url_in(tools["monitoring_checks"].handler(agent, {})) == hidden
    # A person with a bearer token, and one whose sign-in is too long ago.
    token = bearer(core, person(core, MANAGE, READ))
    by_token = TestClient(create_app(core)).get(f"{BASE}/checks", headers=token).json()
    assert url_in(by_token) == hidden
    # A session made from that token is no better than the token.
    weak = signed_in(core, person(core, MANAGE, READ), strong=False)
    assert url_in(weak.get(f"{BASE}/checks").json()) == hidden
    refused = weak.put(f"{BASE}/checks/web-app.http", json={"severity": 3})
    assert (refused.status_code, code(refused)) == (403, "sign_in_again")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = '2026-01-01T00:00:00+00:00'")
    old = client.get(f"{BASE}/checks").json()
    assert (url_in(old), old["can_manage"], old["sign_in_again"]) == (hidden, True, True)
    refused = client.put(f"{BASE}/checks/web-app.http", json={"severity": 3})
    assert (refused.status_code, code(refused)) == (403, "sign_in_again")


def test_an_address_sent_back_as_shown_stays_as_it_is(world: World, client: TestClient) -> None:
    url = f"{BASE}/checks/web-app.http"
    client.put(url, json={"settings": {"url": SECRET}})
    client.put(url, json={"settings": {"url": "https://app.example.test/removed", "slow_ms": 9}})
    assert check(world, "web-app.http").settings == {"url": SECRET, "slow_ms": 9}


def test_the_audit_says_which_check_and_which_host(world: World, client: TestClient) -> None:
    body = {"type": "http", "settings": {"url": SECRET}}
    client.post(f"{BASE}/checks/test", json=body)
    client.post(f"{BASE}/checks", json={"system": "web-app", **body})
    client.post(f"{BASE}/systems", json={"name": "Zed", "kind": "service"})
    tried, added, system = [e.target for e in world.core.audit.entries()[-3:]]
    assert "try check" in tried
    assert "target=app.example.test" in tried
    assert "check:web-app.http-2 type=http target=app.example.test" in added
    assert "system:zed" in system
    assert "TOKEN123" not in tried + added


def test_only_a_few_checks_are_tried_at_a_time(world: World, client: TestClient) -> None:
    waits: list[Any] = []
    answers: list[int] = []
    body = {
        "type": "http",
        "settings": {"url": "https://a.example.test", "timeout_seconds": 60},
    }

    def nested(found: Any, now: Any) -> Observation:
        # Each try starts the next while it runs itself.
        waits.append(found.settings["timeout_seconds"])
        answers.append(client.post(f"{BASE}/checks/test", json=body).status_code)
        return Observation("test", "monitoring.test", now, 60, Status.HEALTHY, "x", "x")

    world.settings.pull["http"] = replace(PULL["http"], run=nested)  # type: ignore[index]
    assert client.post(f"{BASE}/checks/test", json=body).status_code == 200
    assert answers == [429, 200, 200]
    assert waits == [30, 30, 30]
    world.settings.pull["http"] = replace(  # type: ignore[index]
        PULL["http"], run=lambda c, now: world.measure(c, now)
    )
    assert client.post(f"{BASE}/checks/test", json=body).status_code == 200


def test_a_new_check_never_gets_the_readings_of_a_removed_one(
    world: World, client: TestClient
) -> None:
    world.status = Status.HEALTHY
    world.run()
    assert client.delete(f"{BASE}/checks/web-app.http").status_code == 200
    body = {"system": "web-app", "type": "http", "settings": {"url": "https://b.example.test"}}
    assert client.post(f"{BASE}/checks", json=body).json()["id"] == "web-app.http-2"


def test_a_changed_check_is_measured_at_the_next_pass(world: World, client: TestClient) -> None:
    world.status = Status.HEALTHY
    world.run()
    url = f"{BASE}/checks/web-app.http"
    client.put(url, json={"interval_seconds": 86400, "severity": 1})
    latest = world.service.ledger.latest("web-app.http")
    assert latest is not None
    assert latest.status is Status.HEALTHY
    client.put(url, json={"settings": {"url": "https://b.example.test"}})
    latest = world.service.ledger.latest("web-app.http")
    assert latest is not None
    assert latest.status is Status.UNKNOWN
    world.measured.clear()
    world.now += timedelta(seconds=60)
    world.run()
    assert "web-app.http" in world.measured
    latest = world.service.ledger.latest("web-app.http")
    assert latest is not None
    assert latest.status is Status.HEALTHY


def test_a_notice_of_a_removed_check_still_goes_out(world: World, client: TestClient) -> None:
    world.run(3)
    ledger = world.service.ledger
    incident = ledger.open_incidents()[0]
    notice = Notice(
        1, "gone", incident.id, "recovered", 2, Status.HEALTHY, "Fine", "Goed", world.now
    )
    registry = Registry({}, {})
    outcome = world.service._outcome(registry, notice)
    assert outcome is not None
    assert outcome.check.system == incident.system_id
    mail = build([outcome], registry, world.now, Policy(), None, "en")
    assert mail is not None
    assert "Fine" in str(mail.items)


def test_a_merge_fails_in_the_dry_run_as_it_would_for_real(world: World, tmp_path: Path) -> None:
    head = '[[check]]\nid = "web-app.http"\nsystem = "web-app"\ntype = "http"\n'
    file = tmp_path / "merge.toml"
    file.write_text(head + 'url = "https://a.example.test"\nwhen = 2026-01-01\n', "utf-8")
    with pytest.raises(ValueError, match="setting"):
        world.service.merge_file(file, "op", apply=False)
    system = '[[system]]\nid = "a"\nkind = "service"\nname = "A"\n'
    file.write_text(system + system, "utf-8")
    with pytest.raises(EditError, match="twice"):
        world.service.merge_file(file, "op", apply=False)
    before = check(world, "web-app.http")
    file.write_text(head + 'url = "https://a.example.test"\n', "utf-8")
    world.service.merge_file(file, "op", apply=True)
    after = check(world, "web-app.http")
    assert (after.interval_seconds, after.severity) == (before.interval_seconds, before.severity)
    assert after.settings == {"url": "https://a.example.test"}


def test_names_and_numbers_as_meant(world: World, client: TestClient) -> None:
    url = f"{BASE}/systems/web-app"
    assert client.put(url, json={"name": "  Shop  "}).json()["name"] == "Shop"
    assert client.put(url, json={"name": "  "}).status_code == 422
    assert client.put(f"{BASE}/checks/web-app.http", json={"severity": True}).status_code == 422
    odd = client.put(
        f"{BASE}/checks/web-app.http",
        content='{"settings": {"url": "https://a.example.test", "contains": "\\ud800"}}',
        headers={"Content-Type": "application/json"},
    )
    assert (odd.status_code, code(odd)) == (422, "wrong_kind")


def test_a_change_of_settings_leaves_no_trace_in_the_history(
    world: World, client: TestClient
) -> None:
    world.status = Status.HEALTHY
    world.run(2)
    for host in ("b", "c"):
        settings = {"url": f"https://{host}.example.test"}
        client.put(f"{BASE}/checks/web-app.http", json={"settings": settings})
    world.run()
    found = world.service.history("web-app")
    days = world.service.ledger.daily(["web-app.http"], world.now - timedelta(days=1))
    assert [*days.values()] == [{"healthy": 3}]
    assert all("Changed" not in r["summary"]["en"] for r in found["latest"])


def test_a_failure_of_the_old_address_does_not_count_for_the_new(
    world: World, client: TestClient
) -> None:
    world.run()
    assert world.service.ledger.state("web-app.http").bad_streak == 1
    settings = {"url": "https://b.example.test"}
    client.put(f"{BASE}/checks/web-app.http", json={"settings": settings})
    world.run()
    assert world.service.ledger.open_incident_of("web-app.http") is None


def test_an_install_whose_file_is_gone_can_go_on_with_an_empty_one(tmp_path: Path) -> None:
    old = World(tmp_path)
    old.run()
    old.file.write_text("", encoding="utf-8")
    old.run()
    old.service.import_registry("operator:cli")
    made = old.service.editor().add_system(
        name="X", kind="service", parent=None, by="x", at=old.now
    )
    assert made.id == "x"
    old.core.store.close()


def test_a_check_of_a_machine_agent_keeps_its_machine(
    world: World, client: TestClient, tmp_path: Path
) -> None:
    file = tmp_path / "disk.toml"
    row = '[[check]]\nid = "a.disk"\nsystem = "web-app"\ntype = "disk"\nwarn_percent = 70\n'
    file.write_text(row, "utf-8")
    with pytest.raises(EditError, match="needs via"):
        world.service.merge_file(file, "op", apply=True)
    file.write_text(row + 'via = "server-a"\n', "utf-8")
    world.service.merge_file(file, "op", apply=True)
    # Another change, and one of the check itself, keep the machine.
    client.post(f"{BASE}/systems", json={"name": "Zed", "kind": "service"})
    done = client.put(f"{BASE}/checks/a.disk", json={"severity": 1})
    assert done.status_code == 200, done.text
    found = check(world, "a.disk")
    assert (found.via, found.severity, found.settings) == ("server-a", 1, {"warn_percent": 70})
    assert client.put(f"{BASE}/checks/a.disk", json={"via": "server-b"}).status_code == 422
    done = client.put(f"{BASE}/checks/a.disk", json={"settings": {"warn_percent": 60}})
    assert done.json()["settings"] == {"warn_percent": 60}
    assert done.json()["via"] == "server-a"
    until = (world.now + timedelta(hours=1)).isoformat()
    assert client.put(f"{BASE}/checks/a.disk/pause", json={"until": until}).status_code == 200
    assert check(world, "a.disk").via == "server-a"


def test_a_check_of_a_machine_that_reports_is_added_on_the_page(
    world: World, client: TestClient
) -> None:
    new: dict[str, Any] = {"system": "web-app", "type": "disk", "settings": {"path": "/srv"}}
    listed = client.get(f"{BASE}/checks").json()
    assert listed["machines"] == []
    assert not any(t.get("agent") for t in listed["types"])
    assert code(client.post(f"{BASE}/checks", json=new)) == "required"
    named = {**new, "via": "server-a"}
    assert code(client.post(f"{BASE}/checks", json=named)) == "unknown_machine"

    # The agent of a machine is there; one whose machine was removed does not count.
    world.core.identities.add("machine.server-a", Kind.AGENT)
    gone = world.core.identities.add("machine.server-b", Kind.AGENT)
    world.core.identities.set_active(gone.id, False)
    listed = client.get(f"{BASE}/checks").json()
    assert listed["machines"] == ["server-a"]
    offered = {t["type"] for t in listed["types"] if t.get("agent")}
    assert offered == set(AGENT) - {"snmp", "device"}
    made = client.post(f"{BASE}/checks", json=named)
    assert made.status_code == 201, made.text
    found = check(world, made.json()["id"])
    assert (found.type, found.via, found.settings) == ("disk", "server-a", {"path": "/srv"})

    refused = {
        "required": {**new, "type": "timers", "via": "server-a", "settings": {}},
        "wrong_kind": {
            **new,
            "type": "timers",
            "via": "server-a",
            "settings": {"timers": {"nightly.timer": "often"}},
        },
        "out_of_range": {**named, "settings": {"warn_percent": 200}},
        "invalid": {**named, "settings": {"path": "../etc"}},
        "unknown_setting": {"system": "web-app", "type": "push", "via": "server-a"},
        # Which device and which sign-in stay the choice of who runs the server (#19).
        "server_only": {
            "system": "web-app",
            "type": "snmp",
            "via": "server-a",
            "settings": {"host": "router.example.test", "credential": "network/router"},
        },
    }
    for why, body in refused.items():
        assert code(client.post(f"{BASE}/checks", json=body)) == why
    timers = {"timers": {"nightly.timer": 26, "weekly.timer": 170.5}}
    done = client.post(
        f"{BASE}/checks", json={**new, "type": "timers", "via": "server-a", "settings": timers}
    )
    assert check(world, done.json()["id"]).settings == timers
    tried = client.post(f"{BASE}/checks/test", json={"type": "disk", "settings": {}})
    assert code(tried) == "not_measured"


def test_every_offered_setting_of_an_agent_type_is_one_its_rules_know() -> None:
    """The defaults on the form are those of the rules, and each field is accepted."""
    some: dict[str, Any] = {
        "path": "/srv",
        "require": ["a.service"],
        "ignore": ["b.service"],
        "timers": {"a.timer": 26},
        "sensors": ["cpu"],
        "marker": "nightly",
        "restore_marker": "restore",
        "disks": ["sda"],
        "trusted_interfaces": ["wg0"],
        "jails": ["sshd"],
        "containers": ["app"],
        "ports": ["tcp:445"],
        "accept_off": ["SIP"],
        "away_days": 7,
    }
    for name, kind in AGENT_EDITABLE.items():
        settings = {f.name: some.get(f.name, f.default) for f in kind.fields}
        assert None not in settings.values(), name
        validate_check(Check("a", "a", name, 300, 2, settings, "server-a"))
        needed = {f.name: some[f.name] for f in kind.fields if f.required}
        validate_check(Check("a", "a", name, 300, 2, needed, "server-a"))
        rules = inspect.getdoc(AGENT[name]) or ""
        for field in kind.fields:
            # Without a default it is a setting of MVD itself, not one of these rules.
            if field.kind in ("int", "number") and field.default is not None:
                assert re.search(rf"``{field.name}``\s+\({field.default}\)", rules), field.name


def test_saving_the_defaults_that_the_form_shows_changes_nothing(
    world: World, client: TestClient
) -> None:
    before = check(world, "web-app.http").settings
    assert "expect_status" not in before
    shown = {**before, "expect_status": 200, "slow_ms": 3000}
    done = client.put(f"{BASE}/checks/web-app.http", json={"settings": shown, "severity": 1})
    assert done.status_code == 200, done.text
    assert check(world, "web-app.http").settings == before
    last = world.service.ledger.latest("web-app.http")
    assert last is None or last.source != CHANGED
    # Another value counts, and so does going back to the default from there.
    for status in (404, 200):
        changed = {**before, "expect_status": status}
        client.put(f"{BASE}/checks/web-app.http", json={"settings": changed})
        assert check(world, "web-app.http").settings["expect_status"] == status


def test_a_paused_machine_check_is_no_news_and_leaves_the_uptime_alone(
    world: World, client: TestClient, tmp_path: Path
) -> None:
    file = tmp_path / "disk.toml"
    file.write_text(
        '[[check]]\nid = "a.disk"\nsystem = "web-app"\ntype = "disk"\nvia = "server-a"\n', "utf-8"
    )
    world.service.merge_file(file, "op", apply=True)
    pause(client, world, "a.disk", hours=1)
    agents = AgentChecks(world.service)
    full = {"check": "a.disk", "status": "failed", "summary_en": "Full", "summary_nl": "Vol"}
    assert agents.record("server-a", [full]).answers == {"a.disk": "ok"}
    assert world.service.ledger.latest("a.disk") is not None
    assert not agents.news("server-a", [full])
    with world.service.core.store.reading() as conn:
        counted = conn.execute("SELECT 1 FROM monitoring_daily WHERE check_id = 'a.disk'")
        assert counted.fetchone() is None


def test_the_health_answer_of_an_own_app_can_be_switched_on_and_off(
    world: World, client: TestClient
) -> None:
    before = check(world, "web-app.http").settings
    for on in (True, False):
        body = {"settings": {**before, "health": on}}
        done = client.put(f"{BASE}/checks/web-app.http", json=body)
        assert done.status_code == 200, done.text
        assert check(world, "web-app.http").settings.get("health", False) is on
    wrong = client.put(f"{BASE}/checks/web-app.http", json={"settings": {**before, "health": "x"}})
    assert code(wrong) == "wrong_kind"


def test_a_merge_names_what_would_be_measured_twice(world: World, tmp_path: Path) -> None:
    whole = check(world, "web-app.http").settings["url"]
    row = '[[check]]\nid = "{}"\nsystem = "web-app"\ntype = "{}"\n{}\n'
    file = tmp_path / "more.toml"
    file.write_text(
        row.format("again", "http", f'url = "{whole.replace("app.", "APP.")}"\nhealth = true')
        + row.format("other", "http", 'url = "https://other.example.test/"')
        + row.format("other.site", "site", 'url = "https://other.example.test/"')
        + row.format("tls", "tls", 'host = "other.example.test"')
        + row.format("tls.two", "tls", 'host = "other.example.test"\nport = 443')
        + row.format("port", "tcp", 'host = "other.example.test"\nport = 22')
        + row.format("port.two", "tcp", 'host = "other.example.test"\nport = 445')
        + row.format("disk", "disk", 'via = "server-a"')
        + row.format("disk.two", "disk", 'via = "server-a"\npath = "/"')
        + row.format("disk.data", "disk", 'via = "server-a"\npath = "/data"'),
        "utf-8",
    )
    twins = [("again", "web-app.http"), ("tls.two", "tls"), ("disk.two", "disk")]
    assert world.service.merge_file(file, "op", apply=False).twins == twins
    assert world.service.merge_file(file, "op", apply=True).twins == twins  # said, not refused
    # Once it is there it is no news: the same file again adds nothing.
    assert world.service.merge_file(file, "op", apply=True) == Merge([], [], [])


def test_the_command_says_what_would_be_measured_twice(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = check(world, "web-app.http").settings["url"]
    file = tmp_path / "more.toml"
    file.write_text(
        f'[[check]]\nid = "again"\nsystem = "web-app"\ntype = "http"\nurl = "{url}"\n', "utf-8"
    )
    assert cli.main(["monitoring", "merge", str(file), "--data", str(tmp_path / "data")], EN) == 0
    said = capsys.readouterr().out
    assert "again measures the same as web-app.http" in said
    assert url not in said


def test_twins_look_at_the_list_as_it_becomes(world: World, tmp_path: Path) -> None:
    old = check(world, "web-app.http").settings["url"]
    row = '[[check]]\nid = "{}"\nsystem = "web-app"\ntype = "{}"\n{}\n'
    file = tmp_path / "more.toml"
    file.write_text(
        # The existing check moves: its old address is free, its new one is taken.
        row.format("web-app.http", "http", 'url = "https://moved.example.test/"')
        + row.format("new", "http", f'url = "{old}"')
        + row.format("new.two", "http", 'url = "https://moved.example.test:443"')
        # Another question to the same address, other services on the same machine.
        + row.format("ask", "http", 'url = "https://other.example.test/up?part=db"')
        + row.format("ask.two", "http", 'url = "https://other.example.test/up?part=cache"')
        + row.format("units", "units", 'via = "server-a"\nrequire = ["a.service"]')
        + row.format("units.two", "units", 'via = "server-a"\nrequire = ["b.service"]')
        # A push check may hold anything.
        + row.format("odd", "push", 'host = "a"\nport = [1, 2]')
        + row.format("odd.two", "push", 'host = "a"\nport = [1, 2]'),
        "utf-8",
    )
    assert world.service.merge_file(file, "op", apply=True).twins == [("new.two", "web-app.http")]


def test_addresses_that_can_exist() -> None:
    for host in (
        "localhost",
        "a.example.test.",
        "münchen.example",
        "mu\u0308nchen.example",
        "भारत.भारत",
        "192.0.2.1",
        "[2001:db8::1]",
    ):
        assert _reachable("host", host), host
    for url in ("https://[2001:db8::1]:8443/x", "http://a_b.example.test/?q=1#x"):
        assert _reachable("url", url), url
    for url in ("https://", "https://a.example.test:port", "https://-a.example.test"):
        assert not _reachable("url", url), url
    assert _reachable("contains", "any words at all")
