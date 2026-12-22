"""The registry in the database (plan step 16): the one-time import keeps every check with its
history, the database then decides instead of the file, and the export gives the file back.
Synthetic data only; the network and the clock are fakes."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd import cli, monitoring
from mvd.app import DOMAINS, build_core, create_app, system_export
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE
from mvd.monitoring.catalog import AlreadyInDatabase, Catalog, OtherList
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import PULL, PullType, known_types
from mvd.monitoring.registry import Check, Registry, RegistryError, System, dump, parse
from mvd.monitoring.service import Service

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
EN = {"MVD_LANG": "en"}
NL = {"MVD_LANG": "nl"}
EXAMPLE = Path(__file__).parent.parent / "examples" / "monitoring.toml"
# The child comes before its parent: the order in a file is free.
REGISTRY = """
[[system]]
id = "web-app"
kind = "service"
name = "Example \\"web\\" app"
parent = "server-a"

[[system]]
id = "server-a"
kind = "machine"
name = "Server A"

[[check]]
id = "web-app.http"
system = "web-app"
type = "http"
url = "https://app.example.test/health"
contains = "tab\\there \\\\ and é"
timeout_seconds = 2.5
interval_seconds = 60
severity = 1

[[check]]
id = "server-a.dns"
system = "server-a"
type = "dns"
host = "a.example.test"
expect = ["192.0.2.1", "192.0.2.2"]

[[check]]
id = "web-app.backup"
system = "web-app"
type = "push"
interval_seconds = 3600
"""
SMALLER = REGISTRY.split('[[check]]\nid = "server-a.dns"')[0]
BASE = "/api/monitoring/registry"


class World:
    def __init__(self, root: Path, registry: str | None = REGISTRY) -> None:
        self.now = T0
        self.status = Status.FAILED
        self.measured: list[str] = []
        self.file = root / "monitoring.toml"
        if registry is not None:
            self.file.write_text(registry, encoding="utf-8")
        self.settings = monitoring.Settings(
            registry=self.file if registry is not None else None,
            pull={
                **PULL,
                **{
                    name: PullType(self.measure, PULL[name].validate, PULL[name].fields)
                    for name in ("http", "dns")
                },
            },
            clock=lambda: self.now,
            environ={},
        )
        domains = [
            monitoring.domain(self.settings) if d.name == "monitoring" else d for d in DOMAINS
        ]
        self.core = build_core(root / "data", domains=domains)
        self.service = Service(self.core, self.settings)

    def measure(self, check: Check, now: datetime) -> Observation:
        self.measured.append(check.id)
        return Observation(check.system, "monitoring.test", now, 600, self.status, "Said", "Gezegd")

    def run(self, times: int = 1) -> None:
        for _ in range(times):
            self.service.run()
            self.now += timedelta(seconds=300)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    built = World(tmp_path)
    yield built
    built.core.store.close()


def person(core: Core, *patterns: str) -> Principal:
    who = core.identities.add(f"person-{len(core.identities.all())}", Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return who


def bearer(core: Core, who: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def signed_in(core: Core, who: Principal, *, strong: bool = True) -> TestClient:
    """A client in a fresh browser session of this person, started with a passkey."""
    client = TestClient(create_app(core), headers={"Origin": "http://testserver"})
    sid, _, _ = core.sessions.start(core.identities.issue_token(who.id, "session")[0])
    client.cookies.set(COOKIE, sid)
    if strong:
        make_strong(core, client)
    return client


# -- the import --------------------------------------------------------------------------


def test_until_the_import_the_file_decides(world: World) -> None:
    assert world.service.require_registry() == world.service.file_registry()
    assert world.service.registry_source() == "file"


def test_the_import_keeps_every_system_and_check_exactly(world: World) -> None:
    before = world.service.file_registry()
    assert before is not None
    report = world.service.import_registry("operator:cli")
    assert (report.systems, report.checks) == (2, 3)
    after = world.service.require_registry()
    assert after == before
    assert list(after.checks) == list(before.checks)  # also the order of measuring
    assert world.service.registry_source() == "database"


def test_history_and_open_incidents_stay_attached(world: World) -> None:
    world.run(2)
    before = world.service.status()
    assert len(before["incidents"]) == 2
    world.service.import_registry("operator:cli")
    assert world.service.status() == before
    world.status = Status.HEALTHY
    world.run(2)
    assert world.service.incidents("open") == []
    assert len(world.service.incidents("closed")) == 2


def test_after_the_import_the_file_is_ignored(world: World) -> None:
    world.service.import_registry("operator:cli")
    world.file.write_text("this is not toml", encoding="utf-8")
    world.run()
    assert sorted(world.measured) == ["server-a.dns", "web-app.http"]
    world.file.unlink()
    assert len(world.service.require_registry().checks) == 3


def test_a_second_import_is_refused(world: World) -> None:
    world.service.import_registry("operator:cli")
    with pytest.raises(AlreadyInDatabase):
        world.service.import_registry("operator:cli")
    assert len(world.service.require_registry().checks) == 3


def test_a_file_that_the_timer_does_not_use_is_refused(world: World) -> None:
    """The timer may read another file than the server: no check may stop or change
    silently, so the import takes only the list the last scheduled run used."""
    world.run()
    assert world.service.preview_import().same_as_last_run is True
    for other in (SMALLER, REGISTRY.replace("severity = 1", "severity = 3")):
        world.file.write_text(other, encoding="utf-8")
        assert world.service.preview_import().same_as_last_run is False
        with pytest.raises(OtherList):
            world.service.import_registry("operator:cli")
        assert world.service.registry_source() == "file"
    # Meant that way: the next scheduled run uses it, and then it can move.
    world.run()
    world.service.import_registry("operator:cli")
    assert world.service.require_registry().checks["web-app.http"].severity == 3


def test_after_an_upgrade_the_import_waits_for_the_first_run(world: World) -> None:
    world.run()
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE monitoring_runner SET registry = NULL")  # an older version's beat
    with pytest.raises(OtherList):
        world.service.import_registry("operator:cli")
    world.run()
    assert world.service.import_registry("operator:cli").checks == 3


def test_history_without_a_recorded_run_is_not_a_first_run(world: World) -> None:
    world.run()
    with world.core.store.transaction() as conn:
        conn.execute("DELETE FROM monitoring_runner")  # from before there was a heartbeat
    assert world.service.preview_import().same_as_last_run is False


def test_a_database_of_the_version_before_keeps_its_history(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.run(2)
    before = world.service.status()
    with world.core.store.transaction() as conn:
        for table in ("monitoring_check", "monitoring_system", "monitoring_registry"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("ALTER TABLE monitoring_runner DROP COLUMN registry")
        conn.execute("DELETE FROM mvd_schema WHERE schema_name = 'monitoring' AND version = 5")
    world.core.store.close()
    again = World(tmp_path)
    again.now = world.now
    try:
        assert again.service.registry_source() == "file"
        assert again.service.status() == before
    finally:
        again.core.store.close()


def test_a_setting_the_database_cannot_hold_is_refused(world: World) -> None:
    world.file.write_text(
        REGISTRY.replace("timeout_seconds = 2.5", "since = 2026-01-01"), encoding="utf-8"
    )
    with pytest.raises(RegistryError, match=r"web-app\.http"):
        world.service.import_registry("operator:cli")
    assert world.service.registry_source() == "file"


def test_an_unknown_type_in_the_database_does_not_stop_the_other_checks(world: World) -> None:
    """After going back to a version without this type, the rest is still measured."""
    world.service.import_registry("operator:cli")
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE monitoring_check SET type = 'later' WHERE id = 'server-a.dns'")
    world.run()
    assert world.measured == ["web-app.http"]
    found = world.service.ledger.latest("server-a.dns")
    assert found is not None
    assert found.status is Status.UNKNOWN
    assert "does not know" in found.summary_en


def test_an_empty_database_registry_counts_as_configured(world: World) -> None:
    Catalog(world.core.store).fill(Registry({}, {}), "test", T0)
    assert world.service.status()["configured"] is True
    assert world.service.require_registry().checks == {}


# -- the export --------------------------------------------------------------------------


def test_the_export_is_a_registry_file_with_the_same_content(world: World) -> None:
    registry = world.service.require_registry()
    assert parse(tomllib.loads(dump(registry)), known_types()) == registry


@pytest.mark.parametrize(
    "value",
    ['quote " slash \\ tab \t', "line\nbreak \x7f \x01", True, 7, 1e30, 0.1, ["a", 1], {"a b": {}}],
)
def test_every_kind_of_setting_survives_the_export(value: Any) -> None:
    check = Check("a.http", "a", "http", 60, 2, {"url": "https://a.example.test", "odd key": value})
    registry = Registry({"a": System("a", "service", "A")}, {check.id: check})
    assert parse(tomllib.loads(dump(registry)), known_types()) == registry


def test_the_daily_export_holds_the_checks_without_keys_in_addresses(
    world: World, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    system_export(world.core, out)
    assert not (out / "monitoring.toml").exists()  # the file still decides: nothing to keep
    world.file.write_text(
        REGISTRY.replace(
            "https://app.example.test/health", "https://me:made-up@app.example.test/h?key=made-up"
        ),
        encoding="utf-8",
    )
    world.service.import_registry("operator:cli")
    system_export(world.core, out)
    text = (out / "monitoring.toml").read_text(encoding="utf-8")
    assert "made-up" not in text
    found = parse(tomllib.loads(text), known_types())
    assert found.checks["web-app.http"].settings["url"] == "https://app.example.test/removed"
    assert len(found.checks) == 3


def test_an_address_that_is_not_a_text_does_not_break_the_daily_export(
    world: World, tmp_path: Path
) -> None:
    world.file.write_text(
        REGISTRY + 'url = ["https://me:made-up@a.example.test"]\n', encoding="utf-8"
    )
    world.service.import_registry("operator:cli")
    system_export(world.core, tmp_path / "out")
    assert "made-up" not in (tmp_path / "out" / "monitoring.toml").read_text(encoding="utf-8")


# -- the API -----------------------------------------------------------------------------


def test_preview_then_import_over_the_api(world: World) -> None:
    keeper = person(world.core, "monitoring.registry.read", "monitoring.registry.manage")
    client = signed_in(world.core, keeper)
    seen = client.get(BASE).json()
    assert seen == {"source": "file", "file": True, "systems": 2, "checks": 3}
    preview = client.post(f"{BASE}/import?preview=true").json()
    assert preview["checks"] == 3
    assert preview["applied"] is False
    assert client.get(BASE).json()["source"] == "file"
    done = client.post(f"{BASE}/import")
    assert done.status_code == 200, done.text
    assert done.json()["applied"] is True
    assert client.get(BASE).json()["source"] == "database"
    entry = world.core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("monitoring.registry.manage", "ok")
    assert "systems=2 checks=3" in entry.target
    assert client.post(f"{BASE}/import").status_code == 409


def test_the_import_needs_the_exact_right_and_a_fresh_session(world: World) -> None:
    broad = person(world.core, "monitoring.*")
    assert signed_in(world.core, broad).post(f"{BASE}/import").status_code == 403
    keeper = person(world.core, "monitoring.registry.manage")
    client = TestClient(create_app(world.core))
    token = client.post(f"{BASE}/import", headers=bearer(world.core, keeper))
    assert token.status_code == 403
    entry = world.core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("monitoring.registry.manage", "denied")
    old = signed_in(world.core, keeper)
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = '2026-01-01T00:00:00+00:00'")
    assert old.post(f"{BASE}/import").status_code in (401, 403)
    assert world.service.registry_source() == "file"


def test_an_agent_needs_the_exact_right_and_follows_its_mode(world: World) -> None:
    core = world.core
    admin = person(core, "monitoring.registry.manage")
    agent = core.identities.add("helper", Kind.AGENT)
    grant = core.permissions.grant(
        agent, by=admin, bootstrap=True, pattern="monitoring.registry.manage"
    )
    core.permissions.set_mode(grant.id, Mode.APPROVE, by=admin)
    client = TestClient(create_app(core))
    waits = client.post(f"{BASE}/import", headers=bearer(core, agent))
    assert waits.status_code == 202
    assert world.service.registry_source() == "file"


@pytest.mark.parametrize("role", ["monitoring-watcher", "monitoring-operator"])
def test_existing_roles_do_not_see_the_registry(world: World, role: str) -> None:
    """The settings hold whole addresses, sometimes with a key; the status never does."""
    who = person(world.core)
    world.core.permissions.grant(who, by=who, bootstrap=True, role=role)
    client = TestClient(create_app(world.core))
    headers = bearer(world.core, who)
    assert client.get(BASE, headers=headers).status_code == 403
    assert client.get(f"{BASE}/export", headers=headers).status_code == 403


def test_the_api_refuses_a_list_the_timer_does_not_use(world: World) -> None:
    keeper = person(world.core, "monitoring.registry.read", "monitoring.registry.manage")
    client = signed_in(world.core, keeper)
    world.run()
    world.file.write_text(SMALLER, encoding="utf-8")
    assert client.post(f"{BASE}/import?preview=true").json()["same_as_last_run"] is False
    refused = client.post(f"{BASE}/import")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "other_list"


def test_the_api_export_is_toml_without_keys(world: World) -> None:
    """Reading is covered by a viewer and by ``*.read``, so it never shows a sign-in or key."""
    world.file.write_text(
        REGISTRY.replace("https://app", "https://me:made-up@app").replace("health", "h?k=made-up"),
        encoding="utf-8",
    )
    viewer = person(world.core)
    world.core.permissions.grant(viewer, by=viewer, bootstrap=True, role="viewer")
    client = TestClient(create_app(world.core))
    answer = client.get(f"{BASE}/export", headers=bearer(world.core, viewer))
    assert answer.headers["content-type"].startswith("application/toml")
    assert "made-up" not in answer.text
    found = parse(tomllib.loads(answer.text), known_types())
    assert list(found.checks) == list(world.service.require_registry().checks)


def test_without_a_file_there_is_nothing_to_import(tmp_path: Path) -> None:
    world = World(tmp_path, registry=None)
    try:
        keeper = person(world.core, "monitoring.registry.read", "monitoring.registry.manage")
        client = signed_in(world.core, keeper)
        assert client.get(BASE).json() == {
            "source": "none",
            "file": False,
            "systems": 0,
            "checks": 0,
        }
        assert client.post(f"{BASE}/import").status_code == 409
        assert client.get(f"{BASE}/export").status_code == 409
    finally:
        world.core.store.close()


# -- the command line --------------------------------------------------------------------


def test_the_export_keeps_the_machine_that_measures() -> None:
    """Without ``via`` an exported agent check could not be read back."""
    registry = monitoring.load_registry(EXAMPLE)
    assert any(c.via for c in registry.checks.values())
    for hide in (False, True):
        back = parse(tomllib.loads(dump(registry, hide_keys=hide)), known_types())
        assert {c.id: c.via for c in back.checks.values()} == {
            c.id: c.via for c in registry.checks.values()
        }


def test_the_command_line_imports_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MVD_MONITORING_REGISTRY", raising=False)
    data = ["--data", str(tmp_path / "data")]
    move = ["monitoring", "import-registry", *data]
    assert cli.main(move, EN) == cli.EXIT_UNREADABLE
    assert "No registry file" in capsys.readouterr().err
    move += ["--registry", str(EXAMPLE)]
    assert cli.main(move, NL) == cli.EXIT_OK
    assert "Proefdraai: 4 systemen en 12 controles" in capsys.readouterr().out
    assert cli.main([*move, "--apply"], EN) == cli.EXIT_OK
    assert "4 systems and 12 checks" in capsys.readouterr().out
    assert cli.main([*move, "--apply"], EN) == cli.EXIT_PROBLEMS
    capsys.readouterr()
    # Without the file: the database decides now.
    assert cli.main(["monitoring", "status", *data], EN) == cli.EXIT_OK
    capsys.readouterr()
    assert cli.main(["monitoring", "export", *data], EN) == cli.EXIT_OK
    text = capsys.readouterr().out
    assert parse(tomllib.loads(text), known_types()) == monitoring.load_registry(EXAMPLE)


def test_the_command_line_refuses_and_records_a_list_the_timer_does_not_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MVD_MONITORING_REGISTRY", raising=False)
    text = '[[system]]\nid = "web"\nkind = "service"\n[[check]]\nid = "web.a"\nsystem = "web"\n'
    file = tmp_path / "monitoring.toml"
    file.write_text(text + 'type = "push"\n', encoding="utf-8")
    common = ["--data", str(tmp_path / "data"), "--registry", str(file)]
    assert cli.main(["monitoring", "run", *common], EN) == cli.EXIT_OK
    file.write_text(text + 'type = "push"\nseverity = 1\n', encoding="utf-8")
    move = ["monitoring", "import-registry", *common]
    assert cli.main(move, EN) == cli.EXIT_PROBLEMS
    assert "last scheduled run" in capsys.readouterr().out
    assert cli.main([*move, "--apply"], EN) == cli.EXIT_PROBLEMS
    core = build_core(tmp_path / "data")
    try:
        entry = core.audit.entries()[-1]
        assert (entry.action, entry.outcome) == ("monitoring.registry.manage", "failed")
    finally:
        core.store.close()
