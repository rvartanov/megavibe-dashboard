"""``mvd monitoring``: validate, run, status and record, in both languages."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mvd import cli
from mvd.app import build_core
from mvd.monitoring.model import Status

EN = {"MVD_LANG": "en"}
NL = {"MVD_LANG": "nl"}
EXAMPLE = Path(__file__).parent.parent / "examples" / "monitoring.toml"
# Push checks only: nothing here touches the network.
REGISTRY = """
[[system]]
id = "web"
kind = "service"
name = "Example web app"

[[check]]
id = "web.push"
system = "web"
type = "push"
interval_seconds = 60
severity = 1

[[check]]
id = "web.http"
system = "web"
type = "http"
url = "https://app.example.test/health"
"""


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "monitoring.toml"
    path.write_text(REGISTRY)
    for name in ("MVD_MONITORING_REGISTRY", "MVD_MONITORING_SMTP_HOST", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    return path


def push_body(status: str = "healthy") -> str:
    return json.dumps(
        {
            "schema_version": 2,
            "resource_id": "web",
            "source": "script",
            "observed_at": datetime.now(UTC).isoformat(),
            "fresh_for_seconds": 600,
            "status": status,
            "summary": {"en": "Done", "nl": "Klaar"},
        }
    )


def test_validate_the_example_in_both_languages(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["monitoring", "validate", "--registry", str(EXAMPLE)], EN) == cli.EXIT_OK
    assert "valid: 3 systems, 11 checks" in capsys.readouterr().out
    assert cli.main(["monitoring", "validate", "--registry", str(EXAMPLE)], NL) == cli.EXIT_OK
    assert "geldig: 3 systemen, 11 controles" in capsys.readouterr().out


def test_validate_takes_the_path_from_the_environment(
    registry: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["monitoring", "validate"], EN) == cli.EXIT_UNREADABLE
    assert "No registry file" in capsys.readouterr().err
    monkeypatch.setenv("MVD_MONITORING_REGISTRY", str(registry))
    assert cli.main(["monitoring", "validate"], EN) == cli.EXIT_OK


def test_validate_reports_a_broken_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.toml"
    broken.write_text('[[system]]\nid = "a"\nkind = "planet"\n')
    assert (
        cli.main(["monitoring", "validate", "--registry", str(broken)], EN) == cli.EXIT_UNREADABLE
    )
    assert "kind must be one of" in capsys.readouterr().err
    missing = tmp_path / "missing.toml"
    assert (
        cli.main(["monitoring", "validate", "--registry", str(missing)], EN) == cli.EXIT_UNREADABLE
    )


def test_run_opens_an_incident_after_two_silent_runs_and_status_shows_it(
    registry: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = str(tmp_path / "data")
    args = ["monitoring", "run", "--data", data, "--registry", str(registry)]
    assert cli.main([*args, "web.push"], EN) == cli.EXIT_OK
    first = json.loads(capsys.readouterr().out)
    assert (first["check"], first["status"], first["events"]) == ("web.push", "unknown", [])
    assert cli.main([*args, "web.push"], EN) == cli.EXIT_OK
    second = json.loads(capsys.readouterr().out)
    assert (second["events"], second["notify"]) == (["opened"], True)
    status = ["monitoring", "status", "--data", data, "--registry", str(registry)]
    assert cli.main(status, EN) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "unknown web (2 of 2 not healthy)" in out
    assert "incident 1: web.push is unknown since" in out
    core = build_core(Path(data))
    try:
        run = [e for e in core.audit.entries() if e.action == "monitoring.check.run"]
        # Every pass that wrote an observation is audited, with its events.
        assert [(e.actor, e.outcome) for e in run] == [("operator:cli", "ok")] * 2
        assert run[0].target.endswith("checks=1 events=")
        assert "events=opened" in run[1].target
    finally:
        core.store.close()


def test_a_failed_run_attempt_is_audited_too(
    registry: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = str(tmp_path / "data")
    args = ["monitoring", "run", "--data", data, "--registry", str(registry)]
    assert cli.main([*args, "web.push"], EN) == cli.EXIT_OK
    capsys.readouterr()
    assert cli.main([*args, "nope"], EN) == cli.EXIT_UNREADABLE
    assert "nope" in capsys.readouterr().err
    core = build_core(Path(data))
    try:
        runs = [e for e in core.audit.entries() if e.action == "monitoring.check.run"]
        assert [e.outcome for e in runs] == ["ok", "failed"]
    finally:
        core.store.close()


def test_a_mail_that_cannot_be_sent_makes_the_run_fail_and_is_retried(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MVD_MONITORING_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("MVD_MONITORING_SMTP_USER", "alerts@example.test")
    monkeypatch.setenv("MVD_MONITORING_MAIL_SENDER", "alerts@example.test")
    monkeypatch.setenv("MVD_MONITORING_MAIL_RECIPIENT", "owner@example.test")
    monkeypatch.setenv("MVD_MONITORING_SMTP_PASSWORD_FILE", str(tmp_path / "no-such-file"))
    data = str(tmp_path / "data")
    args = ["monitoring", "run", "--data", data, "--registry", str(registry), "web.push"]
    assert cli.main(args, EN) == cli.EXIT_OK
    assert cli.main(args, EN) == cli.EXIT_PROBLEMS
    assert "tried again at the next run" in capsys.readouterr().err
    core = build_core(Path(data))
    try:
        from mvd.app import monitoring_service

        state = monitoring_service(core, registry).ledger.state("web.push")
        assert state.incident_open
        assert state.last_notified is not None  # the notice waits in the outbox instead
        assert [n.kind for n in monitoring_service(core, registry).ledger.pending_notices()] == [
            "opened"
        ]
    finally:
        core.store.close()


def test_record_stores_an_observation_and_audits_it(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = str(tmp_path / "data")
    args = ["monitoring", "record", "--data", data, "--registry", str(registry), "web.push"]
    monkeypatch.setattr("sys.stdin", io.StringIO(push_body()))
    assert cli.main(args, EN) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"events": [], "notify": False}
    core = build_core(Path(data))
    try:
        entry = core.audit.entries()[-1]
        assert (entry.actor, entry.action, entry.outcome) == (
            "operator:cli",
            "monitoring.observation.record",
            "ok",
        )
        assert entry.target == "check:web.push status=healthy"
    finally:
        core.store.close()


@pytest.mark.parametrize(
    ("check", "body"),
    [
        ("web.http", "push"),  # a pull check takes no reports
        ("nope", "push"),
        ("web.push", "not json"),
        ("web.push", "[1]"),
        ("web.push", "wrong-resource"),
    ],
)
def test_record_refuses_what_is_not_valid(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    check: str,
    body: str,
) -> None:
    text = {
        "push": push_body(),
        "wrong-resource": push_body().replace('"web"', '"elsewhere"'),
    }.get(body, body)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    args = [
        "monitoring",
        "record",
        "--data",
        str(tmp_path / "d"),
        "--registry",
        str(registry),
        check,
    ]
    assert cli.main(args, EN) == cli.EXIT_UNREADABLE
    assert capsys.readouterr().err


def test_status_without_a_registry_says_so(
    registry: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        cli.main(["monitoring", "status", "--data", str(tmp_path / "d")], EN) == cli.EXIT_UNREADABLE
    )
    assert "No registry file" in capsys.readouterr().err


def test_serve_takes_a_monitoring_registry() -> None:
    parser = cli.build_parser("en")
    args = parser.parse_args(
        ["serve", "--data", "/tmp/x", "--monitoring-registry", "/tmp/monitoring.toml"]
    )
    assert args.monitoring_registry == Path("/tmp/monitoring.toml")


def test_a_run_waits_for_a_pass_that_is_going_and_then_gives_up(
    registry: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mvd.app import monitoring_service
    from mvd.monitoring import Settings
    from mvd.monitoring.service import Busy

    data = tmp_path / "data"
    core = build_core(data)
    try:
        holder = monitoring_service(core, registry)
        waiter = monitoring_service(core, None)
        waiter.settings = Settings(registry=registry, lock_wait=0.3)
        with holder.run_lock(), pytest.raises(Busy):
            waiter.run("web.push")
        waiter.run("web.push")  # free again
    finally:
        core.store.close()


def test_record_keeps_the_spacing_of_the_api(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = [
        "monitoring",
        "record",
        "--data",
        str(tmp_path / "d"),
        "--registry",
        str(registry),
        "web.push",
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(push_body()))
    assert cli.main(args, EN) == cli.EXIT_OK
    monkeypatch.setattr("sys.stdin", io.StringIO(push_body()))
    assert cli.main(args, EN) == cli.EXIT_UNREADABLE
    assert "every 10 seconds" in capsys.readouterr().err


def test_record_refuses_a_body_over_the_limit(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(" " * 20000))
    args = ["monitoring", "record", "--data", str(tmp_path / "d"), "--registry", str(registry)]
    assert cli.main([*args, "web.push"], EN) == cli.EXIT_UNREADABLE
    assert "16384" in capsys.readouterr().err


def test_a_bad_time_zone_is_a_clear_error_at_start(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MVD_MONITORING_TIMEZONE", "Mars/Olympus")
    data = str(tmp_path / "d")
    for command in (["run"], ["status"], ["record", "web.push"]):
        monkeypatch.setattr("sys.stdin", io.StringIO(push_body()))
        args = ["monitoring", command[0], "--data", data, "--registry", str(registry), *command[1:]]
        assert cli.main(args, EN) == cli.EXIT_UNREADABLE
        assert "MVD_MONITORING_TIMEZONE" in capsys.readouterr().err
    serve = ["serve", "--data", data]
    assert cli.main(serve, EN) == cli.EXIT_UNREADABLE
    assert "MVD_MONITORING_TIMEZONE" in capsys.readouterr().err


def test_status_shows_local_time_as_dd_mm_yyyy(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from mvd.app import monitoring_service

    data = tmp_path / "data"
    core = build_core(data)
    try:
        service = monitoring_service(core, registry)
        with core.store.atomic():
            service.ledger.open_incident(
                "web.push", "web", 1, Status.FAILED, datetime(2026, 12, 11, 12, 5, tzinfo=UTC)
            )
    finally:
        core.store.close()
    monkeypatch.setenv("MVD_MONITORING_TIMEZONE", "Europe/Amsterdam")
    args = ["monitoring", "status", "--data", str(data), "--registry", str(registry)]
    assert cli.main(args, EN) == cli.EXIT_OK
    assert "since 11-12-2026 13:05" in capsys.readouterr().out


def test_record_refuses_a_reserved_source_and_audits_the_attempt(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = str(tmp_path / "data")
    args = ["monitoring", "record", "--data", data, "--registry", str(registry), "web.push"]
    body = json.loads(push_body())
    body["source"] = "monitoring.silence"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(body)))
    assert cli.main(args, EN) == cli.EXIT_UNREADABLE
    assert "reserved" in capsys.readouterr().err
    core = build_core(Path(data))
    try:
        rows = [e for e in core.audit.entries() if e.action == "monitoring.observation.record"]
        assert [e.outcome for e in rows] == ["failed"]
    finally:
        core.store.close()


def test_record_spaces_reports_by_receipt_time(
    registry: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = str(tmp_path / "data")
    args = ["monitoring", "record", "--data", data, "--registry", str(registry), "web.push"]
    body = push_body()
    monkeypatch.setattr("sys.stdin", io.StringIO(body))
    assert cli.main(args, EN) == cli.EXIT_OK
    monkeypatch.setattr("sys.stdin", io.StringIO(body))  # the identical date, at once
    assert cli.main(args, EN) == cli.EXIT_UNREADABLE
    assert "try again" in capsys.readouterr().err
