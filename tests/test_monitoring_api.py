"""The monitoring domain through the assembled app: permissions, audit, incidents, events,
notices, health. Synthetic data only; the network and the clock are fakes."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import monitoring
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.audit import Entry
from mvd.core.context import Core
from mvd.core.domain import Status as Health
from mvd.core.events import Event
from mvd.core.identity import Kind, Restriction
from mvd.core.paths import ensure_private_file
from mvd.monitoring import notify
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import PullType
from mvd.monitoring.registry import Check
from mvd.monitoring.service import LOCK_FILE

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)  # 13:00 in Amsterdam: not quiet
REGISTRY = """
[[system]]
id = "home-net"
kind = "network"
name = "Home network"

[[system]]
id = "server-a"
kind = "machine"
name = "Server A"
parent = "home-net"

[[system]]
id = "web-app"
kind = "service"
name = "Example web app"
parent = "server-a"

[[check]]
id = "web-app.http"
system = "web-app"
type = "http"
url = "https://app.example.test/health"
interval_seconds = 60
severity = 1

[[check]]
id = "web-app.backup"
system = "web-app"
type = "push"
interval_seconds = 3600

[[check]]
id = "web-app.nightly"
system = "web-app"
type = "push"
interval_seconds = 3600
"""


@dataclass
class World:
    root: Path
    now: datetime = T0
    http: Status = Status.HEALTHY
    response_ms: float = 120.0
    measured: list[str] = field(default_factory=list)
    mails: list[notify.Mail] = field(default_factory=list)
    mail_fails: bool = False
    mail_explodes: bool = False
    settings: monitoring.Settings | None = None
    events: list[Event] = field(default_factory=list)
    before_send: Callable[[], None] | None = None

    def measure(self, check: Check, now: datetime) -> Observation:
        self.measured.append(check.id)
        return Observation(
            resource_id=check.system,
            source="monitoring.http",
            observed_at=now,
            fresh_for_seconds=600,
            status=self.http,
            summary_en=f"Answer is {self.http.value}",
            summary_nl=f"Antwoord is {self.http.value}",
            metrics={"response_ms": self.response_ms},
        )

    def send(self, mail: notify.Mail, config: notify.MailConfig) -> None:
        if self.before_send is not None:
            self.before_send()
        if self.mail_explodes:
            raise ConnectionResetError("boom")
        if self.mail_fails:
            raise notify.NotifyError("sending failed: OSError")
        self.mails.append(mail)

    def push(
        self, check_id: str = "web-app.backup", status: Status = Status.HEALTHY
    ) -> dict[str, Any]:
        return Observation(
            resource_id="web-app",
            source="backup-script",
            observed_at=self.now,
            fresh_for_seconds=3600,
            status=status,
            summary_en="Backup finished",
            summary_nl="Back-up klaar",
        ).to_dict()


@contextmanager
def other_process_running(core: Core) -> Iterator[None]:
    """Hold the run lock through a separate open file, as another process would."""
    path = ensure_private_file(core.store.path.parent / LOCK_FILE)
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def build(root: Path, registry: str | None = REGISTRY, mail: bool = True) -> tuple[World, Core]:
    world = World(root)
    registry_file = None
    if registry is not None:
        registry_file = root / "monitoring.toml"
        registry_file.write_text(registry)
    environ = {}
    if mail:
        (root / "pw").write_text("pw\n")
        environ = {
            "MVD_MONITORING_SMTP_HOST": "smtp.example.test",
            "MVD_MONITORING_SMTP_USER": "alerts@example.test",
            "MVD_MONITORING_MAIL_SENDER": "alerts@example.test",
            "MVD_MONITORING_MAIL_RECIPIENT": "owner@example.test",
            "MVD_MONITORING_SMTP_PASSWORD_FILE": str(root / "pw"),
            "MVD_MONITORING_MAIL_LANGUAGE": "en",
        }
    settings = monitoring.Settings(
        registry=registry_file,
        pull={"http": PullType(world.measure, lambda check: None)},
        clock=lambda: world.now,
        environ=environ,
        send=world.send,
    )
    world.settings = settings
    domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS]
    core = build_core(root / "data", domains=domains)
    core.events.subscribe("*", world.events.append)
    return world, core


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[World, Core, TestClient]]:
    built, core = build(tmp_path)
    yield built, core, TestClient(create_app(core))
    core.store.close()


def person(core: Core, name: str, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def last_audit(core: Core) -> Entry:
    return core.audit.entries()[-1]


def run_twice(w: World, client: TestClient, auth: dict[str, str]) -> None:
    """Two runs a minute apart: a failing check opens its incident on the second."""
    assert client.post("/api/monitoring/checks/run", headers=auth).status_code == 200
    w.now += timedelta(seconds=60)
    assert client.post("/api/monitoring/checks/run", headers=auth).status_code == 200


# -- permissions --------------------------------------------------------------------------


def test_a_watcher_reads_but_cannot_run_close_or_record(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    assert client.get("/api/monitoring/status", headers=watcher).status_code == 200
    assert client.get("/api/monitoring/incidents", headers=watcher).json() == []
    assert client.post("/api/monitoring/checks/run", headers=watcher).status_code == 403
    assert last_audit(core).outcome == "denied"
    assert last_audit(core).action == "monitoring.check.run"
    closing = client.post(
        "/api/monitoring/incidents/1/close", json={"reason": "x"}, headers=watcher
    )
    assert closing.status_code == 403
    body = w.push()
    url = "/api/monitoring/checks/web-app.backup/observations"
    assert client.post(url, json=body, headers=watcher).status_code == 403
    assert w.measured == []  # a refused caller never makes the server touch the network


def test_an_operator_runs_and_closes_but_does_not_record(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 200
    url = "/api/monitoring/checks/web-app.backup/observations"
    assert client.post(url, json=w.push(), headers=operator).status_code == 403


def test_nobody_without_a_grant_sees_anything(world: tuple[World, Core, TestClient]) -> None:
    _, core, client = world
    nobody = person(core, "nobody")
    assert client.get("/api/monitoring/status", headers=nobody).status_code == 403
    assert client.get("/api/monitoring/status").status_code == 401
    seen = client.get("/api/core/nav", headers=nobody).json()
    assert [d["domain"] for d in seen] == ["ui", "communication"]  # talking is for everybody


def test_a_viewer_sees_monitoring_in_the_menu(world: tuple[World, Core, TestClient]) -> None:
    _, core, client = world
    viewer = person(core, "viewer", {"role": "viewer"})
    names = [d["domain"] for d in client.get("/api/core/nav", headers=viewer).json()]
    assert "monitoring" in names
    me = client.get("/api/core/me", headers=viewer).json()
    assert "monitoring.status.read" in me["actions"]
    assert "monitoring.check.run" not in me["actions"]


def test_a_restricted_token_reports_for_its_own_check_only(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    agent = core.identities.add("agent-backup", Kind.AGENT)
    scope = "check:web-app.backup"
    core.permissions.grant(
        agent, by=agent, bootstrap=True, pattern="monitoring.observation.record", scope=scope
    )
    restriction = Restriction(("monitoring.observation.record",), scope)
    token = core.identities.issue_token(agent.id, "backup", restriction=restriction)[1]
    auth = {"Authorization": f"Bearer {token}"}
    mine = "/api/monitoring/checks/web-app.backup/observations"
    other = "/api/monitoring/checks/web-app.nightly/observations"
    pulled = "/api/monitoring/checks/web-app.http/observations"
    answer = client.post(mine, json=w.push(), headers=auth)
    assert answer.status_code == 200
    assert answer.json()["status"] == "healthy"
    entry = last_audit(core)
    assert (entry.actor, entry.action, entry.outcome) == (
        "agent:agent-backup",
        "monitoring.observation.record",
        "ok",
    )
    assert entry.target.startswith("check:web-app.backup")
    for check_id, url in (("web-app.nightly", other), ("web-app.http", pulled)):
        assert client.post(url, json=w.push(), headers=auth).status_code == 403
        assert last_audit(core).outcome == "denied"
        assert last_audit(core).target.startswith(f"check:{check_id}")
    # The same token cannot read, run or close.
    assert client.get("/api/monitoring/status", headers=auth).status_code == 403
    assert client.post("/api/monitoring/checks/run", headers=auth).status_code == 403
    assert w.measured == []


def test_a_grant_scoped_to_one_check_runs_that_check_only(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    scoped = person(
        core, "scoped", {"pattern": "monitoring.check.run", "scope": "check:web-app.http"}
    )
    assert client.post("/api/monitoring/checks/run", headers=scoped).status_code == 403
    one = client.post("/api/monitoring/checks/run", json={"check": "web-app.http"}, headers=scoped)
    assert one.status_code == 200
    assert [o["check"] for o in one.json()["outcomes"]] == ["web-app.http"]
    other = client.post(
        "/api/monitoring/checks/run", json={"check": "web-app.backup"}, headers=scoped
    )
    assert other.status_code == 403
    assert w.measured == ["web-app.http"]


# -- recording ----------------------------------------------------------------------------


def test_recording_is_checked_before_it_is_stored(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.backup/observations"
    # A pull check is measured by the domain itself: nobody can push for it.
    pulled = client.post(
        "/api/monitoring/checks/web-app.http/observations", json=w.push(), headers=admin
    )
    assert pulled.status_code == 400
    wrong = w.push() | {"resource_id": "other-system"}
    assert client.post(url, json=wrong, headers=admin).status_code == 400
    future = w.push() | {"observed_at": (T0 + timedelta(hours=1)).isoformat()}
    assert client.post(url, json=future, headers=admin).status_code == 400
    assert client.post(url, json={"status": "healthy"}, headers=admin).status_code == 400
    assert (
        client.post(
            "/api/monitoring/checks/nope/observations", json=w.push(), headers=admin
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/monitoring/checks/Bad Id/observations", json=w.push(), headers=admin
        ).status_code
        == 404
    )
    assert client.get("/api/monitoring/status", headers=admin).json()["counts"]["healthy"] == 0
    assert client.post(url, json=w.push(), headers=admin).status_code == 200
    assert client.get("/api/monitoring/status", headers=admin).json()["counts"]["healthy"] == 1


def test_a_pushed_failure_opens_an_incident_after_two_reports(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.nightly/observations"
    first = client.post(url, json=w.push(status=Status.FAILED), headers=admin).json()
    assert first["events"] == []
    assert first["incident"] is None
    w.now += timedelta(seconds=400)  # the check allows one report per 360 seconds
    second = client.post(url, json=w.push(status=Status.FAILED), headers=admin).json()
    assert second["events"] == ["opened"]
    assert second["incident"] == 1
    assert [e.name for e in w.events] == ["monitoring.incident.opened"]
    assert len(w.mails) == 1


# -- running, incidents, events, notices --------------------------------------------------


def test_running_opens_and_closes_an_incident_with_events_and_mail(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    opened = [e for e in w.events if e.name == "monitoring.incident.opened"]
    assert [(e.data["check"], e.data["severity"], e.actor) for e in opened] == [
        ("web-app.http", 1, "person:operator")
    ]
    incidents = client.get("/api/monitoring/incidents", headers=operator).json()
    assert [i["check"] for i in incidents] == ["web-app.http"]
    assert len(w.mails) == 1
    assert w.mails[0].subject == "MVD: Problem: Example web app"
    # The first pass measured all three checks, the second only the one that was due again.
    runs = [e for e in core.audit.entries() if e.action == "monitoring.check.run"]
    # Each run leaves two entries: the allowed attempt, then its outcome.
    assert [e.outcome for e in runs] == ["ok", "ok", "ok", "ok"]
    assert "checks=3 events=0" in runs[1].target
    assert "checks=1 events=1" in runs[3].target
    # Two good runs close the http incident again.
    w.http = Status.HEALTHY
    for _ in range(2):
        w.now += timedelta(seconds=60)
        client.post("/api/monitoring/checks/run", headers=operator)
    closed = [e for e in w.events if e.name == "monitoring.incident.closed"]
    assert [(e.data["check"], e.data["how"]) for e in closed] == [("web-app.http", "recovered")]
    still_open = client.get("/api/monitoring/incidents", headers=operator).json()
    assert "web-app.http" not in {i["check"] for i in still_open}
    done = client.get("/api/monitoring/incidents?state=closed", headers=operator).json()
    assert [(i["check"], i["close_reason"]) for i in done] == [("web-app.http", "recovered")]
    assert client.get("/api/monitoring/incidents?limit=0", headers=operator).status_code == 422


def test_the_status_tree_has_the_state_per_node(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    report = client.get("/api/monitoring/status", headers=operator).json()
    assert report["configured"] is True
    assert report["status"] == "failed"
    net = report["tree"][0]
    assert (net["id"], net["kind"], net["status"]) == ("home-net", "network", "failed")
    machine = net["children"][0]
    service = machine["children"][0]
    assert (machine["id"], service["id"]) == ("server-a", "web-app")
    checks = {c["id"]: c for c in service["checks"]}
    assert checks["web-app.http"]["status"] == "failed"
    assert checks["web-app.http"]["incident"] is not None
    assert checks["web-app.http"]["summary"]["nl"] == "Antwoord is failed"
    assert checks["web-app.backup"]["status"] == "unknown"
    assert {i["system_name"] for i in report["incidents"]} == {"Example web app"}


def test_a_stale_observation_shows_as_stale_and_unknown(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    client.post("/api/monitoring/checks/run", headers=operator)
    w.now += timedelta(hours=1)
    report = client.get("/api/monitoring/status", headers=operator).json()
    http = next(
        c
        for c in report["tree"][0]["children"][0]["children"][0]["checks"]
        if c["id"] == "web-app.http"
    )
    assert (http["status"], http["stale"]) == ("unknown", True)


def test_closing_an_incident_by_hand(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    incident = next(
        i
        for i in client.get("/api/monitoring/incidents", headers=operator).json()
        if i["check"] == "web-app.http"
    )
    url = f"/api/monitoring/incidents/{incident['id']}/close"
    assert client.post(url, json={"reason": ""}, headers=operator).status_code == 422
    assert client.post(url, json={"reason": "  "}, headers=operator).status_code == 400
    closed = client.post(url, json={"reason": "Planned maintenance"}, headers=operator)
    assert closed.status_code == 200
    assert (closed.json()["closed_by"], closed.json()["close_reason"]) == (
        "person:operator",
        "Planned maintenance",
    )
    entry = last_audit(core)
    assert (entry.action, entry.outcome) == ("monitoring.incident.close", "ok")
    assert f"incident={incident['id']}" in entry.target
    assert "Planned maintenance" not in entry.target
    event = [e for e in w.events if e.name == "monitoring.incident.closed"][-1]
    assert (event.data["how"], event.actor) == ("manual", "person:operator")
    assert "reason" not in event.data
    assert client.post(url, json={"reason": "again"}, headers=operator).status_code == 409
    assert (
        client.post(
            "/api/monitoring/incidents/999/close", json={"reason": "x"}, headers=operator
        ).status_code
        == 404
    )
    # The check starts afresh: one more bad run does not reopen it.
    w.now += timedelta(seconds=60)
    client.post("/api/monitoring/checks/run", json={"check": "web-app.http"}, headers=operator)
    assert "web-app.http" not in {
        i["check"] for i in client.get("/api/monitoring/incidents", headers=operator).json()
    }


def test_a_mail_problem_never_fails_the_run_and_is_retried(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    w.mail_fails = True
    assert client.post("/api/monitoring/checks/run", headers=operator).json()["mail"] == "none"
    w.now += timedelta(seconds=60)
    answer = client.post("/api/monitoring/checks/run", headers=operator)
    assert answer.status_code == 200
    assert answer.json()["mail"] == "failed"
    assert w.mails == []
    w.mail_fails = False
    w.now += timedelta(seconds=60)
    assert client.post("/api/monitoring/checks/run", headers=operator).json()["mail"] == "sent"
    assert len(w.mails) == 1


def test_quiet_hours_hold_back_mail_except_severity_one(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.now = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # 00:30 in Amsterdam
    w.http = Status.FAILED
    run_twice(w, client, operator)
    assert len(w.mails) == 1
    lines = [line for item in w.mails[0].items for line in item.lines]
    assert any("web-app.http" in line for line in lines)
    assert not any("web-app.backup" in line for line in lines)  # severity 2 waits for the morning


def test_a_run_never_overlaps_another(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    # Another process holds the lock file next to the store.
    with other_process_running(core):
        answer = client.post("/api/monitoring/checks/run", headers=operator)
        assert answer.status_code == 409
        assert answer.json()["detail"] == "a run is already going"
    assert w.measured == []
    assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 200


def test_an_unknown_check_to_run_is_404_and_a_bad_id_too(
    world: tuple[World, Core, TestClient],
) -> None:
    _, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    run = "/api/monitoring/checks/run"
    assert client.post(run, json={"check": "nope"}, headers=operator).status_code == 404
    assert client.post(run, json={"check": "Bad Id"}, headers=operator).status_code == 404


def test_a_run_and_its_audit_entry_commit_together(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    original = core.audit.append

    def broken(actor: str, action: str, target: str, outcome: str) -> Entry:
        if outcome == "ok":
            raise RuntimeError("audit disk full")
        return original(actor, action, target, outcome)

    core.audit.append = broken  # type: ignore[method-assign]
    w.http = Status.FAILED
    with pytest.raises(RuntimeError):
        client.post("/api/monitoring/checks/run", headers=operator)
    core.audit.append = original  # type: ignore[method-assign]
    # Nothing was stored and nothing was announced.
    assert client.get("/api/monitoring/status", headers=operator).json()["counts"]["failed"] == 0
    assert w.events == []
    assert w.mails == []


# -- health and the reception -------------------------------------------------------------


def test_health_follows_the_open_incidents(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    service = monitoring.Service(core, monitoring.Settings(registry=w.root / "monitoring.toml"))
    assert service.health().status is Health.OK
    # Only a severity 2 incident (the silent push check): a warning.
    client.post("/api/monitoring/checks/run", headers=operator)
    w.now += timedelta(seconds=60)
    client.post("/api/monitoring/checks/run", json={"check": "web-app.backup"}, headers=operator)
    assert service.health().status is Health.WARNING
    # Then the severity 1 check fails: down.
    w.http = Status.FAILED
    for _ in range(2):
        w.now += timedelta(seconds=60)
        client.post("/api/monitoring/checks/run", json={"check": "web-app.http"}, headers=operator)
    assert service.health().status is Health.DOWN
    viewer = person(core, "viewer", {"role": "viewer"})
    rows = client.get("/api/ui/reception", headers=viewer).json()
    row = next(r for r in rows if r["domain"] == "monitoring")
    assert row["status"] == "down"
    assert client.get("/health").json()["status"] == "warning"


def told(service: monitoring.Service) -> tuple[Health, str]:
    found = service.health()
    return found.status, found.reason


def test_health_says_when_the_scheduled_run_stopped(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    service = monitoring.Service(core, w.settings)
    # The timer was never started: not set up yet, which is no problem.
    assert told(service) == (Health.OK, "the scheduled run never ran")
    assert client.get("/health").json()["status"] == "ok"
    service.run()
    w.now += timedelta(minutes=10)
    assert told(service) == (Health.OK, "")
    w.now += timedelta(seconds=1)
    stopped = "the scheduled run stopped"
    assert told(service) == (Health.WARNING, stopped)
    answer = client.get("/health")
    assert (answer.status_code, answer.json()["status"]) == (200, "warning")
    # Incidents keep their own weight, and the reason names both.
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    for _ in range(2):
        w.now += timedelta(seconds=60)
        client.post("/api/monitoring/checks/run", json={"check": "web-app.http"}, headers=operator)
    found = service.health()
    assert found.status is Health.DOWN
    assert found.reason == f"1 incident(s) of severity 1 open; {stopped}"
    # The next scheduled run clears it.
    w.http = Status.HEALTHY
    for _ in range(3):
        w.now += timedelta(seconds=60)
        service.run()
    assert stopped not in service.health().reason


def test_a_stopped_run_does_not_matter_without_checks(tmp_path: Path) -> None:
    w, core = build(tmp_path)
    try:
        service = monitoring.Service(core, w.settings)
        service.run()
        w.now += timedelta(days=1)
        assert service.health().status is Health.WARNING
        # Nothing is watched any more: the registry holds no checks, or there is none.
        (tmp_path / "monitoring.toml").write_text("")
        assert told(monitoring.Service(core, w.settings)) == (Health.OK, "")
    finally:
        core.store.close()


def test_without_a_registry_health_is_ok_and_nothing_runs(tmp_path: Path) -> None:
    _w, core = build(tmp_path, registry=None)
    client = TestClient(create_app(core))
    try:
        operator = person(core, "operator", {"role": "monitoring-operator"})
        report = client.get("/api/monitoring/status", headers=operator).json()
        assert report["configured"] is False
        assert report["tree"] == []
        domain = next(d for d in core.domains if d.name == "monitoring")
        assert domain.health is not None
        health = domain.health(core)
        assert (health.status, health.reason) == (Health.OK, "no registry")
        assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 409
        viewer = person(core, "viewer", {"role": "viewer"})
        rows = client.get("/api/ui/reception", headers=viewer).json()
        assert any(r["domain"] == "monitoring" for r in rows)
    finally:
        core.store.close()


def test_a_broken_registry_is_a_warning_and_a_503(tmp_path: Path) -> None:
    _w, core = build(tmp_path, registry="[[system]]\nid = 'Bad Id'\nkind = 'machine'\n")
    client = TestClient(create_app(core))
    try:
        operator = person(core, "operator", {"role": "monitoring-operator"})
        assert client.get("/api/monitoring/status", headers=operator).status_code == 503
        domain = next(d for d in core.domains if d.name == "monitoring")
        assert domain.health is not None
        assert domain.health(core).status is Health.WARNING
    finally:
        core.store.close()


def test_the_registry_is_read_afresh_on_every_call(tmp_path: Path) -> None:
    _w, core = build(tmp_path)
    client = TestClient(create_app(core))
    try:
        operator = person(core, "operator", {"role": "monitoring-operator"})
        assert len(client.get("/api/monitoring/status", headers=operator).json()["tree"]) == 1
        (tmp_path / "monitoring.toml").write_text(
            REGISTRY + '\n[[system]]\nid = "net-b"\nkind = "network"\n'
        )
        assert len(client.get("/api/monitoring/status", headers=operator).json()["tree"]) == 2
    finally:
        core.store.close()


def test_the_texts_exist_in_both_languages(world: tuple[World, Core, TestClient]) -> None:
    _, core, client = world
    viewer = person(core, "viewer", {"role": "viewer"})
    en = client.get("/api/ui/i18n/en", headers=viewer).json()
    nl = client.get("/api/ui/i18n/nl", headers=viewer).json()
    domain = next(d for d in core.domains if d.name == "monitoring")
    keys = [a.label for a in domain.actions] + [r.label for r in domain.roles]
    for key in keys:
        assert key in en
        assert key in nl


# -- review fixes -------------------------------------------------------------------------


def test_two_runs_that_overlap_apply_a_check_once(world: tuple[World, Core, TestClient]) -> None:
    w, core, _ = world
    w.http = Status.FAILED
    first = monitoring.Service(core, w.settings).measure("web-app.http")
    second = monitoring.Service(core, w.settings).measure("web-app.http")
    svc = monitoring.Service(core, w.settings)
    with core.store.atomic():
        assert len(svc.apply(first)) == 1
    with core.store.atomic():
        assert svc.apply(second) == []
    assert svc.incidents("open") == []  # one failure is not an incident


def test_a_mail_that_fails_in_an_unexpected_way_is_retried(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED

    w.mail_explodes = True
    run_twice(w, client, operator)
    ledger = monitoring.Service(core, w.settings).ledger
    assert [n.kind for n in ledger.pending_notices()] == ["opened"]  # kept for the next run
    w.mail_explodes = False
    w.now += timedelta(seconds=60)
    assert client.post("/api/monitoring/checks/run", headers=operator).json()["mail"] == "sent"


def test_a_big_push_body_is_refused_before_parsing(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.nightly/observations"
    big = w.push()
    big["summary"] = {"en": "x" * 20000, "nl": ""}
    assert client.post(url, json=big, headers=admin).status_code == 413
    junk = client.post(url, content=b"{" * 20000, headers={**admin, "Content-Type": "text/plain"})
    assert junk.status_code == 413
    assert client.post(url, content=b"not json", headers=admin).status_code == 422
    assert client.post(url, content=b"[1]", headers=admin).status_code == 422
    assert client.post(url, json=w.push(), headers=admin).status_code == 200


def test_pushed_observations_keep_a_distance_per_check(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.nightly/observations"
    assert client.post(url, json=w.push(), headers=admin).status_code == 200
    w.now += timedelta(seconds=5)
    too_soon = client.post(url, json=w.push(), headers=admin)
    assert too_soon.status_code == 429
    assert too_soon.headers["Retry-After"] == "355"  # interval 3600 s: one per 360 s
    other = "/api/monitoring/checks/web-app.backup/observations"
    assert client.post(other, json=w.push(), headers=admin).status_code == 200  # other check
    w.now += timedelta(seconds=355)
    assert client.post(url, json=w.push(), headers=admin).status_code == 200


def test_overflowing_values_are_a_400_not_a_500(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.nightly/observations"
    for change in (
        {"metrics": {"m": 10**400}},
        {"fresh_for_seconds": 1e999},
        {"observed_at": "0001-01-01T00:00:00+00:00"},
    ):
        raw = json.dumps({**w.push(), **change}).encode()  # 1e999 is written as Infinity
        answer = client.post(url, content=raw, headers={**admin, "Content-Type": "text/plain"})
        assert answer.status_code == 400, change


# -- second review round ------------------------------------------------------------------

QUIET_REGISTRY = REGISTRY.replace("severity = 1", "severity = 2", 1)
NIGHT = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # 00:30 in Amsterdam: quiet hours


def test_a_reserved_source_is_refused_and_cannot_dodge_the_spacing(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    admin = person(core, "admin", {"role": "admin"})
    url = "/api/monitoring/checks/web-app.nightly/observations"
    for source in ("monitoring.silence", "argos.silence"):
        body = {**w.push(), "source": source}
        answer = client.post(url, json=body, headers=admin)
        assert answer.status_code == 400
        assert "reserved" in answer.json()["detail"]
    assert client.post(url, json=w.push(), headers=admin).status_code == 200
    # The same date again, at once: spaced by the time the domain received it.
    again = client.post(url, json=w.push(), headers=admin)
    assert again.status_code == 429
    assert int(again.headers["Retry-After"]) >= 1
    # A later receipt is fine even with the identical timestamp, and a sender cannot claim
    # to be generated by the domain.
    body = w.push()
    w.now += timedelta(seconds=400)
    assert client.post(url, json={**body, "generated": True}, headers=admin).status_code == 200
    svc = monitoring.Service(core, w.settings)
    latest = svc.ledger.latest("web-app.nightly")
    assert latest is not None
    assert latest.generated is False


def test_generated_observations_are_marked_structurally(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 200
    ledger = monitoring.Service(core, w.settings).ledger
    for check in ("web-app.http", "web-app.backup"):  # a pull result and a note of silence
        latest = ledger.latest(check)
        assert latest is not None
        assert latest.generated is True


def test_the_open_problems_are_told_for_whoever_missed_one(
    world: tuple[World, Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    svc = monitoring.Service(core, w.settings)
    told: list[list[str]] = []
    core.events.subscribe(
        "monitoring.incidents.checked", lambda e: told.append([o["check"] for o in e.data["open"]])
    )
    svc.tell_open("operator:cli")
    w.http = Status.FAILED
    run_twice(w, client, operator)
    svc.tell_open("operator:cli")
    assert (told[0], "web-app.http" in told[1]) == ([], True)
    # A check that is not known gets no case, and does not count as over either.
    said: list[Any] = []
    core.events.subscribe("monitoring.incidents.checked", lambda e: said.append(e.data))
    svc.ledger.open_incident("gone.check", "web-app", 1, Status.FAILED, w.now)
    svc.tell_open("operator:cli")
    assert "gone.check" in said[0]["checks"]
    assert "gone.check" not in {o["check"] for o in said[0]["open"]}
    assert all(set(o["summary"]) == {"en", "nl"} for o in said[0]["open"])
    # A list that is cut off says nothing about what is gone.
    monkeypatch.setattr("mvd.monitoring.service.MOST_OPEN", 1)
    svc.tell_open("operator:cli")
    assert len(told) == 3


def test_a_mail_failure_cannot_undo_a_close_that_happened_meanwhile(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    svc = monitoring.Service(core, w.settings)

    def close_meanwhile() -> None:
        # Another request closes the incident while the mail is on its way.
        w.before_send = None
        svc.close_incident(1, "fixed by hand", "person:other")
        w.mail_fails = True

    w.before_send = close_meanwhile
    run_twice(w, client, operator)
    state = svc.ledger.state("web-app.http")
    assert state.incident_open is False
    assert svc.ledger.incident(1) is not None
    assert svc.incidents("open") == []
    # Only the notice stays queued, and it is free to be retried.
    assert [n.kind for n in svc.ledger.pending_notices()] == ["opened"]
    w.mail_fails = False
    w.http = Status.HEALTHY
    w.now += timedelta(seconds=60)
    assert client.post("/api/monitoring/checks/run", headers=operator).json()["mail"] == "sent"
    assert svc.ledger.pending_notices() == []


def test_two_senders_never_mail_the_same_notice(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    seen: list[int] = []
    svc = monitoring.Service(core, w.settings)

    def second_sender() -> None:
        w.before_send = None
        seen.append(
            len(
                svc.ledger.claim_notices(
                    [n.id for n in svc.ledger.pending_notices()], w.now, timedelta(minutes=10)
                )
            )
        )

    w.before_send = second_sender
    run_twice(w, client, operator)
    assert seen == [0]
    assert len(w.mails) == 1


def test_a_recovery_in_quiet_hours_is_delivered_after_them(tmp_path: Path) -> None:
    w, core = build(tmp_path, QUIET_REGISTRY)
    try:
        client = TestClient(create_app(core))
        operator = person(core, "operator", {"role": "monitoring-operator"})
        w.now = NIGHT
        w.http = Status.FAILED
        run_twice(w, client, operator)  # opens at night: queued, no mail
        w.http = Status.HEALTHY
        for _ in range(2):  # and recovers at night
            w.now += timedelta(seconds=60)
            client.post("/api/monitoring/checks/run", headers=operator)
        assert w.mails == []
        svc = monitoring.Service(core, w.settings)
        assert [n.kind for n in svc.ledger.pending_notices()] == ["opened", "recovered"]
        w.now = datetime(2026, 12, 12, 7, 30, tzinfo=UTC)  # 08:30: the quiet hours are over
        answer = client.post("/api/monitoring/checks/run", headers=operator).json()
        assert answer["mail"] == "sent"
        assert [i.mark for i in w.mails[0].items][:2] == ["bad", "ok"]
        assert svc.ledger.pending_notices() == []
    finally:
        core.store.close()


def test_every_authorised_run_attempt_is_audited_with_its_outcome(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    assert client.post("/api/monitoring/checks/run", headers=watcher).status_code == 403
    assert w.measured == []  # a refusal never touches the network
    # A monitor that blows up is isolated: the pass goes on with an unknown observation.
    settings = monitoring.Settings(
        registry=w.settings.registry if w.settings else None,
        pull={
            "http": PullType(lambda c, n: (_ for _ in ()).throw(ValueError("x")), lambda c: None)
        },
        clock=lambda: w.now,
        environ={},
    )
    core2 = build_core(
        core.store.path.parent,
        domains=[monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS],
    )
    try:
        client2 = TestClient(create_app(core2))
        # The runner turns the failing monitor into an unknown observation: the pass goes on.
        answer = client2.post("/api/monitoring/checks/run", headers=operator)
        assert answer.status_code == 200
        http = next(o for o in answer.json()["outcomes"] if o["check"] == "web-app.http")
        assert http["status"] == "unknown"
        # An unknown check is refused after the attempt was recorded.
        missing = client2.post(
            "/api/monitoring/checks/run", json={"check": "nope"}, headers=operator
        )
        assert missing.status_code == 404
    finally:
        core2.store.close()
    runs = [e for e in core.audit.entries() if e.action == "monitoring.check.run"]
    assert [e.outcome for e in runs] == ["denied", "ok", "ok", "ok", "failed"]


# -- history ------------------------------------------------------------------------------


def test_history_shows_uptime_per_day_response_times_and_latest(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    client.post("/api/monitoring/checks/run", headers=operator)
    w.now += timedelta(seconds=60)
    w.http, w.response_ms = Status.FAILED, 900.0
    client.post("/api/monitoring/checks/run", headers=operator, json={"check": "web-app.http"})
    # The machine includes the service under it, and its checks.
    answer = client.get("/api/monitoring/systems/server-a/history", headers=watcher)
    assert answer.status_code == 200
    history = answer.json()
    where = (history["id"], history["kind"], history["parent"])
    assert where == ("server-a", "machine", "home-net")
    assert history["checks"] == ["web-app.backup", "web-app.http", "web-app.nightly"]
    assert len(history["days"]) == 90
    today = history["days"][-1]
    # Two http answers and the two push checks' silence: one failure on the day.
    assert (today["day"], today["status"], today["failed"]) == ("2026-12-11", "failed", 1)
    assert history["days"][0]["status"] == "none"
    assert history["response_check"] == "web-app.http"
    assert [r["ms"] for r in history["response"]] == [120.0, 900.0]
    assert history["slow_ms"] == 3000
    assert history["latest"][0]["check"] == "web-app.http"
    assert history["latest"][0]["status"] == "failed"
    assert history["uptime"] is not None
    assert 0 < history["uptime"] < 100


def test_day_counts_outlive_the_observations(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    client.post("/api/monitoring/checks/run", headers=operator, json={"check": "web-app.http"})
    w.now += timedelta(days=40)
    client.post("/api/monitoring/checks/run", headers=operator, json={"check": "web-app.http"})
    history = client.get("/api/monitoring/systems/web-app/history", headers=operator).json()
    by_day = {d["day"]: d for d in history["days"]}
    # The observation of 40 days ago is pruned (30 days), its day count is not.
    assert by_day["2026-12-11"]["measured"] >= 1
    assert by_day["2026-12-11"]["status"] == "healthy"
    with core.store.reading() as conn:
        oldest = conn.execute("SELECT MIN(observed_at) FROM monitoring_observation").fetchone()[0]
    assert oldest > "2026-12-12"
    # And day counts go after 400 days.
    w.now += timedelta(days=400)
    client.post("/api/monitoring/checks/run", headers=operator, json={"check": "web-app.http"})
    with core.store.reading() as conn:
        days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM monitoring_daily")]
    assert "2026-12-11" not in days


def test_history_needs_the_status_grant_and_a_known_system(
    world: tuple[World, Core, TestClient],
) -> None:
    _, core, client = world
    nobody = person(core, "nobody")
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    base = "/api/monitoring/systems"
    assert client.get(f"{base}/web-app/history", headers=nobody).status_code == 403
    assert client.get(f"{base}/no-such/history", headers=watcher).status_code == 404
    assert client.get(f"{base}/Bad%20Id/history", headers=watcher).status_code == 404


def test_the_timeline_lists_openings_and_closings_of_the_last_week(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    w.http = Status.HEALTHY
    for _ in range(2):
        w.now += timedelta(seconds=60)
        client.post("/api/monitoring/checks/run", headers=operator, json={"check": "web-app.http"})
    timeline = client.get("/api/monitoring/status", headers=operator).json()["timeline"]
    http = [e for e in timeline if e["check"] == "web-app.http"]
    assert [e["event"] for e in http] == ["recovered", "opened"]
    assert http[0]["system_name"] == "Example web app"
    assert http[0]["status"] == "healthy"
    assert http[1]["status"] == "failed"
    # Five days on, only the recovery is still inside the week.
    w.now += timedelta(days=5)
    w.http = Status.FAILED
    run_twice(w, client, operator)
    incident = next(
        i
        for i in client.get("/api/monitoring/incidents", headers=operator).json()
        if i["check"] == "web-app.http"
    )
    w.now += timedelta(seconds=60)
    closed = client.post(
        f"/api/monitoring/incidents/{incident['id']}/close",
        headers=operator,
        json={"reason": "known outage"},
    )
    assert closed.status_code == 200, closed.text
    w.now += timedelta(days=3)
    later = client.get("/api/monitoring/status", headers=operator).json()["timeline"]
    http = [e for e in later if e["check"] == "web-app.http"]
    # A closing by hand is no recovery, and the first incident's opening fell out of the week.
    assert [(e["event"], e["status"]) for e in http] == [
        ("closed", None),
        ("opened", "failed"),
    ]
    # After a week they drop off.
    w.now += timedelta(days=8)
    later = client.get("/api/monitoring/status", headers=operator).json()["timeline"]
    assert [e for e in later if e["check"] == "web-app.http"] == []


def test_the_timeline_keeps_the_status_an_incident_opened_with(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.DEGRADED
    run_twice(w, client, operator)
    w.http = Status.FAILED
    run_twice(w, client, operator)
    report = client.get("/api/monitoring/status", headers=operator).json()
    incident = next(i for i in report["incidents"] if i["check"] == "web-app.http")
    assert incident["status"] == "failed"
    opened = [e for e in report["timeline"] if e["check"] == "web-app.http"]
    assert [(e["event"], e["status"]) for e in opened] == [("opened", "degraded")]


# -- data for the page for people (plan step 1a) ------------------------------------------


def test_the_status_says_when_the_scheduled_run_last_went_through(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    status = client.get("/api/monitoring/status", headers=watcher).json()
    assert status["last_run_at"] is None
    assert status["runner_stopped"] is True  # there are checks and no run ever went through
    service = monitoring.Service(core, w.settings)
    service.run()
    status = client.get("/api/monitoring/status", headers=watcher).json()
    assert status["last_run_at"] == "2026-12-11T12:00:00Z"
    assert status["last_checked_at"] == "2026-12-11T12:00:00Z"
    assert status["runner_stopped"] is False
    # A pass with nothing due still beats; only a stopped runner goes quiet.
    w.now += timedelta(seconds=30)
    service.run()
    w.now += timedelta(minutes=9)
    assert client.get("/api/monitoring/status", headers=watcher).json()["runner_stopped"] is False
    w.now += timedelta(minutes=2)
    status = client.get("/api/monitoring/status", headers=watcher).json()
    assert status["runner_stopped"] is True
    assert status["last_run_at"] == "2026-12-11T12:00:30Z"
    assert status["mail"] == "configured"


def test_checks_name_their_target_and_interval_never_the_whole_address(
    world: tuple[World, Core, TestClient],
) -> None:
    _, core, client = world
    watcher = person(core, "watcher", {"role": "monitoring-watcher"})
    tree = client.get("/api/monitoring/status", headers=watcher).json()["tree"]
    service = tree[0]["children"][0]["children"][0]
    by_id = {c["id"]: c for c in service["checks"]}
    assert by_id["web-app.http"]["target"] == "app.example.test"
    assert by_id["web-app.http"]["via"] is None
    assert by_id["web-app.http"]["interval_seconds"] == 60
    assert by_id["web-app.backup"]["target"] is None


def test_an_incident_tells_what_is_wrong_and_whether_mail_went(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    rows = client.get("/api/monitoring/incidents", headers=operator).json()
    row = next(r for r in rows if r["check"] == "web-app.http")
    assert row["summary"] == {"en": "Answer is failed", "nl": "Antwoord is failed"}
    assert row["type"] == "http"
    assert row["target"] == "app.example.test"
    assert row["mail"] == "configured"
    assert row["notified_at"] is not None
    assert row["held_until"] is None
    one = client.get(f"/api/monitoring/incidents/{row['id']}", headers=operator).json()
    events = [e["event"] for e in one["course"]]
    assert events == ["first_bad", "opened", "mailed"]
    assert client.get("/api/monitoring/incidents/999", headers=operator).status_code == 404
    nobody = person(core, "nobody")
    assert client.get(f"/api/monitoring/incidents/{row['id']}", headers=nobody).status_code == 403


def test_a_held_notice_says_until_when(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.now = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # 00:30 in Amsterdam
    url = "/api/monitoring/checks/web-app.backup/observations"
    reporter = person(core, "reporter", {"role": "admin"})
    for _ in range(2):
        sent = client.post(url, json=w.push(status=Status.FAILED), headers=reporter)
        assert sent.status_code == 200, sent.text
        w.now += timedelta(seconds=400)  # one report per 360 seconds
    rows = client.get("/api/monitoring/incidents", headers=operator).json()
    row = next(r for r in rows if r["check"] == "web-app.backup")
    assert row["notified_at"] is None
    assert row["held_until"] == "2026-12-12T07:00:00Z"  # 08:00 in Amsterdam


def test_without_mail_nothing_claims_a_mail_went(tmp_path: Path) -> None:
    w, core = build(tmp_path, mail=False)
    client = TestClient(create_app(core))
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    row = client.get("/api/monitoring/incidents", headers=operator).json()[0]
    assert row["mail"] == "missing"
    assert row["notified_at"] is None
    course = client.get(f"/api/monitoring/incidents/{row['id']}", headers=operator).json()
    events = [e["event"] for e in course["course"]]
    assert "mailed" not in events
    assert "not_mailed" in events
    core.store.close()


def test_a_mail_that_went_stays_told_when_mail_is_removed_later(
    world: tuple[World, Core, TestClient],
) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    assert w.settings is not None
    environ = w.settings.environ
    assert isinstance(environ, dict)
    environ.clear()  # mail is taken away after the notice went out
    row = next(
        r
        for r in client.get("/api/monitoring/incidents", headers=operator).json()
        if r["check"] == "web-app.http"
    )
    assert row["mail"] == "missing"
    assert row["notified_at"] is not None
    one = client.get(f"/api/monitoring/incidents/{row['id']}", headers=operator).json()
    assert "mailed" in [e["event"] for e in one["course"]]


def test_an_ended_incident_keeps_what_was_wrong(world: tuple[World, Core, TestClient]) -> None:
    w, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    w.http = Status.FAILED
    run_twice(w, client, operator)
    w.http = Status.HEALTHY
    w.now += timedelta(seconds=60)
    assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 200
    still = client.get("/api/monitoring/incidents", headers=operator).json()
    for row in (r for r in still if r["check"] == "web-app.http"):
        # One good reading does not close it yet, and does not hide what went wrong.
        assert row["summary"]["en"] == "Answer is failed"
    for _ in range(3):
        w.now += timedelta(seconds=60)
        assert client.post("/api/monitoring/checks/run", headers=operator).status_code == 200
    closed = client.get("/api/monitoring/incidents?state=closed", headers=operator).json()
    row = next(r for r in closed if r["check"] == "web-app.http")
    assert row["summary"] == {"en": "Answer is failed", "nl": "Antwoord is failed"}
    assert row["first_bad_at"] <= row["opened_at"]
    # Observations are pruned after 30 days; what was wrong stays with the incident.
    assert w.settings is not None
    ledger = monitoring.Service(core, w.settings).ledger
    ledger.prune(w.now + timedelta(days=60))
    closed = client.get("/api/monitoring/incidents?state=closed", headers=operator).json()
    row = next(r for r in closed if r["check"] == "web-app.http")
    assert row["summary"] == {"en": "Answer is failed", "nl": "Antwoord is failed"}


def test_history_says_since_when_it_measures(world: tuple[World, Core, TestClient]) -> None:
    _, core, client = world
    operator = person(core, "operator", {"role": "monitoring-operator"})
    history = client.get("/api/monitoring/systems/web-app/history", headers=operator).json()
    assert history["first_measured_at"] is None
    client.post("/api/monitoring/checks/run", headers=operator)
    history = client.get("/api/monitoring/systems/web-app/history", headers=operator).json()
    assert history["first_measured_at"] == "2026-12-11"
