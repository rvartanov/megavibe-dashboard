"""The system domain through the assembled app: permissions (above all the risky publish
action), audit, preview and apply, rollback, failures and health. The Caddy runtime and Tailscale
are fakes; synthetic data only."""

from __future__ import annotations

import fcntl
import os
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_tailscale import TailscaleStub, entry
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.audit import Entry
from mvd.core.context import Core
from mvd.core.domain import Status
from mvd.core.identity import Kind
from mvd.core.paths import ensure_private_dir, ensure_private_file
from mvd.system import model
from mvd.system.errors import RuntimeFailure
from mvd.system.model import Change, State
from mvd.system.runtime import Certificate
from mvd.system.service import LOCK_FILE, Service, Settings
from mvd.system.store import Ledger

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
HOST = "node-a.tail-example.ts.net"


@dataclass
class FakeRuntime:
    """Caddy as the service sees it: it answers, validates and keeps the last configuration."""

    up: bool = True
    reject: bool = False
    fail_loads: set[int] = field(default_factory=set)  # load calls (1-based) that fail
    always_fail_after: int | None = None
    loaded: list[dict[str, Any]] = field(default_factory=list)
    calls: int = 0
    certs: list[Certificate] = field(default_factory=list)
    cert_reads: int = 0

    def ping(self) -> bool:
        return self.up

    def config(self, state: State) -> dict[str, Any]:
        return model.render_caddy(
            state.routes, 18421, public_http_port=18880, public_https_port=18843
        )

    def validate(self, doc: dict[str, Any]) -> None:
        if self.reject:
            raise RuntimeFailure("caddy_rejected")

    def load(self, doc: dict[str, Any]) -> None:
        self.calls += 1
        if self.calls in self.fail_loads or (
            self.always_fail_after is not None and self.calls > self.always_fail_after
        ):
            raise RuntimeFailure("runtime_down")
        self.loaded.append(doc)

    def certificates(self, routes: Any, now: datetime) -> list[Certificate]:
        self.cert_reads += 1
        return self.certs


@dataclass
class FakeEdge:
    """Tailscale as the service sees it: a set of entries on ports."""

    entries: dict[int, str] = field(default_factory=dict)  # edge port -> access
    fail_on: bool = False
    raise_on: Exception | None = None  # an unexpected error instead of a problem
    orphan_ports: list[int] = field(default_factory=list)
    changes: list[tuple[int, bool]] = field(default_factory=list)

    def plan(self, old: State, new: State) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        a = {m["edge_port"]: m for m in model.ingress(old.routes)}
        b = {m["edge_port"]: m for m in model.ingress(new.routes)}
        remove = [a[n] for n in a if n not in b or a[n]["access"] != b[n]["access"]]
        add = [b[n] for n in b if n not in a or a[n]["access"] != b[n]["access"]]
        if any(m["domain"] != HOST for m in b.values()):
            raise RuntimeFailure("tailscale_name")
        return remove, add

    def discard(self, mapping: dict[str, Any]) -> None:
        self.entries.pop(mapping["edge_port"], None)

    def orphans(self, state: State) -> list[int]:
        return list(self.orphan_ports)

    def change(self, mapping: dict[str, Any], on: bool) -> None:
        if self.raise_on is not None and on:
            raise self.raise_on
        if self.fail_on and on:
            raise RuntimeFailure("tailscale_failed")
        self.changes.append((mapping["edge_port"], on))
        if on:
            self.entries[mapping["edge_port"]] = mapping["access"]
        else:
            self.entries.pop(mapping["edge_port"], None)

    def owned_now(self, mapping: dict[str, Any]) -> bool:
        return bool(self.entries.get(mapping["edge_port"]) == mapping["access"])

    def contradicted_ports(self, mappings: list[dict[str, Any]]) -> set[int]:
        return {
            m["edge_port"]
            for m in mappings
            if self.entries.get(m["edge_port"]) not in (None, m["access"])
        }


@dataclass
class World:
    root: Path
    runtime: FakeRuntime
    edge: FakeEdge
    settings: Settings
    core: Core
    client: TestClient


def build(root: Path, *, configured: bool = True) -> World:
    runtime = FakeRuntime()
    edge = FakeEdge()
    settings = Settings(
        runtime=runtime if configured else None,
        edge=edge,
        discover=lambda: (
            "available",
            [{"bind": "127.0.0.1", "port": 8080, "process": "app-a", "loopback": True}],
        ),
        clock=lambda: NOW,
        lock_wait=0.2,
        proxy_port=18421,
        public_http_port=18880,
        public_https_port=18843,
    )
    core = build_core(root / "data", system_settings=settings)
    return World(root, runtime, edge, settings, core, TestClient(create_app(core)))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    built = build(tmp_path)
    yield built
    built.core.store.close()


def person(core: Core, name: str, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def operator(core: Core) -> dict[str, str]:
    return person(core, "operator", {"role": "system-operator"})


def publisher(core: Core) -> dict[str, str]:
    """An operator who also holds the risky grant, by its exact name."""
    return person(
        core, "publisher", {"role": "system-operator"}, {"pattern": "system.route.publish"}
    )


def last_audit(core: Core) -> Entry:
    return core.audit.entries()[-1]


def route(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "domain": "app.example.test",
        "path": "/app",
        "port": 8080,
        "transport": "http",
        "access": "local_http",
    }
    return base | overrides


def funnel(**overrides: Any) -> dict[str, Any]:
    return route(domain=HOST, path="/", port=9520, access="funnel", edge_port=8443) | overrides


def revision(w: World, auth: dict[str, str]) -> int:
    return int(w.client.get("/api/system/routes", headers=auth).json()["revision"])


def preview(w: World, auth: dict[str, str], body: dict[str, Any]) -> Any:
    body = {"revision": revision(w, auth), **body}
    return w.client.post("/api/system/routes/preview", json=body, headers=auth)


def apply(
    w: World,
    auth: dict[str, str],
    body: dict[str, Any],
    *,
    reviewed: bool = True,
    ack: bool = False,
) -> Any:
    body = {"revision": revision(w, auth), **body}
    if reviewed:
        shown = w.client.post("/api/system/routes/preview", json=body, headers=auth)
        if shown.status_code == 200:
            body["plan_id"] = shown.json()["plan_id"]
    body["acknowledge_public"] = ack
    return w.client.post("/api/system/routes/apply", json=body, headers=auth)


def save(w: World, auth: dict[str, str], **overrides: Any) -> Any:
    return apply(w, auth, {"action": "save_route", "route": route(**overrides)})


# -- permissions --------------------------------------------------------------------------


def test_a_viewer_reads_but_cannot_review_apply_or_go_back(world: World) -> None:
    w = world
    ops = operator(w.core)
    r = save(w, ops)
    assert r.status_code == 200, r.json()
    viewer = person(w.core, "viewer", {"role": "system-viewer"})
    assert w.client.get("/api/system/status", headers=viewer).status_code == 200
    assert len(w.client.get("/api/system/routes", headers=viewer).json()["routes"]) == 1
    assert w.client.get("/api/system/domains", headers=viewer).json() == []
    assert w.client.get("/api/system/certificates", headers=viewer).json() == []
    body = {"action": "save_route", "revision": 1, "route": route(path="/x")}
    assert w.client.post("/api/system/routes/preview", json=body, headers=viewer).status_code == 403
    assert w.client.get("/api/system/discovery", headers=viewer).status_code == 403
    assert w.client.post("/api/system/routes/apply", json=body, headers=viewer).status_code == 403
    assert last_audit(w.core).outcome == "denied"
    assert last_audit(w.core).action == "system.route.apply"
    back = w.client.post("/api/system/routes/rollback", json={"revision": 1}, headers=viewer)
    assert back.status_code == 403
    assert last_audit(w.core).action == "system.route.rollback"
    domain = {"domain": "example.test", "mode": "new"}
    assert w.client.post("/api/system/domains", json=domain, headers=viewer).status_code == 403
    assert len(w.runtime.loaded) == 1  # only the operator's apply reached Caddy


def test_the_core_viewer_role_cannot_preview_or_see_the_listening_ports(world: World) -> None:
    w = world
    reader = person(w.core, "reader", {"role": "viewer"})
    assert w.client.get("/api/system/routes", headers=reader).status_code == 200
    body = {"action": "save_route", "revision": 0, "route": route(path="/x")}
    assert w.client.post("/api/system/routes/preview", json=body, headers=reader).status_code == 403
    assert w.client.get("/api/system/discovery", headers=reader).status_code == 403


def test_nobody_without_a_grant_sees_anything(world: World) -> None:
    w = world
    nobody = person(w.core, "nobody")
    assert w.client.get("/api/system/routes", headers=nobody).status_code == 403
    assert w.client.get("/api/system/routes").status_code == 401
    seen = w.client.get("/api/core/nav", headers=nobody).json()
    assert [d["domain"] for d in seen] == ["ui", "communication"]  # talking is for everybody


def test_a_viewer_sees_system_in_the_menu_and_the_operator_can_do_more(world: World) -> None:
    w = world
    viewer = person(w.core, "viewer", {"role": "viewer"})
    assert "system" in [d["domain"] for d in w.client.get("/api/core/nav", headers=viewer).json()]
    me = w.client.get("/api/core/me", headers=operator(w.core)).json()["actions"]
    assert "system.route.apply" in me
    assert "system.route.publish" not in me


def test_no_role_template_and_no_wildcard_hands_out_publish(world: World) -> None:
    w = world
    roles = {
        r["name"]: r
        for r in w.client.get(
            "/api/core/roles", headers=person(w.core, "a", {"role": "admin"})
        ).json()
    }
    for name in ("system-viewer", "system-operator"):
        assert "system.route.publish" not in str(roles[name]["patterns"])
        assert not any(p.endswith("*") for p in roles[name]["patterns"])
    wide = person(w.core, "wide", {"role": "admin"}, {"pattern": "system.*"}, {"pattern": "*"})
    body = {"action": "save_route", "revision": 0, "route": funnel()}
    assert w.client.post("/api/system/routes/apply", json=body, headers=wide).status_code == 403
    assert (
        "system.route.publish" not in w.client.get("/api/core/me", headers=wide).json()["actions"]
    )


def test_an_operator_cannot_publish_without_the_exact_grant(world: World) -> None:
    w = world
    ops = operator(w.core)
    plan = preview(w, ops, {"action": "save_route", "route": funnel()})
    assert plan.status_code == 200
    assert plan.json()["public"] is True
    denied = apply(w, ops, {"action": "save_route", "route": funnel()}, ack=True)
    assert denied.status_code == 403
    entry = last_audit(w.core)
    assert (entry.action, entry.outcome) == ("system.route.publish", "denied")
    assert w.client.get("/api/system/routes", headers=ops).json()["routes"] == []
    assert w.runtime.loaded == []  # Caddy never saw it
    assert w.edge.changes == []  # nor did Tailscale


def test_a_publisher_needs_to_confirm_and_is_audited_as_publishing(world: World) -> None:
    w = world
    pub = publisher(w.core)
    plain = apply(w, pub, {"action": "save_route", "route": funnel()}, ack=False)
    assert plain.status_code == 409
    assert plain.json()["detail"]["code"] == "acknowledge_public"
    assert w.runtime.loaded == []
    done = apply(w, pub, {"action": "save_route", "route": funnel()}, ack=True)
    assert done.status_code == 200
    assert done.json() == {"revision": 1, "routes": 1, "public": True}
    entry = last_audit(w.core)
    assert (entry.actor, entry.action, entry.outcome) == (
        "person:publisher",
        "system.route.publish",
        "ok",
    )
    assert w.edge.entries == {8443: "funnel"}
    shown = w.client.get("/api/system/routes", headers=pub).json()["routes"][0]
    assert shown["public"] is True
    assert shown["address"] == f"https://{HOST}:8443/"


def test_a_direct_public_route_is_publishing_too(world: World) -> None:
    w = world
    body = {"action": "save_route", "route": route(domain="app.example.nl", access="public")}
    assert apply(w, operator(w.core), body, ack=True).status_code == 403
    assert apply(w, publisher(w.core), body, ack=True).status_code == 200
    assert last_audit(w.core).action == "system.route.publish"


def test_making_a_public_route_private_or_removing_it_needs_no_publish(world: World) -> None:
    w = world
    assert (
        apply(
            w, publisher(w.core), {"action": "save_route", "route": funnel()}, ack=True
        ).status_code
        == 200
    )
    ops = operator(w.core)
    route_id = w.client.get("/api/system/routes", headers=ops).json()["routes"][0]["id"]
    private = funnel(id=route_id, access="tailnet", edge_port=8445)
    assert apply(w, ops, {"action": "save_route", "route": private}).status_code == 200
    assert last_audit(w.core).action == "system.route.apply"
    assert w.edge.entries == {8445: "tailnet"}


# -- preview and apply --------------------------------------------------------------------


def test_preview_changes_nothing_and_apply_stores_loads_and_audits(world: World) -> None:
    w = world
    ops = operator(w.core)
    shown = preview(w, ops, {"action": "save_route", "route": route()})
    assert shown.status_code == 200
    plan = shown.json()
    assert (plan["revision"], plan["new_revision"], plan["public"]) == (0, 1, False)
    assert plan["notes"] == ["validated", "own_caddy"]
    assert '"domain": "app.example.test"' in plan["diff"]
    assert w.runtime.loaded == []
    assert w.client.get("/api/system/routes", headers=ops).json()["routes"] == []
    # A preview runs programs on the machine, so it is a write-level action and audited.
    assert any(e.action == "system.route.preview" for e in w.core.audit.entries())
    done = save(w, ops)
    assert done.status_code == 200
    assert len(w.runtime.loaded) == 1
    entry = last_audit(w.core)
    assert (entry.actor, entry.action, entry.outcome) == (
        "person:operator",
        "system.route.apply",
        "ok",
    )
    assert "revision=1" in entry.target
    assert "app.example.test" not in entry.target  # the audit names no host
    status = w.client.get("/api/system/status", headers=ops).json()
    assert (status["revision"], status["runtime"], status["last_apply"]["last_ok"]) == (
        1,
        "up",
        True,
    )
    assert w.core.audit.verify().ok


def test_a_review_that_is_out_of_date_is_not_applied(world: World) -> None:
    w = world
    ops = operator(w.core)
    body = {"action": "save_route", "revision": 0, "route": route()}
    reviewed = w.client.post("/api/system/routes/preview", json=body, headers=ops).json()
    other = {**body, "route": route(path="/other")}
    changed = {**other, "plan_id": reviewed["plan_id"], "acknowledge_public": False}
    answer = w.client.post("/api/system/routes/apply", json=changed, headers=ops)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "plan_changed")
    assert w.runtime.loaded == []
    first = {**body, "plan_id": reviewed["plan_id"], "acknowledge_public": False}
    assert w.client.post("/api/system/routes/apply", json=first, headers=ops).status_code == 200
    again = w.client.post("/api/system/routes/apply", json=first, headers=ops)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "stale")


def test_nothing_changed_and_bad_input_are_told_with_a_code(world: World) -> None:
    w = world
    ops = operator(w.core)
    assert save(w, ops).status_code == 200
    same = route()
    route_id = w.client.get("/api/system/routes", headers=ops).json()["routes"][0]["id"]
    nothing = apply(w, ops, {"action": "save_route", "route": {**same, "id": route_id}})
    assert (nothing.status_code, nothing.json()["detail"]["code"]) == (409, "nothing_changed")
    bad = save(w, ops, domain="https://app.example.test")
    assert (bad.status_code, bad.json()["detail"]["code"]) == (400, "host_invalid")
    assert save(w, ops, port="8080").status_code == 422  # a port is a number
    assert save(w, ops, surprise=1).status_code == 422
    unknown = apply(w, ops, {"action": "remove_route", "route_id": "0" * 32})
    assert (unknown.status_code, unknown.json()["detail"]["code"]) == (404, "route_unknown")


def test_caddy_can_refuse_a_change_before_anything_is_applied(world: World) -> None:
    w = world
    w.runtime.reject = True
    answer = save(w, operator(w.core))
    assert (answer.status_code, answer.json()["detail"]["code"]) == (400, "caddy_rejected")
    assert w.runtime.loaded == []


def test_discovery_lists_the_local_ports(world: World) -> None:
    found = world.client.get("/api/system/discovery", headers=operator(world.core)).json()
    assert found["state"] == "available"
    assert found["listeners"][0]["port"] == 8080


# -- rollback -----------------------------------------------------------------------------


def test_go_back_to_the_previous_routes_and_forward_again(world: World) -> None:
    w = world
    ops = operator(w.core)
    assert save(w, ops).status_code == 200
    assert save(w, ops, path="/second", port=8081).status_code == 200
    two = w.client.get("/api/system/routes", headers=ops).json()
    assert [r["path"] for r in two["routes"]] == ["/app", "/second"]
    assert two["rollback_available"] is True
    plan = preview(w, ops, {"action": "rollback"}).json()
    assert [r["path"] for r in plan["removed"]] == ["/second"]
    done = w.client.post(
        "/api/system/routes/rollback",
        json={"revision": 2, "plan_id": plan["plan_id"], "acknowledge_public": False},
        headers=ops,
    )
    assert done.status_code == 200
    assert done.json()["revision"] == 3
    entry = last_audit(w.core)
    assert (entry.action, entry.outcome) == ("system.route.rollback", "ok")
    back = w.client.get("/api/system/routes", headers=ops).json()
    assert [r["path"] for r in back["routes"]] == ["/app"]
    # One rollback point only: going back again brings the second route back.
    again = w.client.post("/api/system/routes/rollback", json={"revision": 3}, headers=ops)
    assert again.status_code == 200
    assert len(w.client.get("/api/system/routes", headers=ops).json()["routes"]) == 2


def test_there_is_nothing_to_go_back_to_at_the_start(world: World) -> None:
    w = world
    answer = w.client.post(
        "/api/system/routes/rollback", json={"revision": 0}, headers=operator(w.core)
    )
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "no_previous")


def test_going_back_to_a_public_route_needs_publish(world: World) -> None:
    w = world
    pub = publisher(w.core)
    assert apply(w, pub, {"action": "save_route", "route": funnel()}, ack=True).status_code == 200
    ops = operator(w.core)
    route_id = w.client.get("/api/system/routes", headers=ops).json()["routes"][0]["id"]
    assert apply(w, ops, {"action": "remove_route", "route_id": route_id}).status_code == 200
    assert w.edge.entries == {}
    answer = w.client.post(
        "/api/system/routes/rollback", json={"revision": 2, "acknowledge_public": True}, headers=ops
    )
    assert answer.status_code == 403
    assert (last_audit(w.core).action, last_audit(w.core).outcome) == (
        "system.route.publish",
        "denied",
    )
    assert w.edge.entries == {}
    ok = w.client.post(
        "/api/system/routes/rollback", json={"revision": 2, "acknowledge_public": True}, headers=pub
    )
    assert ok.status_code == 200
    assert w.edge.entries == {8443: "funnel"}


# -- failures -----------------------------------------------------------------------------


def test_a_failed_load_leaves_the_old_routes_and_says_so(world: World) -> None:
    w = world
    ops = operator(w.core)
    assert save(w, ops).status_code == 200
    w.runtime.fail_loads = {2}
    answer = save(w, ops, path="/second")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "apply_failed")
    assert answer.json()["detail"]["reason"] == "runtime_down"
    assert [
        r["path"] for r in w.client.get("/api/system/routes", headers=ops).json()["routes"]
    ] == ["/app"]
    assert w.runtime.loaded[-1] == w.runtime.config(State(1, Ledger(w.core.store).current().routes))
    entry = last_audit(w.core)
    assert (entry.action, entry.outcome) == ("system.route.apply", "failed")
    status = w.client.get("/api/system/status", headers=ops).json()
    assert status["last_apply"]["last_ok"] is False
    assert Service(w.core, w.settings).health().status is Status.WARNING
    assert save(w, ops, path="/third").status_code == 200  # the next change works again
    assert Service(w.core, w.settings).health().status is Status.OK


def test_a_failed_tailscale_step_puts_caddy_and_tailscale_back(world: World) -> None:
    w = world
    pub = publisher(w.core)
    assert apply(w, pub, {"action": "save_route", "route": funnel()}, ack=True).status_code == 200
    before = w.runtime.loaded[-1]
    w.edge.fail_on = True
    other = funnel(path="/two", edge_port=10000)
    answer = apply(w, pub, {"action": "save_route", "route": other}, ack=True)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "apply_failed")
    assert w.runtime.loaded[-1] == before
    assert w.edge.entries == {8443: "funnel"}
    entry = last_audit(w.core)
    assert (entry.action, entry.outcome) == ("system.route.publish", "failed")


def test_when_the_restore_cannot_be_confirmed_changes_are_paused(world: World) -> None:
    w = world
    ops = operator(w.core)
    assert save(w, ops).status_code == 200
    w.runtime.always_fail_after = 1
    answer = save(w, ops, path="/second")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "restore_failed")
    assert w.client.get("/api/system/status", headers=ops).json()["last_apply"]["frozen"] is True
    again = preview(w, ops, {"action": "save_route", "route": route(path="/third")})
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "frozen")
    health = Service(w.core, w.settings).health()
    assert health.status is Status.DOWN


def test_a_store_failure_after_the_load_puts_the_old_configuration_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world
    service = Service(w.core, w.settings)
    assert service.apply_as_operator(Change("save_route", route()), acknowledge=False).revision == 1
    before = w.runtime.loaded[-1]

    def broken(self: Ledger, new: State, by: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Ledger, "commit", broken)
    with pytest.raises(OSError, match="disk full"):
        service.apply_as_operator(Change("save_route", route(path="/two")), acknowledge=False)
    assert w.runtime.loaded[-1] == before
    assert len(Ledger(w.core.store).current().routes) == 1


def test_only_one_change_runs_at_a_time(world: World) -> None:
    w = world
    directory = ensure_private_dir(w.core.store.path.parent / "system")
    path = ensure_private_file(directory / LOCK_FILE)
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        answer = save(w, operator(w.core), path="/busy")
        assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "busy")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


# -- domains and certificates -------------------------------------------------------------


def test_domains_are_a_list_and_a_used_domain_stays(world: World) -> None:
    w = world
    ops = operator(w.core)
    one = w.client.post(
        "/api/system/domains", json={"domain": "Example.Test", "mode": "new"}, headers=ops
    )
    assert one.json() == {"domain": "example.test", "mode": "new", "status": "registrar_needed"}
    assert last_audit(w.core).action == "system.domain.manage"
    again = w.client.post(
        "/api/system/domains", json={"domain": "example.test", "mode": "existing"}, headers=ops
    )
    assert again.json()["status"] == "existing"
    assert w.client.get("/api/system/domains", headers=ops).json() == [
        {"domain": "example.test", "mode": "existing", "status": "existing"}
    ]
    assert save(w, ops, domain="example.test").status_code == 200
    used = w.client.delete("/api/system/domains/example.test", headers=ops)
    assert (used.status_code, used.json()["detail"]["code"]) == (400, "domain_in_use")
    other = w.client.post(
        "/api/system/domains", json={"domain": "gone.test", "mode": "new"}, headers=ops
    )
    assert other.status_code == 200
    assert w.client.delete("/api/system/domains/gone.test", headers=ops).json() == {"removed": True}
    missing = w.client.delete("/api/system/domains/gone.test", headers=ops)
    assert missing.status_code == 404
    bad = w.client.post("/api/system/domains", json={"domain": "x", "mode": "bought"}, headers=ops)
    assert bad.status_code == 422


def test_certificates_come_from_the_runtime(world: World) -> None:
    w = world
    w.runtime.certs = [
        Certificate("app.example.test", "local_ca", "valid", NOW + timedelta(days=60))
    ]
    viewer = person(w.core, "viewer", {"role": "system-viewer"})
    assert save(w, operator(w.core)).status_code == 200
    rows = w.client.get("/api/system/certificates", headers=viewer).json()
    assert rows == [
        {
            "domain": "app.example.test",
            "issuer": "local_ca",
            "state": "valid",
            "expires": (NOW + timedelta(days=60)).isoformat(),
            "days_left": 60,
            "machine": None,
        }
    ]


# -- health -------------------------------------------------------------------------------


def health(w: World) -> tuple[Status, str]:
    result = Service(w.core, w.settings).health()
    return result.status, result.reason


def test_health_is_ok_when_caddy_answers_and_the_last_change_worked(world: World) -> None:
    w = world
    assert health(w)[0] is Status.OK
    assert save(w, operator(w.core)).status_code == 200
    assert health(w)[0] is Status.OK
    assert w.client.get("/health").json()["status"] == "ok"


def test_health_warns_for_an_expiring_certificate_and_is_down_without_an_answer(
    world: World,
) -> None:
    w = world
    w.runtime.certs = [Certificate("app.example.test", "acme", "expiring", NOW + timedelta(days=9))]
    status, reason = health(w)
    assert status is Status.WARNING
    assert "expire soon" in reason
    assert w.client.get("/health").json()["status"] == "warning"
    w.runtime.certs = [Certificate("app.example.test", "acme", "valid", NOW + timedelta(days=30))]
    assert health(w)[0] is Status.OK
    # One service reuses its certificate answer for a while; a route change reads it again.
    ops = operator(w.core)
    service = Service(w.core, w.settings)
    assert service.health().status is Status.OK
    w.runtime.certs = [Certificate("app.example.test", "acme", "expiring", NOW + timedelta(days=9))]
    assert service.health().status is Status.OK
    assert save(w, ops).status_code == 200
    assert service.health().status is Status.WARNING
    w.runtime.certs = [Certificate("app.example.test", "acme", "valid", NOW + timedelta(days=30))]
    w.runtime.up = False
    assert health(w)[0] is Status.DOWN
    assert w.client.get("/api/system/status", headers=ops).json()["runtime"] == "down"


def test_health_stays_ok_for_short_certificates_that_still_get_renewed(world: World) -> None:
    # The runtime judges each certificate by its own lifetime; health follows that verdict.
    w = world
    soon = NOW + timedelta(hours=11)
    w.runtime.certs = [Certificate("app.example.test", "local_ca", "valid", soon)]
    assert health(w)[0] is Status.OK
    late = NOW + timedelta(hours=1)
    w.runtime.certs = [Certificate("app.example.test", "local_ca", "expiring", late)]
    assert health(w)[0] is Status.WARNING
    w.runtime.certs = [Certificate("app.example.test", "local_ca", "expired", NOW)]
    assert health(w)[0] is Status.WARNING


# -- without a runtime ----------------------------------------------------------------------


def test_without_caddy_the_stored_routes_are_read_only_and_health_says_why(tmp_path: Path) -> None:
    w = build(tmp_path, configured=False)
    try:
        Ledger(w.core.store).commit(State(1, (model.parse_route(route(), "a" * 32),)), "import")
        ops = operator(w.core)
        shown = w.client.get("/api/system/routes", headers=ops).json()
        assert [r["domain"] for r in shown["routes"]] == ["app.example.test"]
        status = w.client.get("/api/system/status", headers=ops).json()
        assert (status["configured"], status["runtime"]) == (False, "not_configured")
        refused = save(w, ops, path="/other")
        assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "not_configured")
        assert w.client.get("/api/system/certificates", headers=ops).json() == []
        assert health(w)[0] is Status.OK
        assert "no Caddy runtime" in health(w)[1]
    finally:
        w.core.store.close()


# -- review fixes -------------------------------------------------------------------------------


def public_site(w: World, auth: dict[str, str]) -> dict[str, str]:
    """A public site with a general route and a more specific one; returns the id of /admin."""
    for path, port in (("/", 3000), ("/admin", 4000)):
        body = {
            "action": "save_route",
            "route": route(domain="site.example.nl", path=path, port=port, access="public"),
        }
        assert apply(w, auth, body, ack=True).status_code == 200
    rows = w.client.get("/api/system/routes", headers=auth).json()["routes"]
    return {r["path"]: r["id"] for r in rows}


def test_taking_a_specific_public_route_away_needs_publish(world: World) -> None:
    w = world
    pub, ops = publisher(w.core), operator(w.core)
    ids = public_site(w, pub)
    remove = {"action": "remove_route", "route_id": ids["/admin"]}
    shown = preview(w, ops, remove).json()
    assert shown["public"] is True  # /admin would now be answered by the service on /
    refused = apply(w, ops, remove, ack=True)
    assert refused.status_code == 403
    private = {
        "action": "save_route",
        "route": route(
            id=ids["/admin"],
            domain="site.example.nl",
            path="/admin",
            port=4000,
            access="local_http",
        ),
    }
    assert apply(w, ops, private, ack=True).status_code == 403
    assert len(w.client.get("/api/system/routes", headers=ops).json()["routes"]) == 2
    assert apply(w, pub, remove, ack=True).status_code == 200
    assert last_audit(w.core).action == "system.route.publish"
    # The last public route of the host going away is not a publication.
    assert apply(w, ops, {"action": "remove_route", "route_id": ids["/"]}).status_code == 200


def test_health_reads_the_certificates_once_over_repeated_calls(world: World) -> None:
    w = world
    for _ in range(4):
        assert w.client.get("/health").json()["status"] == "ok"
    assert w.runtime.cert_reads == 1
    assert save(w, operator(w.core)).status_code == 200  # a route change reads them again
    w.client.get("/health")
    w.client.get("/health")
    assert w.runtime.cert_reads == 2


def test_an_unexpected_error_during_apply_puts_things_back(world: World) -> None:
    w = world
    service = Service(w.core, w.settings)
    pub = Change("save_route", funnel())
    assert service.apply_as_operator(pub, acknowledge=True).revision == 1
    before = w.runtime.loaded[-1]
    w.edge.raise_on = ValueError("unexpected")
    other = Change("save_route", funnel(path="/two", edge_port=10000))
    with pytest.raises(ValueError, match="unexpected"):
        service.apply_as_operator(other, acknowledge=True)
    assert w.runtime.loaded[-1] == before
    assert w.edge.entries == {8443: "funnel"}
    assert service.status()["last_apply"]["frozen"] is False
    assert service.revision() == 1


def test_an_unexpected_error_that_cannot_be_undone_freezes(world: World) -> None:
    w = world
    service = Service(w.core, w.settings)
    w.runtime.always_fail_after = 1
    w.edge.raise_on = ValueError("unexpected")
    with pytest.raises(RuntimeFailure) as problem:
        service.apply_as_operator(Change("save_route", funnel()), acknowledge=True)
    assert problem.value.code == "restore_failed"
    assert service.status()["last_apply"]["frozen"] is True


def test_the_audit_names_the_routes_that_changed_without_host_names(world: World) -> None:
    w = world
    pub = publisher(w.core)
    assert apply(w, pub, {"action": "save_route", "route": funnel()}, ack=True).status_code == 200
    rid = w.client.get("/api/system/routes", headers=pub).json()["routes"][0]["id"]
    entry = last_audit(w.core)
    assert f"changed={rid}:funnel:8443" in entry.target
    assert HOST not in entry.target
    removed = {"action": "remove_route", "route_id": rid}
    assert apply(w, pub, removed).status_code == 200
    assert f"removed={rid}:funnel:8443" in last_audit(w.core).target
    ops = operator(w.core)
    assert save(w, ops).status_code == 200
    assert "changed=" in last_audit(w.core).target
    assert ":local_http:-" in last_audit(w.core).target
    CLI_BEFORE = len(w.core.audit.entries())
    Service(w.core, w.settings).apply_as_operator(
        Change("save_route", route(path="/cli", port=8181)), acknowledge=False
    )
    assert len(w.core.audit.entries()) == CLI_BEFORE + 2  # started, then ok
    assert ":local_http:-" in last_audit(w.core).target


def test_an_unusable_system_directory_is_a_503_with_a_code(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.core.paths import InsecurePathError

    def broken(path: Path) -> Path:
        raise InsecurePathError("mode")

    monkeypatch.setattr("mvd.system.service.ensure_private_dir", broken)
    answer = save(world, operator(world.core))
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "runtime_down")


# -- Tailscale entries that vanish or half succeed (the real Edge over a stub) ---------------------


def real_edge_world(tmp_path: Path, stub: TailscaleStub) -> tuple[Service, FakeRuntime, Core]:
    runtime = FakeRuntime()
    settings = Settings(
        runtime=runtime,
        edge=stub,
        clock=lambda: NOW,
        lock_wait=0.2,
        proxy_port=18421,
        public_http_port=18880,
        public_https_port=18843,
    )
    core = build_core(tmp_path / "data", system_settings=settings)
    return Service(core, settings), runtime, core


def test_a_route_whose_tailscale_entry_is_already_gone_can_be_removed(tmp_path: Path) -> None:
    stub = TailscaleStub()
    service, _, core = real_edge_world(tmp_path, stub)
    try:
        stored = model.parse_route(funnel(), "a" * 32)
        Ledger(core.store).commit(State(1, (stored,)), "import")
        done = service.apply_as_operator(
            Change("remove_route", route_id="a" * 32), acknowledge=False
        )
        assert done.routes == 0
        assert stub.calls == []
    finally:
        core.store.close()


def test_a_serve_that_is_not_confirmed_is_left_alone_and_freezes(tmp_path: Path) -> None:
    stub = TailscaleStub()
    stub.wrong_result = True  # an entry is there after our serve, but not the one asked for
    service, _, core = real_edge_world(tmp_path, stub)
    try:
        with pytest.raises(RuntimeFailure) as problem:
            service.apply_as_operator(Change("save_route", funnel()), acknowledge=True)
        assert problem.value.code == "restore_failed"  # the undo finds the entry is not ours
        assert [c for c in stub.calls if c[-1] == "off"] == []  # never switched off
        assert stub.doc["TCP"] != {}
        assert service.status()["last_apply"]["frozen"] is True
        assert service.revision() == 0
    finally:
        core.store.close()


def test_a_port_that_was_not_ours_is_left_alone_when_the_change_fails(tmp_path: Path) -> None:
    stub = TailscaleStub()
    service, runtime, core = real_edge_world(tmp_path, stub)
    try:
        load = runtime.load

        def someone_else_takes_the_port(doc: dict[str, Any]) -> None:
            load(doc)
            stub.put(entry(8443, True, backend=9999))  # after the review, before our serve

        runtime.load = someone_else_takes_the_port  # type: ignore[method-assign]
        with pytest.raises(RuntimeFailure) as problem:
            service.apply_as_operator(Change("save_route", funnel()), acknowledge=True)
        assert problem.value.detail == "tailscale_port_used"
        assert "8443" in stub.doc["TCP"]  # the foreign entry is still there
        assert stub.calls == []
        assert service.status()["last_apply"]["frozen"] is False
    finally:
        core.store.close()


def test_when_the_switch_off_cannot_be_confirmed_changes_are_paused(tmp_path: Path) -> None:
    stub = TailscaleStub()
    stub.wrong_result = True
    service, _, core = real_edge_world(tmp_path, stub)
    try:
        original = stub.run

        def stuck(args: list[str]) -> bytes:
            if args[-1] == "off":
                raise RuntimeFailure("tailscale_failed")
            return original(args)

        stub.run = stuck  # type: ignore[method-assign]
        with pytest.raises(RuntimeFailure) as problem:
            service.apply_as_operator(Change("save_route", funnel()), acknowledge=True)
        assert problem.value.code == "restore_failed"
        assert service.status()["last_apply"]["frozen"] is True
    finally:
        core.store.close()


def test_an_apply_in_approve_mode_waits_even_when_publishing_is_free(world: World) -> None:
    w = world
    admin = w.core.identities.add("admin-m", Kind.PERSON)
    w.core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    w.core.permissions.grant(admin, by=admin, bootstrap=True, pattern="system.route.publish")
    agent = w.core.identities.add("agent-m", Kind.AGENT)
    w.core.permissions.grant(agent, by=admin, role="system-viewer")
    w.core.permissions.grant(agent, by=admin, pattern="system.route.preview")
    w.core.permissions.grant(agent, by=admin, pattern="system.route.apply", mode="approve")
    w.core.permissions.grant(agent, by=admin, pattern="system.route.publish")
    auth = {"Authorization": f"Bearer {w.core.identities.issue_token(agent.id, 't')[1]}"}
    asked = apply(w, auth, {"action": "save_route", "route": funnel()}, ack=True)
    assert asked.status_code == 202
    assert w.runtime.loaded == []
    assert w.edge.entries == {}


def _agent(w: World, **modes: str) -> tuple[dict[str, str], dict[str, str]]:
    """An agent with apply and publish in the given modes, and a deciding person."""
    admin = w.core.identities.add("admin-m", Kind.PERSON)
    w.core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    w.core.permissions.grant(admin, by=admin, bootstrap=True, pattern="system.route.publish")
    agent = w.core.identities.add("agent-m", Kind.AGENT)
    w.core.permissions.grant(agent, by=admin, role="system-viewer")
    w.core.permissions.grant(agent, by=admin, pattern="system.route.preview")
    for action, mode in (("apply", modes["apply"]), ("publish", modes["publish"])):
        w.core.permissions.grant(agent, by=admin, pattern=f"system.route.{action}", mode=mode)
    token = w.core.identities.issue_token(agent.id, "t")[1]
    return {"Authorization": f"Bearer {token}"}, {
        "token": w.core.identities.issue_token(admin.id, "t")[1]
    }


def _approve(w: World, admin: dict[str, str], approval: str) -> None:
    browser = TestClient(w.client.app, base_url="https://testserver")
    origin = {"Origin": "https://testserver"}
    assert browser.post("/api/core/session", json=admin, headers=origin).status_code == 200
    make_strong(w.core, browser)
    decided = browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers=origin
    )
    assert decided.status_code == 200, decided.text


def _resend(w: World, auth: dict[str, str], approval: str) -> Any:
    body = {
        "revision": revision(w, auth),
        "action": "save_route",
        "route": funnel(),
        "acknowledge_public": True,
    }
    return w.client.post(
        "/api/system/routes/apply", json=body, headers={**auth, "MVD-Approval": approval}
    )


def test_one_approval_covers_a_public_apply_with_both_actions_in_approve(world: World) -> None:
    w = world
    auth, admin = _agent(w, apply="approve", publish="approve")
    body = {
        "revision": revision(w, auth),
        "action": "save_route",
        "route": funnel(),
        "acknowledge_public": True,
    }
    asked = w.client.post("/api/system/routes/apply", json=body, headers=auth)
    assert asked.status_code == 202
    _approve(w, admin, asked.json()["detail"]["approval"])
    done = _resend(w, auth, asked.json()["detail"]["approval"])
    assert done.status_code == 200, done.text
    assert w.edge.entries == {8443: "funnel"}


def test_a_report_on_a_public_apply_names_the_change_once(world: World) -> None:
    w = world
    auth, _ = _agent(w, apply="report", publish="free")
    done = apply(w, auth, {"action": "save_route", "route": funnel()}, ack=True)
    assert done.status_code == 200
    reports = w.core.approvals.reports()
    assert len(reports) == 1
    assert "revision=0 authorized" in str(reports[0]["target"])


def test_a_slow_preview_holds_up_nobody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = build(tmp_path)
    auth = operator(w.core)
    free: list[bool] = []

    def slow(document: Any) -> None:
        # What another process of MVD meets while Caddy is still looking.
        other = sqlite3.connect(w.core.store.path, timeout=0)
        other.execute("BEGIN IMMEDIATE")
        other.rollback()
        other.close()
        free.append(True)

    monkeypatch.setattr(w.runtime, "validate", slow)
    assert preview(w, auth, {"action": "save_route", "route": route()}).status_code == 200
    assert free == [True]

    def refuses(document: Any) -> None:
        raise RuntimeFailure("caddy_rejected")

    monkeypatch.setattr(w.runtime, "validate", refuses)
    assert preview(w, auth, {"action": "save_route", "route": route()}).status_code >= 400
    lines = [e for e in w.core.audit.entries() if e.action == "system.route.preview"]
    assert [e.outcome for e in lines] == ["ok", "ok", "failed"]
    w.core.store.close()
