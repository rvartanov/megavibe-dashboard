"""``mvd monitoring import``: a copy of a running Argos's database moves into MVD."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd import cli
from mvd.app import build_core, load_monitoring_registry, monitoring_service
from mvd.monitoring.importer import ArgosImportError, run_import

EN = {"MVD_LANG": "en"}
REGISTRY = """
[[system]]
id = "net-a"
kind = "network"
name = "Network A"

[[system]]
id = "web"
kind = "service"
name = "Example web app"
parent = "net-a"

[[check]]
id = "web.http"
system = "web"
type = "http"
url = "https://app.example.test/health"
severity = 2

[[check]]
id = "web.tls"
system = "web"
type = "tls"
host = "app.example.test"
"""
# The Argos schema at version 2, as Argos makes it.
ARGOS_SCHEMA = """
CREATE TABLE observation (id INTEGER PRIMARY KEY, check_id TEXT NOT NULL,
    observed_at TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE check_state (check_id TEXT PRIMARY KEY, bad_streak INTEGER NOT NULL,
    good_streak INTEGER NOT NULL, incident_open INTEGER NOT NULL,
    incident_status TEXT NOT NULL, last_notified TEXT);
CREATE TABLE incident (id INTEGER PRIMARY KEY, check_id TEXT NOT NULL, opened_at TEXT NOT NULL,
    closed_at TEXT, status TEXT NOT NULL);
CREATE TABLE daily (check_id TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
    n INTEGER NOT NULL, PRIMARY KEY (check_id, day, status));
PRAGMA user_version = 2;
"""
NOW = datetime.now(UTC).replace(microsecond=0)


def ts(value: datetime) -> str:
    return value.isoformat()


def body(check: str, at: datetime, status: str, source: str = "argos.http") -> str:
    return json.dumps(
        {
            "schema_version": 2,
            "resource_id": check.split(".")[0],
            "source": source,
            "observed_at": at.isoformat().replace("+00:00", "Z"),
            "fresh_for_seconds": 600,
            "status": status,
            "summary": {"en": f"Answer {status}", "nl": f"Antwoord {status}"},
            "metrics": {"response_ms": 150.0},
        }
    )


def argos_db(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.executescript(ARGOS_SCHEMA)
    rows = []
    for i in range(6):
        at = NOW - timedelta(minutes=5 * (6 - i))
        status = "failed" if i >= 4 else "healthy"
        rows.append(("web.http", ts(at), status, body("web.http", at, status)))
    rows.append(("web.tls", ts(NOW), "healthy", body("web.tls", NOW, "healthy", "argos.tls")))
    rows.append(("old.check", ts(NOW), "healthy", body("old.check", NOW, "healthy")))
    rows.append(("web.http", ts(NOW), "healthy", "{not json"))
    rows.append(("web.http", ts(NOW), "healthy", "[]"))
    db.executemany(
        "INSERT INTO observation (check_id, observed_at, status, body) VALUES (?,?,?,?)", rows
    )
    old_day = (NOW - timedelta(days=60)).date().isoformat()
    db.executemany(
        "INSERT INTO daily VALUES (?,?,?,?)",
        [
            ("web.http", old_day, "healthy", 280),
            ("web.http", old_day, "failed", 8),
            ("old.check", old_day, "healthy", 3),
        ],
    )
    db.executemany(
        "INSERT INTO check_state VALUES (?,?,?,?,?,?)",
        [
            ("web.http", 2, 0, 1, "failed", ts(NOW - timedelta(minutes=5))),
            ("web.tls", 0, 9, 0, "healthy", None),
        ],
    )
    db.executemany(
        "INSERT INTO incident (id, check_id, opened_at, closed_at, status) VALUES (?,?,?,?,?)",
        [
            (
                7,
                "web.http",
                ts(NOW - timedelta(days=2)),
                ts(NOW - timedelta(days=2, minutes=-10)),
                "failed",
            ),
            (8, "web.http", ts(NOW - timedelta(minutes=5)), None, "failed"),
        ],
    )
    db.commit()
    db.close()
    return path


@pytest.fixture
def setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    registry = tmp_path / "monitoring.toml"
    registry.write_text(REGISTRY)
    data = tmp_path / "data"
    return registry, data, argos_db(tmp_path / "argos.db")


def test_a_dry_run_reports_and_writes_nothing(setup: tuple[Path, Path, Path]) -> None:
    registry, data, source = setup
    core = build_core(data, monitoring_registry=registry)
    report = run_import(core, load_monitoring_registry(registry), source)
    assert (report.applied, report.observations, report.days, report.states) == (False, 7, 2, 2)
    assert (report.incidents, report.open_incidents, report.unreadable) == (2, 1, 2)
    assert report.skipped_checks == ["old.check"]
    with core.store.reading() as db:
        assert db.execute("SELECT COUNT(*) FROM monitoring_observation").fetchone()[0] == 0
    core.store.close()


def test_the_import_carries_history_state_and_incidents(setup: tuple[Path, Path, Path]) -> None:
    registry, data, source = setup
    core = build_core(data, monitoring_registry=registry)
    run_import(core, load_monitoring_registry(registry), source, apply=True)
    service = monitoring_service(core, registry)
    report = service.status()
    assert [(i["id"], i["check"], i["severity"]) for i in report["incidents"]] == [
        (8, "web.http", 2)
    ]
    assert [(e["incident"], e["event"]) for e in report["timeline"]] == [
        (8, "opened"),
        (7, "recovered"),
        (7, "opened"),
    ]
    history = service.history("web")
    old = next(d for d in history["days"] if d["measured"])
    assert (old["status"], old["measured"], old["failed"]) == ("failed", 288, 8)
    assert history["response_check"] == "web.http"
    assert len(history["response"]) == 6
    state = service.ledger.state("web.http")
    assert (state.bad_streak, state.incident_open, state.last_notified is not None) == (
        2,
        True,
        True,
    )
    with core.store.reading() as db:
        generated = db.execute("SELECT MIN(generated) FROM monitoring_observation").fetchone()[0]
        audit = db.execute(
            "SELECT action, outcome FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    assert generated == 1
    assert tuple(audit) == ("monitoring.import", "ok")
    # It runs once.
    with pytest.raises(ArgosImportError, match="already hold data"):
        run_import(core, load_monitoring_registry(registry), source, apply=True)
    core.store.close()


def test_another_schema_or_a_bad_status_is_refused(
    setup: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    registry, data, source = setup
    core = build_core(data, monitoring_registry=registry)
    reg = load_monitoring_registry(registry)
    with pytest.raises(ArgosImportError, match="does not exist"):
        run_import(core, reg, tmp_path / "missing.db")
    db = sqlite3.connect(source)
    db.execute("UPDATE check_state SET incident_status = 'odd' WHERE check_id = 'web.tls'")
    db.commit()
    with pytest.raises(ArgosImportError, match="unknown status"):
        run_import(core, reg, source)
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    with pytest.raises(ArgosImportError, match="schema version 1"):
        run_import(core, reg, source)
    core.store.close()


def test_the_command_line_is_a_dry_run_unless_apply(
    setup: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    registry, data, source = setup
    args = ["monitoring", "import", "--data", str(data), "--registry", str(registry)]
    args += ["--argos-db", str(source)]
    assert cli.main(args, EN) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Dry run: 7 observations" in out
    assert "old.check" in out
    assert cli.main([*args, "--apply"], EN) == cli.EXIT_OK
    assert "Imported 7 observations" in capsys.readouterr().out
    assert cli.main([*args, "--apply"], EN) == cli.EXIT_PROBLEMS
    assert "already hold data" in capsys.readouterr().err
