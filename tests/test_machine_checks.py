"""Checks a machine's own agent measures (issue #54), through the real app: which checks an
agent gets, what it may report, incidents, silence and the audit. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvd_agent import vault
from mvd_agent.checks import snmp
from strong import strong_headers

from mvd import monitoring
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.context import Core
from mvd.core.events import Event
from mvd.core.identity import Kind
from mvd.monitoring.monitors import agent
from mvd.monitoring.registry import RegistryError

REGISTRY = """
[[system]]
id = "box-a"
kind = "machine"

[[system]]
id = "box-b"
kind = "machine"

[[check]]
id = "a.disk"
system = "box-a"
type = "disk"
via = "server-a"
interval_seconds = 60
path = "/srv"

[[check]]
id = "b.disk"
system = "box-b"
type = "disk"
via = "server-b"
interval_seconds = 60
"""


@dataclass
class World:
    core: Core
    client: TestClient
    settings: monitoring.Settings
    file: Path
    agent: dict[str, str] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    now: datetime = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)

    def send(self, *results: dict[str, Any]) -> Any:
        return self.client.post(
            "/api/system/agent/checks", json={"results": list(results)}, headers=self.agent
        )

    def audited(self) -> list[str]:
        return [e.target for e in self.core.audit.entries() if e.action == "system.agent.report"]


def result(check: str = "a.disk", status: str = "healthy", **more: Any) -> dict[str, Any]:
    body = {"check": check, "status": status, "summary_en": "Disk", "summary_nl": "Schijf"}
    return {**body, "metrics": {"used_percent": 42.0}, **more}


def enrol(core: Core, client: TestClient, machine: str) -> dict[str, str]:
    who = core.identities.add(f"admin-{machine}", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="system.machine.manage")
    auth = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    code = client.post("/api/system/machines", json={"name": machine}, headers=auth).json()["code"]
    body = {"machine": machine, "code": code, "version": "0.1"}
    token = client.post("/api/system/agent/enrol", json=body).json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    file = tmp_path / "monitoring.toml"
    file.write_text(REGISTRY)
    box: list[World] = []
    settings = monitoring.Settings(registry=file, clock=lambda: box[0].now, environ={})
    domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS]
    core = build_core(tmp_path / "data", domains=domains)
    client = TestClient(create_app(core))
    world = World(core, client, settings, file)
    box.append(world)
    world.agent = enrol(core, client, "server-a")
    core.events.subscribe("*", world.events.append)
    yield world
    core.store.close()


def latest(world: World, check: str = "a.disk") -> Any:
    return monitoring.Service(world.core, world.settings).ledger.latest(check)


def test_an_agent_gets_only_the_checks_of_its_own_machine(world: World) -> None:
    got = world.client.get("/api/system/agent/desired", headers=world.agent).json()
    assert got["checks"] == [
        {"id": "a.disk", "type": "disk", "interval_seconds": 60, "settings": {"path": "/srv"}}
    ]
    assert "file" in got  # the routes are still there


def test_a_broken_or_missing_registry_never_stops_the_routes(world: World) -> None:
    for text in ("not toml [", None):
        world.file.unlink(missing_ok=True)
        if text is not None:
            world.file.write_text(text)
        got = world.client.get("/api/system/agent/desired", headers=world.agent)
        assert got.status_code == 200
        assert got.json()["checks"] == []
        assert world.send(result()).json() == {"answers": {"a.disk": "unknown_check"}}


def test_a_result_is_stored_with_facts_only_mvd_decides(world: World) -> None:
    assert world.send(result()).json() == {"answers": {"a.disk": "ok"}}
    found = latest(world)
    assert (found.resource_id, found.source) == ("box-a", "agent.disk")
    assert found.observed_at == world.now
    assert found.fresh_for_seconds == 180
    assert found.metrics == {"used_percent": 42.0}
    assert found.generated is False


def test_an_agent_cannot_report_for_another_machine_or_an_unknown_check(world: World) -> None:
    answers = world.send(result("b.disk"), result("no.such")).json()["answers"]
    assert answers == {"b.disk": "unknown_check", "no.such": "unknown_check"}
    assert latest(world, "b.disk") is None


def test_only_a_machine_agent_reports(world: World) -> None:
    who = world.core.identities.add("someone", Kind.PERSON)
    world.core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    token = world.core.identities.issue_token(who.id, "t")[1]
    answer = world.client.post(
        "/api/system/agent/checks",
        json={"results": [result()]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 403
    assert world.client.post("/api/system/agent/checks", json={}).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"results": []},
        {"results": [{**result(), "source": "monitoring.silence"}]},
        {"results": [result(status="fine")]},
        {"results": [result(summary_en="x" * 501)]},
        {"results": [result()] * 101},
    ],
)
def test_a_report_with_an_unknown_shape_is_refused(world: World, body: dict[str, Any]) -> None:
    answer = world.client.post("/api/system/agent/checks", json=body, headers=world.agent)
    assert answer.status_code == 400
    assert latest(world) is None


def test_too_large_a_report_is_refused(world: World) -> None:
    answer = world.client.post(
        "/api/system/agent/checks", content=b" " * (257 * 1024), headers=world.agent
    )
    assert answer.status_code == 400


def test_one_bad_result_does_not_lose_the_others(world: World) -> None:
    extra = REGISTRY + REGISTRY.split("[[check]]")[1].join(["\n[[check]]", ""]).replace(
        "a.disk", "a.data"
    )
    world.file.write_text(extra)
    answers = world.send(result(summary_en="two\nlines"), result("a.data")).json()["answers"]
    assert answers == {"a.disk": "invalid", "a.data": "ok"}


def test_results_keep_their_distance(world: World) -> None:
    assert world.send(result()).json()["answers"] == {"a.disk": "ok"}
    world.now += timedelta(seconds=5)
    assert world.send(result(status="failed")).json()["answers"] == {"a.disk": "too_soon"}
    assert latest(world).status.value == "healthy"


def test_two_bad_results_open_an_incident_and_two_good_ones_close_it(world: World) -> None:
    for status in ("failed", "failed", "healthy", "healthy"):
        world.send(result(status=status))
        world.now += timedelta(seconds=60)
    names = [e.name for e in world.events if e.name.startswith("monitoring.")]
    assert names == [
        "monitoring.incident.opened",
        "monitoring.incident.closed",
    ]


def test_only_results_that_change_something_are_audited(world: World) -> None:
    before = len(world.audited())
    counts = []
    for status in ("healthy", "healthy", "failed", "failed", "failed", "healthy", "healthy"):
        world.send(result(status=status))
        world.now += timedelta(seconds=60)
        counts.append(len(world.audited()) - before)
    # first; same; changed; opens the incident; same; changed; closes the incident
    assert counts == [1, 1, 2, 3, 3, 4, 5]
    assert "a.disk" not in "".join(world.audited())


def test_the_audit_says_what_happened(world: World) -> None:
    for status in ("failed", "failed"):
        world.send(result(status=status), result("no.such"))
        world.now += timedelta(seconds=60)
    assert "checks=2 not_healthy=1 refused=1 events=opened" in world.audited()[-1]


def test_a_mail_server_that_fails_never_reaches_the_agent(tmp_path: Path) -> None:
    file = tmp_path / "monitoring.toml"
    file.write_text(REGISTRY)
    (tmp_path / "pw").write_text("pw\n")
    sends: list[int] = []
    environ = {
        "MVD_MONITORING_SMTP_HOST": "smtp.example.test",
        "MVD_MONITORING_SMTP_USER": "alerts@example.test",
        "MVD_MONITORING_MAIL_SENDER": "alerts@example.test",
        "MVD_MONITORING_MAIL_RECIPIENT": "owner@example.test",
        "MVD_MONITORING_SMTP_PASSWORD_FILE": str(tmp_path / "pw"),
    }
    now = [datetime(2026, 12, 11, 12, 0, tzinfo=UTC)]
    settings = monitoring.Settings(
        registry=file, clock=lambda: now[0], environ=environ, send=lambda m, c: sends.append(1)
    )
    domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS]
    core = build_core(tmp_path / "data", domains=domains)
    client = TestClient(create_app(core))
    agent = enrol(core, client, "server-a")
    for _ in range(2):
        body = {"results": [result(status="failed")]}
        client.post("/api/system/agent/checks", json=body, headers=agent)
        now[0] += timedelta(seconds=60)
    assert sends == []  # the agent's request sends nothing
    monitoring.Service(core, settings).run("a.disk")
    assert sends == [1]  # the scheduled run does
    core.store.close()


def test_a_silent_agent_makes_the_check_unknown(world: World) -> None:
    service = monitoring.Service(world.core, world.settings)
    world.send(result())
    world.now += timedelta(seconds=120)
    assert service.run("a.disk")[0] == []  # still fresh
    world.now += timedelta(seconds=120)
    (outcome,) = service.run("a.disk")[0]
    assert outcome.observation.status.value == "unknown"
    assert outcome.observation.source == "monitoring.silence"


def test_a_removed_machine_cannot_report(world: World) -> None:
    world.core.identities.set_active(
        world.core.identities.by_name("machine.server-a").id,  # type: ignore[union-attr]
        False,
    )
    assert world.send(result()).status_code == 401


SNMP = """type = "snmp"
via = "server-a"
host = "router.example.test"
interfaces = ["wan"]
credential = "shared/network/router"
"""
CHECK = '[[system]]\nid = "s"\nkind = "machine"\n[[check]]\nid = "c"\nsystem = "s"\n'


@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        ('type = "disk"', "needs via"),
        ('type = "push"\nvia = "server-a"', "takes no via"),
        ('type = "tcp"\nhost = "h"\nport = 1\nvia = "server-a"', "takes no via"),
        ('type = "disk"\nvia = "Server A"', "name of a machine"),
        ('type = "disk"\nvia = "server-a"\ncommand = "df"', "unknown setting"),
        ('type = "disk"\nvia = "server-a"\npath = "srv"', "absolute path"),
        ('type = "disk"\nvia = "server-a"\npath = "/srv/../etc"', "absolute path"),
        ('type = "disk"\nvia = "server-a"\nwarn_percent = 95', "below fail_percent"),
        ('type = "memory"\nvia = "server-a"\nfail_percent = 101', "from 1 to 100"),
        ('type = "units"\nvia = "server-a"\nrequire = ["--all"]', "unit names"),
        ('type = "units"\nvia = "server-a"\nignore = "a.service"', "unit names"),
        ('type = "units"\nvia = "server-a"\nignore = ["a.timer", "a.timer"]', "each once"),
        ('type = "reboot"\nvia = "server-a"\ndays = 1', "unknown setting"),
        (SNMP.replace('via = "server-a"\n', ""), "needs via"),
        (SNMP + 'community = "public"', "unknown setting 'community'"),
        (SNMP + 'version = "2c"', "unknown setting 'version'"),
        (SNMP.replace("router.example.test", "user@router"), "plain host name"),
        (SNMP + "port = 0", "from 1 to 65535"),
        (SNMP.replace('["wan"]', "[]"), "interfaces must be"),
        (SNMP.replace('["wan"]', '["wan", "wan"]'), "each once"),
        (SNMP.replace("shared/network/router", "synthetic-secret"), "must be a vault item"),
        (SNMP + 'auth_protocol = "md5"', "auth_protocol must be one of"),
        (SNMP + "max_errors_per_minute = 0", "above 0"),
        (SNMP + "max_errors_per_minute = 1" + 400 * "0", "above 0"),
        (SNMP + 'max_errors_per_minute = "10"', "above 0"),
        (SNMP + "timeout_seconds = nan", "above 0"),
        (SNMP + "timeout_seconds = 16", "at most 15"),
    ],
)
def test_wrong_settings_are_refused_when_the_registry_loads(
    tmp_path: Path, lines: str, problem: str
) -> None:
    file = tmp_path / "r.toml"
    file.write_text(CHECK + lines + "\n")
    with pytest.raises(RegistryError, match=problem):
        monitoring.load_registry(file)


def test_a_wrong_vault_reference_is_not_repeated(tmp_path: Path) -> None:
    file = tmp_path / "r.toml"
    file.write_text(CHECK + SNMP.replace("shared/network/router", "synthetic-secret"))
    with pytest.raises(RegistryError) as raised:
        monitoring.load_registry(file)
    assert "synthetic-secret" not in str(raised.value)


def test_the_agent_and_mvd_agree_on_the_settings_of_snmp() -> None:
    assert agent.SNMP_KEYS == snmp.KEYS
    assert agent.SNMP_AUTH == snmp.AUTH
    assert agent.SNMP_MAX_PORTS == snmp.MAX_PORTS
    assert agent.SNMP_MAX_TIMEOUT == snmp.MAX_TIMEOUT
    assert agent.PORT_NAME.pattern == snmp.PORT_NAME.pattern
    assert agent.MAX_REFERENCE_PART == vault.MAX_PART


# -- measured while MVD was away (issue 159) ------------------------------------------------


def late(world: World, *results: dict[str, Any]) -> Any:
    return world.client.post(
        "/api/system/agent/checks/late", json={"results": list(results)}, headers=world.agent
    )


def test_late_results_are_history_and_open_no_incident(world: World) -> None:
    old = [result("a.disk", "failed") | {"age_seconds": age} for age in (900, 600, 300)]
    world.now -= timedelta(seconds=1200)
    world.send(result("a.disk", "healthy"))
    world.now += timedelta(seconds=1200)
    assert late(world, *old).json() == {"stored": 0}  # nothing newer is known yet
    world.send(result("a.disk", "healthy"))
    before = len(world.events)
    # A result of another machine's check, and one that comes twice, are not stored.
    other = result("b.disk", "failed") | {"age_seconds": 600}
    assert late(world, *old, other).json() == {"stored": 3}
    assert late(world, *old).json() == {"stored": 0}
    assert len(world.events) == before
    with world.core.store.reading() as conn:
        (incidents,) = conn.execute("SELECT count(*) FROM monitoring_incident").fetchone()
        (newest,) = conn.execute(
            "SELECT status FROM monitoring_observation ORDER BY observed_at DESC"
        ).fetchone()
    assert (incidents, newest) == (0, "healthy")
    # Nor between two results MVD has, or as the newest: no gap, no history.
    close = [result("a.disk", "failed") | {"age_seconds": age} for age in (1800, 590, 11, 0)]
    assert late(world, *close).json() == {"stored": 0}
    # A little slower than asked is no silence either.
    world.now += timedelta(seconds=120)
    world.send(result("a.disk", "healthy"))
    assert late(world, result("a.disk") | {"age_seconds": 60}).json() == {"stored": 0}
    ledger = monitoring.Service(world.core, world.settings).ledger
    assert ledger.last_bad_until("a.disk", world.now.isoformat()) is None
    # The next result of now is judged as usual.
    world.now += timedelta(seconds=60)
    assert world.send(result("a.disk", "healthy")).json()["answers"] == {"a.disk": "ok"}


@pytest.mark.parametrize("age", [-1, 8 * 86400, "1", None])
def test_a_late_result_needs_a_fitting_age(world: World, age: object) -> None:
    assert late(world, result("a.disk", "healthy") | {"age_seconds": age}).status_code == 400
    assert world.client.post("/api/system/agent/checks/late", json={}).status_code == 401
