"""Routes per machine (ADR 0006 step 3): the import file, preview and apply with a revision
check, rollback, the agent's result and the pause after a failure. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong, strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import model
from mvd.system.errors import RouteError
from mvd.system.machine_routes import render_caddyfile

BASE = "/api/system"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core))
    core.store.close()


def person(core: Core, name: str, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def operator(core: Core, *extra: dict[str, str]) -> dict[str, str]:
    return person(
        core,
        f"op-{len(core.identities.all())}",
        {"role": "system-operator"},
        {"pattern": "system.machine.manage"},
        *extra,
    )


def machine(core: Core, client: TestClient, name: str = "server-a") -> dict[str, str]:
    """Make and enrol a machine; the agent's headers."""
    made = client.post(f"{BASE}/machines", json={"name": name}, headers=operator(core))
    assert made.status_code == 201, made.text
    answer = client.post(
        f"{BASE}/agent/enrol", json={"machine": name, "code": made.json()["code"], "version": "0.1"}
    )
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['token']}"}


def route(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"domain": "app.example.test", "path": "/", "port": 8080}
    body["access"] = model.LOCAL_HTTPS
    body.update(overrides)
    return body


def change(
    client: TestClient,
    who: dict[str, str],
    body: dict[str, Any],
    name: str = "server-a",
    **extra: Any,
) -> Any:
    seen = client.post(f"{BASE}/machines/{name}/routes/preview", json=body, headers=who)
    assert seen.status_code == 200, seen.text
    return client.post(
        f"{BASE}/machines/{name}/routes/apply",
        json={**body, "plan_id": seen.json()["plan_id"], **extra},
        headers=who,
    )


def save(revision: int, **fields: Any) -> dict[str, Any]:
    return {"action": "save_route", "route": route(**fields), "revision": revision}


def r(rid: str, **fields: Any) -> model.Route:
    values = {"domain": "app.example.test", "path": "/", "port": 8080, "transport": "http"}
    values["access"] = model.LOCAL_HTTPS
    values.update(fields)
    return model.parse_route(values, rid.ljust(32, "0"))


def test_the_file_has_one_block_per_address_and_longest_path_first() -> None:
    text = render_caddyfile(
        (
            r("a", path="/api", port=8081),
            r("b", path="/", port=8080, transport="https"),
            r("c", domain="plain.example.test", access=model.LOCAL_HTTP, path="/x", port=9000),
        ),
        4,
    )
    assert text.startswith("# Managed by MVD: changes here are overwritten. Revision 4.\n")
    local = "\t@mvd_outside not remote_ip 127.0.0.0/8 ::1\n\thandle @mvd_outside {\n\t\tabort\n"
    assert f"app.example.test {{\n{local}\t}}\n\ttls internal\n" in text
    # One matcher token per handle; the longest path comes first.
    assert "\t@mvd1 path /api /api/*\n\thandle @mvd1 {\n" in text
    assert text.index("handle @mvd1") < text.index("reverse_proxy https://127.0.0.1:8080")
    # A local HTTP address is plain HTTP on loopback; without "/" anything else is a 404.
    assert f"http://plain.example.test {{\n{local}\t}}\n\t@mvd2 path /x /x/*\n" in text
    assert text.count("respond 404") == 1


def test_a_public_route_gets_no_internal_certificate_and_serve_routes_are_refused() -> None:
    text = render_caddyfile((r("a", domain="www.example.nl", access=model.PUBLIC),), 1)
    assert "www.example.nl {\n\thandle {" in text
    assert "tls internal" not in text
    assert "remote_ip" not in text
    with pytest.raises(RouteError) as looped:
        render_caddyfile((r("c", access=model.LOCAL_HTTP, port=80),), 1)
    assert looped.value.code == "port_reserved"
    with pytest.raises(RouteError) as caught:
        render_caddyfile((r("b", access=model.TAILNET, edge_port=8443),), 1)
    assert caught.value.code == "access_machine"


def test_preview_then_apply_stores_the_file_the_agent_gets(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    seen = client.post(f"{BASE}/machines/server-a/routes/preview", json=save(0), headers=who)
    assert seen.status_code == 200, seen.text
    plan = seen.json()
    assert plan["next_revision"] == 1
    assert plan["public"] is False
    assert "app.example.test" in plan["diff"]
    done = client.post(
        f"{BASE}/machines/server-a/routes/apply",
        json={**save(0), "plan_id": plan["plan_id"]},
        headers=who,
    )
    assert done.status_code == 200, done.text
    assert done.json()["revision"] == 1
    desired = client.get(f"{BASE}/agent/desired", headers=agent).json()
    assert desired["revision"] == 1
    assert desired["file"] == plan["file"]
    shown = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()
    assert shown["revision"] == 1
    assert shown["applied_revision"] is None
    assert shown["rollback_available"] is True
    assert core.audit.entries()[-1].action == "system.route.apply"


def test_a_stale_revision_or_a_changed_plan_is_refused(world: tuple[Core, TestClient]) -> None:
    core, client = world
    machine(core, client)
    who = operator(core)
    assert change(client, who, save(0)).status_code == 200
    stale = client.post(f"{BASE}/machines/server-a/routes/preview", json=save(0), headers=who)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale"
    other = client.post(
        f"{BASE}/machines/server-a/routes/apply",
        json={**save(1, path="/b"), "plan_id": "0" * 64},
        headers=who,
    )
    assert other.json()["detail"]["code"] == "plan_changed"


def test_the_agent_reports_and_a_failure_pauses_the_machine(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    ok = client.post(f"{BASE}/agent/applied", json={"revision": 1, "ok": True}, headers=agent)
    assert ok.status_code == 200, ok.text
    assert (
        client.get(f"{BASE}/machines/server-a/routes", headers=who).json()["applied_revision"] == 1
    )
    change(client, who, save(1, path="/b", port=8082))
    failed = client.post(
        f"{BASE}/agent/applied",
        json={"revision": 2, "ok": False, "code": "caddy_invalid"},
        headers=agent,
    )
    assert failed.status_code == 200
    shown = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()
    assert shown == {**shown, "paused": True, "last_error": "caddy_invalid", "applied_revision": 1}
    blocked = change(client, who, save(2, path="/c", port=8083))
    assert blocked.json()["detail"]["code"] == "machine_paused"
    resumed = client.post(f"{BASE}/machines/server-a/routes/resume", headers=who)
    assert resumed.status_code == 200
    assert change(client, who, save(2, path="/c", port=8083)).status_code == 200


def test_the_agent_cannot_claim_a_future_revision_or_step_back(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    change(client, who, save(1, path="/b", port=8082))
    future = client.post(f"{BASE}/agent/applied", json={"revision": 3, "ok": True}, headers=agent)
    assert future.json()["detail"]["code"] == "applied_invalid"
    client.post(f"{BASE}/agent/applied", json={"revision": 2, "ok": True}, headers=agent)
    client.post(f"{BASE}/agent/applied", json={"revision": 1, "ok": True}, headers=agent)
    late = {"revision": 1, "ok": False, "code": "caddy_invalid"}
    client.post(f"{BASE}/agent/applied", json=late, headers=agent)
    shown = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()
    assert shown["applied_revision"] == 2
    assert shown["paused"] is False
    # The agent may not change routes itself, nor answer for another machine's routes.
    own = client.post(f"{BASE}/machines/server-a/routes/preview", json=save(2), headers=agent)
    assert own.status_code == 403
    # Nor probe another machine's state through apply: refused before anything is read.
    for name in ("server-a", "server-z"):
        probe = {"action": "rollback", "revision": 9, "plan_id": "0" * 64}
        refused = client.post(f"{BASE}/machines/{name}/routes/apply", json=probe, headers=agent)
        assert refused.status_code == 403
    machine(core, client, "server-b")
    assert client.get(f"{BASE}/machines/server-b/routes", headers=agent).status_code == 403


def test_rollback_goes_back_one_step_and_back_again(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    back = change(client, who, {"action": "rollback", "revision": 1})
    assert back.status_code == 200, back.text
    assert core.audit.entries()[-1].action == "system.route.rollback"
    desired = client.get(f"{BASE}/agent/desired", headers=agent).json()
    assert desired["revision"] == 2
    assert desired["routes"] == []
    again = change(client, who, {"action": "rollback", "revision": 2})
    assert again.status_code == 200
    assert len(client.get(f"{BASE}/agent/desired", headers=agent).json()["routes"]) == 1


def test_a_public_route_needs_acknowledgement_and_the_publish_grant(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    machine(core, client)
    public = save(0, domain="www.example.nl", access=model.PUBLIC)
    who = operator(core)
    asked = change(client, who, public)
    assert asked.json()["detail"]["code"] == "acknowledge_public"
    refused = change(client, who, public, acknowledge_public=True)
    assert refused.status_code == 403
    allowed = operator(core, {"pattern": "system.route.publish"})
    done = change(client, allowed, public, acknowledge_public=True)
    assert done.status_code == 200, done.text
    assert done.json()["public"] is True


def test_tailscale_serve_access_is_not_offered_on_a_machine(world: tuple[Core, TestClient]) -> None:
    core, client = world
    machine(core, client)
    body = save(0, access=model.TAILNET, edge_port=8443)
    seen = client.post(
        f"{BASE}/machines/server-a/routes/preview", json=body, headers=operator(core)
    )
    assert seen.json()["detail"]["code"] == "access_machine"


def test_removing_a_machine_removes_its_routes(world: tuple[Core, TestClient]) -> None:
    core, client = world
    machine(core, client)
    who = operator(core)
    change(client, who, save(0))
    gone = client.delete(f"{BASE}/machines/server-a", headers=who)
    assert gone.status_code in (200, 204), gone.text
    with core.store.reading() as conn:
        left = conn.execute("SELECT COUNT(*) FROM system_machine_route").fetchone()[0]
    assert left == 0


def test_one_approval_covers_a_public_change_with_both_actions_in_approve(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent_headers = machine(core, client)
    admin = core.identities.add("admin-m", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="system.route.publish")
    agent = core.identities.add("agent-m", Kind.AGENT)
    core.permissions.grant(agent, by=admin, role="system-viewer")
    core.permissions.grant(agent, by=admin, pattern="system.route.preview")
    for action in ("apply", "publish"):
        core.permissions.grant(agent, by=admin, pattern=f"system.route.{action}", mode="approve")
    auth = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
    public = save(0, domain="www.example.nl", access=model.PUBLIC)
    plan = client.post(f"{BASE}/machines/server-a/routes/preview", json=public, headers=auth)
    body = {**public, "plan_id": plan.json()["plan_id"], "acknowledge_public": True}
    asked = client.post(f"{BASE}/machines/server-a/routes/apply", json=body, headers=auth)
    assert asked.status_code == 202, asked.text
    approval = asked.json()["detail"]["approval"]
    assert asked.json()["detail"]["action"] == "system.route.publish"
    browser = TestClient(client.app, base_url="https://testserver")
    origin = {"Origin": "https://testserver"}
    token = core.identities.issue_token(admin.id, "t")[1]
    assert (
        browser.post("/api/core/session", json={"token": token}, headers=origin).status_code == 200
    )
    make_strong(core, browser)
    decided = browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers=origin
    )
    assert decided.status_code == 200, decided.text
    done = client.post(
        f"{BASE}/machines/server-a/routes/apply",
        json=body,
        headers={**auth, "MVD-Approval": approval},
    )
    assert done.status_code == 200, done.text
    assert client.get(f"{BASE}/agent/desired", headers=agent_headers).json()["revision"] == 1


def test_a_tailnet_route_admits_only_tailscale_clients_and_brings_no_certificate() -> None:
    text = render_caddyfile(
        (r("a", domain="home.example.nl", access=model.TAILNET_HTTPS, path="/", port=8123),), 2
    )
    guard = (
        "\t@mvd_outside not remote_ip 100.64.0.0/10 fd7a:115c:a1e0::/48 127.0.0.0/8 ::1\n"
        "\thandle @mvd_outside {\n\t\tabort\n\t}\n"
    )
    assert f"home.example.nl {{\n{guard}\thandle {{\n" in text
    # The certificate is the machine Caddy's own business (a wildcard or DNS challenge).
    assert "tls" not in text.replace("# Managed", "")
    assert "http://home.example.nl" not in text


def test_one_name_has_one_kind_of_https_site() -> None:
    for other in (model.LOCAL_HTTPS, model.PUBLIC):
        with pytest.raises(RouteError) as caught:
            render_caddyfile(
                (
                    r("a", domain="www.example.nl", access=model.TAILNET_HTTPS),
                    r("b", domain="www.example.nl", access=other, path="/x"),
                ),
                1,
            )
        assert caught.value.code == "tls_conflict"
    # Plain local HTTP on the same name is another site and stays allowed.
    render_caddyfile(
        (
            r("a", domain="www.example.nl", access=model.TAILNET_HTTPS),
            r("b", domain="www.example.nl", access=model.LOCAL_HTTP),
        ),
        1,
    )


def test_the_built_in_runtime_refuses_tailnet_routes_through_caddy() -> None:
    with pytest.raises(RouteError) as caught:
        model.render_caddy((r("a", access=model.TAILNET_HTTPS),), 18421)
    assert caught.value.code == "access_runtime"


def test_a_tailnet_route_is_previewed_and_applied_without_publish(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    machine(core, client)
    who = operator(core)
    body = save(0, domain="home.example.nl", access=model.TAILNET_HTTPS)
    seen = client.post(f"{BASE}/machines/server-a/routes/preview", json=body, headers=who)
    assert seen.status_code == 200, seen.text
    assert seen.json()["public"] is False
    assert "100.64.0.0/10" in seen.json()["file"]
    done = client.post(
        f"{BASE}/machines/server-a/routes/apply",
        json={**body, "plan_id": seen.json()["plan_id"]},
        headers=who,
    )
    assert done.status_code == 200, done.text
    routes = client.get(f"{BASE}/machines/server-a/routes", headers=who).json()["routes"]
    assert routes[0]["tls"] == "machine"
    assert routes[0]["public"] is False
