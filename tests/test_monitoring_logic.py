"""Monitoring without the web: the observation contract, the alert rules, the registry,
the engine, the runner and the mail notice. Synthetic data only."""

from __future__ import annotations

import json
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any, ClassVar

import pytest

from mvd.core.storage import Store
from mvd.monitoring import engine, notify
from mvd.monitoring.model import Observation, ObservationError, Status, worst
from mvd.monitoring.monitors import PULL, PullType, known_types, validate
from mvd.monitoring.registry import Check, Registry, RegistryError, System, load, parse
from mvd.monitoring.rules import CheckState, Event, Policy, in_quiet_hours, should_notify, step
from mvd.monitoring.runner import SILENCE, Measured, apply_all, is_due, measure
from mvd.monitoring.store import SCHEMA, Incident, Ledger

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)  # 13:00 in Amsterdam
P = Policy()
NIGHT = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # 00:30 in Amsterdam
EXAMPLE = Path(__file__).parent.parent / "examples" / "monitoring.toml"


def obs(status: Status, at: datetime = T0, fresh: int = 600) -> Observation:
    return Observation(
        resource_id="web-app",
        source="test",
        observed_at=at,
        fresh_for_seconds=fresh,
        status=status,
        summary_en="example",
        summary_nl="voorbeeld",
        metrics={"ms": 12.5},
    )


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    return Ledger(Store(tmp_path / "m.db", [SCHEMA]))


CHECK = Check(id="web-app.backup", system="web-app", type="push", interval_seconds=60, severity=2)


# -- model --------------------------------------------------------------------------------


def test_observation_round_trip() -> None:
    o = obs(Status.DEGRADED)
    assert Observation.from_dict(o.to_dict()) == o


def test_a_stale_observation_counts_as_unknown() -> None:
    o = obs(Status.HEALTHY, fresh=60)
    assert o.effective_status(T0 + timedelta(seconds=30)) is Status.HEALTHY
    assert o.effective_status(T0 + timedelta(seconds=61)) is Status.UNKNOWN


def test_worst_of_nothing_is_unknown_and_unknown_beats_degraded() -> None:
    assert worst([]) is Status.UNKNOWN
    assert worst([Status.HEALTHY, Status.UNKNOWN, Status.DEGRADED]) is Status.UNKNOWN
    assert worst([Status.UNKNOWN, Status.FAILED]) is Status.FAILED


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": 1},
        {"status": "fine"},
        {"fresh_for_seconds": 0},
        {"fresh_for_seconds": 10**9},
        {"observed_at": "2026-12-11T12:00:00"},
        {"metrics": {"x": "high"}},
        {"metrics": {"x": float("nan")}},
        {"metrics": {f"m{i}": 1 for i in range(51)}},
        {"facts": {"x": [1]}},
        {"facts": {"x": "y" * 501}},
        {"summary": {"en": "y" * 501}},
        {"resource_id": ""},
    ],
)
def test_invalid_observations_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ObservationError):
        Observation.from_dict(obs(Status.HEALTHY).to_dict() | change)


def test_the_summary_follows_the_language_with_a_fallback() -> None:
    o = obs(Status.HEALTHY)
    assert (o.summary("nl"), o.summary("en")) == ("voorbeeld", "example")
    only_en = Observation.from_dict(o.to_dict() | {"summary": {"en": "only"}})
    assert only_en.summary("nl") == "only"


# -- rules --------------------------------------------------------------------------------


def run(statuses: list[Status], state: CheckState | None = None) -> tuple[CheckState, list[Event]]:
    s = state or CheckState()
    events: list[Event] = []
    for status in statuses:
        s, new = step(s, status, P)
        events += new
    return s, events


def test_one_failure_opens_nothing() -> None:
    s, events = run([Status.FAILED, Status.HEALTHY])
    assert events == []
    assert not s.incident_open


def test_two_bad_runs_open_and_two_good_runs_close() -> None:
    s, events = run([Status.FAILED, Status.FAILED])
    assert events == [Event.OPENED]
    assert s.incident_status is Status.FAILED
    s, events = run([Status.HEALTHY], s)
    assert events == []
    assert s.incident_open
    s, events = run([Status.HEALTHY], s)
    assert events == [Event.RECOVERED]
    assert not s.incident_open


def test_unknown_is_never_healthy() -> None:
    assert run([Status.UNKNOWN, Status.UNKNOWN])[1] == [Event.OPENED]


def test_worsening_is_reported_once() -> None:
    s, _ = run([Status.DEGRADED, Status.DEGRADED])
    s, events = run([Status.FAILED, Status.FAILED], s)
    assert events == [Event.WORSENED]
    assert s.incident_status is Status.FAILED


def test_flapping_does_not_close() -> None:
    s, _ = run([Status.FAILED, Status.FAILED])
    s, events = run([Status.HEALTHY, Status.FAILED, Status.HEALTHY], s)
    assert events == []
    assert s.incident_open


def test_quiet_hours_are_local_time() -> None:
    assert not in_quiet_hours(T0, P)
    assert in_quiet_hours(NIGHT, P)
    assert in_quiet_hours(datetime(2026, 12, 12, 6, 59, tzinfo=UTC), P)  # 07:59 local
    assert not in_quiet_hours(datetime(2026, 12, 12, 7, 0, tzinfo=UTC), P)  # 08:00 local


def test_notice_rules_quiet_hours_and_reminders() -> None:
    open_state = CheckState(incident_open=True, incident_status=Status.FAILED, last_notified=T0)
    assert should_notify(open_state, [Event.OPENED], T0, P, severity=2)
    assert not should_notify(open_state, [Event.OPENED], NIGHT, P, severity=2)
    assert should_notify(open_state, [Event.OPENED], NIGHT, P, severity=1)
    # Every hour only at the highest severity; the others once a day.
    assert not should_notify(open_state, [], T0 + timedelta(minutes=59), P, severity=1)
    assert should_notify(open_state, [], T0 + timedelta(minutes=60), P, severity=1)
    assert not should_notify(open_state, [], T0 + timedelta(hours=23), P, severity=2)
    assert should_notify(open_state, [], T0 + timedelta(hours=24), P, severity=2)
    assert not should_notify(CheckState(), [], T0, P, severity=2)


# -- registry -----------------------------------------------------------------------------


def base() -> dict[str, Any]:
    return {
        "system": [
            {"id": "net", "kind": "network"},
            {"id": "box", "kind": "machine", "parent": "net"},
            {"id": "app", "kind": "service", "parent": "box"},
        ],
        "check": [{"id": "app.ping", "system": "app", "type": "push", "note": "kept"}],
    }


def test_the_example_registry_loads_and_validates() -> None:
    registry = load(EXAMPLE, known_types())
    validate(registry)
    assert registry.ancestors("web-app") == ["server-a", "home-net"]
    assert len(registry.checks) == 12


def test_settings_and_defaults() -> None:
    check = parse(base(), known_types()).checks["app.ping"]
    assert check.settings == {"note": "kept"}
    assert (check.interval_seconds, check.severity) == (300, 2)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("system", 1, "parent"), "nowhere"),
        (("system", 0, "parent"), "app"),
        (("system", 0, "kind"), "planet"),
        (("system", 0, "id"), "Has Spaces"),
        (("check", 0, "type"), "shell"),
        (("check", 0, "system"), "nowhere"),
        (("check", 0, "interval_seconds"), 5),
        (("check", 0, "interval_seconds"), True),
        (("check", 0, "severity"), 9),
    ],
)
def test_an_invalid_registry_is_refused(path: tuple[str, int, str], value: object) -> None:
    data = base()
    data[path[0]][path[1]][path[2]] = value
    with pytest.raises(RegistryError):
        parse(data, known_types())


def test_duplicate_ids_and_stray_tables_are_refused() -> None:
    data = base()
    data["check"].append(dict(data["check"][0]))
    with pytest.raises(RegistryError, match="duplicate"):
        parse(data, known_types())
    with pytest.raises(RegistryError, match="mail settings moved"):
        parse({**base(), "notify": {"recipient": "x"}}, known_types())


def test_a_missing_or_broken_file_is_a_registry_error(tmp_path: Path) -> None:
    with pytest.raises(RegistryError, match="cannot read"):
        load(tmp_path / "missing.toml", known_types())
    broken = tmp_path / "broken.toml"
    broken.write_text("[[system\n")
    with pytest.raises(RegistryError):
        load(broken, known_types())


def test_a_pull_check_with_bad_settings_is_refused_on_validate() -> None:
    registry = parse(
        {**base(), "check": [{"id": "app.web", "system": "app", "type": "http", "url": "ftp://x"}]},
        known_types(),
    )
    with pytest.raises(RegistryError, match="url"):
        validate(registry)


# -- engine and ledger ----------------------------------------------------------------------


def test_the_incident_lifecycle_is_stored(ledger: Ledger) -> None:
    t = T0
    results = []
    for status in [Status.FAILED, Status.FAILED, Status.HEALTHY, Status.HEALTHY]:
        results.append(engine.apply(ledger, CHECK, obs(status, at=t), t, P))
        t += timedelta(minutes=1)
    assert results[1].events == [Event.OPENED]
    assert results[1].notify
    assert results[1].incident is not None
    assert results[1].incident.severity == 2
    assert results[3].events == [Event.RECOVERED]
    assert ledger.open_incidents() == []
    closed = ledger.incidents("closed", 10)
    assert [(i.close_reason, i.closed_by) for i in closed] == [("recovered", "monitoring")]
    assert ledger.latest(CHECK.id) == obs(Status.HEALTHY, at=T0 + timedelta(minutes=3))


def test_state_survives_reopening_the_store(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    first = Ledger(Store(path, [SCHEMA]))
    engine.apply(first, CHECK, obs(Status.FAILED), T0, P)
    first._store.close()
    second = Ledger(Store(path, [SCHEMA]))
    applied = engine.apply(second, CHECK, obs(Status.FAILED), T0, P)
    assert applied.events == [Event.OPENED]
    assert [i.check_id for i in second.open_incidents()] == [CHECK.id]


def test_a_future_dated_observation_is_refused(ledger: Ledger) -> None:
    with pytest.raises(ObservationError, match="future"):
        engine.apply(ledger, CHECK, obs(Status.HEALTHY, at=T0 + timedelta(hours=1)), T0, P)
    assert ledger.latest(CHECK.id) is None


def test_a_little_clock_skew_is_tolerated(ledger: Ledger) -> None:
    engine.apply(ledger, CHECK, obs(Status.HEALTHY, at=T0 + timedelta(seconds=120)), T0, P)
    assert ledger.latest(CHECK.id) is not None


def test_prune_keeps_the_latest_observation_of_a_check(ledger: Ledger) -> None:
    ledger.add_observation(CHECK.id, obs(Status.HEALTHY, at=T0 - timedelta(days=40)))
    ledger.add_observation(CHECK.id, obs(Status.FAILED, at=T0 - timedelta(days=39)))
    assert ledger.prune(T0 - timedelta(days=30)) == 1
    latest = ledger.latest(CHECK.id)
    assert latest is not None
    assert latest.status is Status.FAILED
    assert ledger.prune(T0) == 0


# -- runner -------------------------------------------------------------------------------


def failing(check: Check, now: datetime) -> Observation:
    return obs(Status.FAILED, at=now)


FAKE = {"fake": PullType(failing, lambda check: None)}
SYSTEMS = {"web-app": System(id="web-app", kind="service", name="Web <app>")}
PULL_CHECK = Check(id="site.fake", system="web-app", type="fake", interval_seconds=60, severity=2)
REGISTRY = Registry(SYSTEMS, {c.id: c for c in (PULL_CHECK, CHECK)})


def run_once(ledger: Ledger, now: datetime, only: str | None = None) -> list[Any]:
    return apply_all(ledger, measure(REGISTRY, ledger, now, FAKE, only), now, P)


def test_due_checks_run_once_per_interval(ledger: Ledger) -> None:
    first = run_once(ledger, T0)
    assert {o.check.id for o in first} == {"site.fake", CHECK.id}
    assert run_once(ledger, T0 + timedelta(seconds=30)) == []
    second = run_once(ledger, T0 + timedelta(seconds=60))
    fake = next(o for o in second if o.check.id == "site.fake")
    assert fake.events == [Event.OPENED]


def test_a_silent_push_check_becomes_unknown_and_opens(ledger: Ledger) -> None:
    first = run_once(ledger, T0, only=CHECK.id)
    assert first[0].observation.status is Status.UNKNOWN
    assert first[0].observation.source == SILENCE
    assert first[0].observation.summary_nl.startswith("Geen melding")
    second = run_once(ledger, T0 + timedelta(seconds=60), only=CHECK.id)
    assert second[0].events == [Event.OPENED]


def test_a_fresh_push_report_is_left_alone(ledger: Ledger) -> None:
    ledger.add_observation(CHECK.id, obs(Status.HEALTHY, at=T0, fresh=600))
    assert run_once(ledger, T0 + timedelta(seconds=120), only=CHECK.id) == []


def test_is_due() -> None:
    assert is_due(None, CHECK, T0)
    assert not is_due(obs(Status.HEALTHY), CHECK, T0 + timedelta(seconds=59))
    assert is_due(obs(Status.HEALTHY), CHECK, T0 + timedelta(seconds=60))


def test_measured_results_are_applied_in_one_batch(ledger: Ledger) -> None:
    done = apply_all(ledger, [Measured(PULL_CHECK, obs(Status.HEALTHY))], T0, P)
    assert [o.events for o in done] == [[]]


# -- notices ------------------------------------------------------------------------------


def outcome(status: Status, events: list[Event], notify_: bool = True) -> Any:
    from mvd.monitoring.runner import Outcome

    return Outcome(PULL_CHECK, obs(status), events, notify_)


def test_nothing_to_send() -> None:
    assert notify.build([outcome(Status.FAILED, [], False)], REGISTRY, T0, P) is None


def test_each_problem_in_a_mail_links_to_its_own_page() -> None:
    incident = Incident(
        7, CHECK.id, CHECK.system, 2, "", None, Status.FAILED, None, None, Status.FAILED
    )
    about = replace(outcome(Status.FAILED, [Event.OPENED]), incident=incident)
    page = "https://mvd.example.test/#/monitoring"
    mail = notify.build([about], REGISTRY, T0, P, link=page, language="en")
    assert mail is not None
    assert f"{page}/problem/7" in notify.render_text(mail)
    assert f'href="{page}/problem/7"' in notify.render_html(mail)
    # An address of the operator's own may not be MVD: nothing is made up behind it.
    mail = notify.build([about], REGISTRY, T0, P, link="https://status.example.test/")
    assert mail is not None
    assert mail.items[0].link is None


def test_a_problem_and_a_recovery_share_one_mail() -> None:
    mail = notify.build(
        [outcome(Status.FAILED, [Event.OPENED]), outcome(Status.HEALTHY, [Event.RECOVERED])],
        REGISTRY,
        T0,
        P,
        link="https://status.example.test/",
        language="en",
    )
    assert mail is not None
    assert mail.subject == "MVD: 1 to look at, 1 recovered"
    assert [i.mark for i in mail.items] == ["bad", "ok"]
    assert mail.when == "11-12-2026 13:00"  # local time, dd-mm-yyyy
    text = notify.render_text(mail)
    assert "\N{BLACK CIRCLE} Web <app>" in text
    assert "status.example.test" in text
    page = notify.render_html(mail)
    assert "Web &lt;app&gt;" in page
    assert "<app>" not in page


def test_the_mail_is_dutch_by_default_and_marks_worsening() -> None:
    mail = notify.build([outcome(Status.FAILED, [Event.WORSENED])], REGISTRY, T0, P)
    assert mail is not None
    assert mail.items[0].mark == "worse"
    assert mail.subject == "MVD: Probleem: Web <app>"
    assert "ERGER GEWORDEN" in notify.render_text(mail)


def test_a_reminder_is_called_one_and_quiet_hours_are_named_only_when_there_are_any() -> None:
    again = outcome(Status.DEGRADED, [])
    mail = notify.build([again], REGISTRY, T0, P)
    assert mail is not None
    assert mail.subject == "MVD: Herinnering: Web <app>"
    assert "Nog steeds een probleem" in notify.render_html(mail)
    assert "Tussen 23:00 en 08:00" in mail.footer
    none = replace(P, quiet_start=time(0, 0), quiet_end=time(0, 0))
    mail = notify.build([again], REGISTRY, T0, none)
    assert mail is not None
    assert "00:00" not in mail.footer


def mail_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "MVD_MONITORING_SMTP_HOST": "smtp.example.test",
        "MVD_MONITORING_SMTP_USER": "alerts@example.test",
        "MVD_MONITORING_MAIL_SENDER": "alerts@example.test",
        "MVD_MONITORING_MAIL_RECIPIENT": "owner@example.test",
        "MVD_MONITORING_SMTP_PASSWORD_FILE": str(tmp_path / "pw"),
        **extra,
    }


def test_no_smtp_host_means_no_mail() -> None:
    assert notify.config_from_environment({}) is None


def test_the_mail_settings_come_from_the_environment_or_a_file(tmp_path: Path) -> None:
    config = notify.config_from_environment(mail_env(tmp_path, MVD_MONITORING_MAIL_LANGUAGE="en"))
    assert config is not None
    assert config.language == "en"
    assert config.port == 465
    file = tmp_path / "mail.toml"
    file.write_text(
        'smtp_host = "smtp.example.test"\nsmtp_user = "u"\nsender = "a@example.test"\n'
        f'recipient = "b@example.test"\npassword_file = "{tmp_path / "pw"}"\nsmtp_port = 587\n'
    )
    from_file = notify.config_from_environment(
        {"MVD_MONITORING_MAIL_FILE": str(file), "MVD_MONITORING_SMTP_PORT": "2465"}
    )
    assert from_file is not None
    assert from_file.port == 2465
    assert from_file.sender == "a@example.test"


def test_incomplete_mail_settings_are_an_error(tmp_path: Path) -> None:
    env = mail_env(tmp_path)
    del env["MVD_MONITORING_MAIL_RECIPIENT"]
    with pytest.raises(notify.NotifyError, match="incomplete"):
        notify.config_from_environment(env)
    env = mail_env(tmp_path)
    del env["MVD_MONITORING_SMTP_PASSWORD_FILE"]
    with pytest.raises(notify.NotifyError, match="password"):
        notify.config_from_environment(env)
    credentials = {**env, "CREDENTIALS_DIRECTORY": "/run/credentials/mvd.service"}
    config = notify.config_from_environment(credentials)
    assert config is not None
    assert config.password_file == Path("/run/credentials/mvd.service/smtp-password")
    with pytest.raises(notify.NotifyError, match="invalid"):
        notify.config_from_environment({**mail_env(tmp_path), "MVD_MONITORING_MAIL_LANGUAGE": "fr"})


class FakeSMTP:
    sent: ClassVar[list[EmailMessage]] = []
    upgraded: ClassVar[list[Any]] = []
    ports: ClassVar[list[int]] = []
    fail: ClassVar[bool] = False

    def __init__(self, host: str, port: int, **kwargs: Any) -> None:
        if FakeSMTP.fail:
            raise OSError("refused")
        FakeSMTP.ports.append(port)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def starttls(self, context: Any) -> None:
        FakeSMTP.upgraded.append(context)

    def login(self, user: str, password: str) -> None:
        assert password == "pw"

    def send_message(self, msg: EmailMessage) -> None:
        FakeSMTP.sent.append(msg)


def test_send_over_a_fake_smtp_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "pw").write_text("pw\n")
    config = notify.config_from_environment(mail_env(tmp_path, MVD_MONITORING_MAIL_LANGUAGE="en"))
    assert config is not None
    mail = notify.build([outcome(Status.FAILED, [Event.OPENED])], REGISTRY, T0, P, language="en")
    assert mail is not None
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    notify.send(mail, config)
    message = FakeSMTP.sent[-1]
    assert message["Subject"] == "MVD: Problem: Web <app>"
    assert message.is_multipart()
    FakeSMTP.fail = True
    try:
        with pytest.raises(notify.NotifyError, match="OSError"):
            notify.send(mail, config)
    finally:
        FakeSMTP.fail = False


def test_starttls_upgrades_a_plain_connection_before_signing_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pw").write_text("pw\n")
    config = notify.config_from_environment(
        mail_env(tmp_path, MVD_MONITORING_SMTP_SECURITY="starttls")
    )
    assert config is not None
    assert (config.security, config.port) == ("starttls", 587)
    mail = notify.build([outcome(Status.FAILED, [Event.OPENED])], REGISTRY, T0, P, language="en")
    assert mail is not None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", None)  # must not be used
    before = len(FakeSMTP.upgraded)
    notify.send(mail, config)
    assert len(FakeSMTP.upgraded) == before + 1
    assert isinstance(FakeSMTP.upgraded[-1], ssl.SSLContext)
    assert FakeSMTP.ports[-1] == 587


def test_an_unknown_smtp_security_is_refused(tmp_path: Path) -> None:
    with pytest.raises(notify.NotifyError, match="invalid"):
        notify.config_from_environment(mail_env(tmp_path, MVD_MONITORING_SMTP_SECURITY="none"))


# -- review fixes ---------------------------------------------------------------------------


def test_a_measurement_is_dropped_when_a_newer_observation_was_stored_meanwhile(
    ledger: Ledger,
) -> None:
    # Two overlapping runs measure the same due check; the second must not apply it again.
    first = measure(REGISTRY, ledger, T0, FAKE, PULL_CHECK.id)
    second = measure(REGISTRY, ledger, T0 + timedelta(seconds=1), FAKE, PULL_CHECK.id)
    assert len(apply_all(ledger, first, T0, P)) == 1
    assert apply_all(ledger, second, T0 + timedelta(seconds=1), P) == []
    assert ledger.state(PULL_CHECK.id).bad_streak == 1  # one failure, not two: no incident
    assert ledger.open_incidents() == []


def test_a_measurement_of_a_check_with_a_newer_report_is_dropped(ledger: Ledger) -> None:
    seen_nothing = Measured(PULL_CHECK, obs(Status.FAILED))
    ledger.add_observation(PULL_CHECK.id, obs(Status.HEALTHY, at=T0))
    assert apply_all(ledger, [seen_nothing], T0, P) == []
    unchanged = Measured(PULL_CHECK, obs(Status.FAILED), T0)
    assert len(apply_all(ledger, [unchanged], T0, P)) == 1


def test_control_characters_are_refused_in_text_that_reaches_the_mail() -> None:
    base = obs(Status.HEALTHY).to_dict()
    for change in (
        {"source": "x\nSubject: spoof"},
        {"resource_id": "web-app\r"},
        {"summary": {"en": "ok\nFAILED all", "nl": ""}},
        {"summary": {"en": "", "nl": "a\tb"}},
        {"summary": {"en": f"a{chr(0x2028)}b", "nl": ""}},
        {"facts": {"k": "line\nbreak"}},
        {"facts": {"k\n": "v"}},
        {"metrics": {"m\x00": 1}},
    ):
        with pytest.raises(ObservationError, match="control"):
            Observation.from_dict({**base, **change})


def test_values_out_of_range_are_validation_errors_not_crashes() -> None:
    base = obs(Status.HEALTHY).to_dict()
    for change in (
        {"metrics": {"m": 10**400}},
        {"fresh_for_seconds": float("inf")},
        {"fresh_for_seconds": 10**400},
        {"observed_at": "0001-01-01T00:00:00+05:00"},
    ):
        with pytest.raises(ObservationError):
            Observation.from_dict({**base, **change})


def test_an_observation_older_than_a_week_is_refused(ledger: Ledger) -> None:
    old = obs(Status.HEALTHY, at=T0 - timedelta(days=8))
    with pytest.raises(ObservationError, match="past"):
        engine.apply(ledger, CHECK, old, T0, P)
    engine.apply(ledger, CHECK, obs(Status.HEALTHY, at=T0 - timedelta(days=6)), T0, P)


def test_an_imported_argos_silence_row_counts_as_silence(ledger: Ledger) -> None:
    silent = Observation(
        resource_id="web-app",
        source="argos.silence",
        observed_at=T0,
        fresh_for_seconds=600,
        status=Status.UNKNOWN,
        summary_en="No report",
        summary_nl="Geen melding",
    )
    ledger.add_observation(CHECK.id, silent)
    # Still fresh, yet it is silence: the runner notes the silence again, as for its own rows.
    again = measure(REGISTRY, ledger, T0 + timedelta(seconds=60), FAKE, CHECK.id)
    assert [m.observation.source for m in again] == [SILENCE]


def test_the_silence_summary_shows_the_local_time_as_dd_mm_yyyy(ledger: Ledger) -> None:
    ledger.add_observation(CHECK.id, obs(Status.HEALTHY, at=T0, fresh=1))
    later = T0 + timedelta(seconds=120)
    [item] = measure(REGISTRY, ledger, later, FAKE, CHECK.id, "Europe/Amsterdam")
    assert item.observation.summary_en == "No report received (last: 11-12-2026 13:00)"
    assert "11-12-2026 13:00" in item.observation.summary_nl
    [other] = measure(REGISTRY, ledger, later, FAKE, CHECK.id, "UTC")
    assert "11-12-2026 12:00" in other.observation.summary_en


def test_a_registry_name_with_a_line_break_is_refused() -> None:
    data = {"system": [{"id": "a", "kind": "machine", "name": "Server\nSubject: x"}]}
    with pytest.raises(RegistryError, match="control"):
        parse(data, frozenset())


# -- review: runner isolation, the batch budget, the outbox, the migration ----------------

WEB = Registry(
    systems={"web-app": System(id="web-app", kind="service", name="Web <app>", parent=None)},
    checks={
        f"web-app.c{i}": Check(
            id=f"web-app.c{i}", system="web-app", type="http", interval_seconds=60, severity=2
        )
        for i in range(3)
    },
)


def test_a_check_that_raises_becomes_unknown_and_the_pass_goes_on(ledger: Ledger) -> None:
    def run(check: Check, now: datetime) -> Observation:
        if check.id == "web-app.c0":
            raise RuntimeError("secret detail")
        return replace(obs(Status.HEALTHY), resource_id="web-app")

    got = measure(WEB, ledger, T0, {"http": PullType(run, lambda c: None)})
    by_id = {m.check.id: m.observation for m in got}
    assert set(by_id) == set(WEB.checks)
    assert by_id["web-app.c0"].status is Status.UNKNOWN
    assert "RuntimeError" in by_id["web-app.c0"].summary_en
    assert "secret detail" not in by_id["web-app.c0"].summary_en
    assert by_id["web-app.c1"].status is Status.HEALTHY
    assert all(o.generated for o in by_id.values())


def test_checks_not_reached_in_time_are_recorded_as_unknown_with_a_reason(
    ledger: Ledger,
) -> None:
    clock = iter([0.0, 0.0, 10.0, 10.0, 10.0])  # the first check starts in time, the rest do not
    ran: list[str] = []

    def run(check: Check, now: datetime) -> Observation:
        ran.append(check.id)
        return replace(obs(Status.HEALTHY), resource_id="web-app")

    got = measure(
        WEB,
        ledger,
        T0,
        {"http": PullType(run, lambda c: None)},
        budget=5.0,
        clock=lambda: next(clock),
    )
    assert ran == ["web-app.c0"]
    assert [m.observation.status for m in got] == [Status.HEALTHY, Status.UNKNOWN, Status.UNKNOWN]
    assert "ran out of time" in got[1].observation.summary_en
    assert "geen tijd" in got[2].observation.summary_nl


class SlowWorld:
    """Two quick checks around four slow ones; every slow look takes ``seconds``."""

    def __init__(self, seconds: float) -> None:
        self.seconds, self.time = seconds, 0.0
        self.ran: list[str] = []
        types = {"s0": "crawl", "q0": "http", "s1": "crawl", "s2": "crawl", "s3": "crawl"}
        self.registry = Registry(
            systems=WEB.systems,
            checks={
                name: Check(id=name, system="web-app", type=t, interval_seconds=600, severity=2)
                for name, t in {**types, "q1": "http"}.items()
            },
        )

    def look(self, check: Check, now: datetime) -> Observation:
        self.ran.append(check.id)
        self.time += self.seconds if check.type == "crawl" else 0.1
        return replace(
            obs(Status.HEALTHY), resource_id="web-app", observed_at=now, fresh_for_seconds=1260
        )

    def measure(self, ledger: Ledger, now: datetime, only: str | None = None) -> list[Measured]:
        self.ran = []
        pull = {
            "http": PullType(self.look, lambda c: None),
            "crawl": PullType(self.look, lambda c: None, slow=True),
        }
        return measure(self.registry, ledger, now, pull, only, clock=lambda: self.time)

    def run(self, ledger: Ledger, now: datetime) -> list[Measured]:
        got = self.measure(ledger, now)
        apply_all(ledger, got, now, P)
        return got


def test_slow_checks_come_last_and_the_rest_wait_for_the_next_pass(ledger: Ledger) -> None:
    world = SlowWorld(seconds=20.0)
    got = world.run(ledger, T0)
    assert world.ran == ["q0", "q1", "s0", "s1"]  # 40 seconds of slow looks: no third
    assert [m.check.id for m in got] == world.ran  # the others are not noted as unknown
    world.run(ledger, T0 + timedelta(seconds=60))
    assert world.ran == ["s2", "s3"]
    world.run(ledger, T0 + timedelta(seconds=120))
    assert world.ran == []
    # All due again: the ones that wait longest go first, whatever their place in the list.
    world.registry = replace(
        world.registry, checks=dict(reversed(list(world.registry.checks.items())))
    )
    world.run(ledger, T0 + timedelta(seconds=900))
    assert set(world.ran[2:]) == {"s0", "s1"}


def test_quick_checks_that_took_the_whole_pass_leave_slow_ones_due(ledger: Ledger) -> None:
    world = SlowWorld(seconds=1.0)
    world.run(ledger, T0)
    later = T0 + timedelta(seconds=600)
    ticks = iter([0.0, 0.0, 0.0])
    pull = {
        "http": PullType(world.look, lambda c: None),
        "crawl": PullType(world.look, lambda c: None, slow=True),
    }
    got = measure(world.registry, ledger, later, pull, clock=lambda: next(ticks, 500.0))
    assert [m.check.id for m in got] == ["q0", "q1"]


def test_after_a_standstill_the_slow_checks_follow_one_pass_later(ledger: Ledger) -> None:
    world = SlowWorld(seconds=20.0)
    world.run(ledger, T0)
    world.run(ledger, T0 + timedelta(seconds=60))
    later = T0 + timedelta(hours=9)  # every last result is stale by now
    got = world.run(ledger, later)
    assert world.ran == ["q0", "q1", "s0", "s1"]
    assert [m.check.id for m in got] == world.ran  # no unknown, that would last an interval
    waits = ledger.latest("s2")
    assert waits is not None
    assert waits.effective_status(later) is Status.UNKNOWN  # an old result never looks healthy
    world.run(ledger, later + timedelta(seconds=60))
    assert world.ran == ["s2", "s3"]


def test_one_slow_check_can_be_run_by_itself(ledger: Ledger) -> None:
    world = SlowWorld(seconds=500.0)
    assert [m.check.id for m in world.measure(ledger, T0, "s3")] == ["s3"]


def test_which_types_are_slow() -> None:
    slow = {name for name, kind in PULL.items() if kind.slow}
    assert slow == {"site", "github", "usage"}


def test_the_migration_marks_old_generated_rows_and_adds_the_outbox(tmp_path: Path) -> None:
    from mvd.monitoring.store import SCHEMA as FULL

    old = Store(tmp_path / "old.db", [type(FULL)("monitoring", FULL.migrations[:1])])
    with old.transaction() as conn:
        for source in ("argos.silence", "backup-script", "monitoring.http"):
            body = json.dumps({**obs(Status.HEALTHY).to_dict(), "source": source})
            conn.execute(
                "INSERT INTO monitoring_observation (check_id, observed_at, status, body)"
                " VALUES ('web-app.c', ?, 'healthy', ?)",
                (T0.isoformat(), body),
            )
    old.close()
    ledger = Ledger(Store(tmp_path / "old.db", [FULL]))
    with ledger._store.reading() as conn:
        flags = conn.execute("SELECT generated FROM monitoring_observation ORDER BY id").fetchall()
    assert [f[0] for f in flags] == [1, 0, 1]
    assert ledger.pending_notices() == []


def test_notices_are_claimed_once_and_given_back(ledger: Ledger) -> None:
    ledger.add_notice("web-app.c0", None, "opened", 2, obs(Status.FAILED), T0)
    (notice,) = ledger.pending_notices()
    hour = timedelta(minutes=10)
    assert ledger.claim_notices([notice.id], T0, hour) == [notice.id]
    assert ledger.claim_notices([notice.id], T0, hour) == []  # someone has it
    assert ledger.claim_notices([notice.id], T0 + timedelta(minutes=11), hour) == [notice.id]
    ledger.finish_notices([notice.id], T0, sent=False)
    assert ledger.claim_notices([notice.id], T0, hour) == [notice.id]
    ledger.finish_notices([notice.id], T0, sent=True)
    assert ledger.pending_notices() == []


def test_closed_incidents_come_by_when_they_ended(ledger: Ledger) -> None:
    long = ledger.open_incident("a.http", "a", 2, Status.FAILED, T0)
    ledger.open_incident("b.http", "b", 2, Status.FAILED, T0 + timedelta(hours=1))
    ledger.close_incident("b.http", T0 + timedelta(hours=2), by="monitoring", reason="recovered")
    ledger.close_incident("a.http", T0 + timedelta(days=3), by="monitoring", reason="recovered")
    assert ledger.incidents("closed", 1)[0].id == long


# -- a month of measurements, and a clock that jumped ---------------------------------------


def steps(ledger: Ledger, ask: Callable[[], object]) -> int:
    """How much work the database has with ``ask``, in thousands of its own steps."""
    count = 0

    def tick() -> int:
        nonlocal count
        count += 1
        return 0

    with ledger._store.reading() as conn:
        conn.set_progress_handler(tick, 1000)
    ask()
    with ledger._store.reading() as conn:
        conn.set_progress_handler(None, 0)
    return count


def test_a_month_of_measurements_is_not_read_for_every_report(ledger: Ledger) -> None:
    rows = 5000
    times = [(T0 - timedelta(minutes=rows - n)).isoformat() for n in range(rows)]
    with ledger._store.transaction() as conn:
        conn.executemany(
            "INSERT INTO monitoring_observation"
            " (check_id, observed_at, status, body, generated, received_at)"
            " VALUES (?, ?, 'healthy', '{}', 0, ?)",
            [(check, at, at) for at in times for check in ("a", "b")],
        )
    found: list[object] = []

    def ask() -> None:
        found.append(ledger.last_received("a", T0 - timedelta(seconds=90), T0))
        found.append(ledger.last_received("a", T0 - timedelta(seconds=30), T0))
        ago, minute = T0 - timedelta(days=1), timedelta(minutes=1)
        found.append(ledger.silent_at("a", ago, minute, minute / 2))
        found.append(ledger.prune(T0 - timedelta(minutes=rows - 2)))

    assert steps(ledger, ask) < 10
    assert found == [T0 - timedelta(minutes=1), None, False, 4]


def test_prune_drops_the_old_rows_of_every_check(ledger: Ledger) -> None:
    for check in ("a", "b", "c"):
        for days in (40, 35, 1) if check != "c" else (40, 35):
            ledger.add_observation(check, obs(Status.HEALTHY, T0 - timedelta(days=days)))
    assert ledger.prune(T0 - timedelta(days=30)) == 5
    kept = {check: ledger.latest(check) for check in ("a", "b", "c")}
    assert {c: (T0 - o.observed_at).days for c, o in kept.items() if o} == {"a": 1, "b": 1, "c": 35}
    assert ledger.prune(T0) == 0


def test_an_empty_history_can_be_pruned(ledger: Ledger) -> None:
    assert ledger.prune(T0) == 0


def test_a_clock_that_ran_ahead_does_not_stop_the_measuring(ledger: Ledger) -> None:
    ahead = T0 + timedelta(days=2)
    assert len(run_once(ledger, ahead)) == 2
    # The clock is right again: measured at once, not in two days.
    assert len(run_once(ledger, T0)) == 2
    assert len(run_once(ledger, T0 + timedelta(seconds=30))) == 0
    assert len(run_once(ledger, T0 + timedelta(minutes=10))) == 2
    latest = ledger.latest(PULL_CHECK.id, T0 + timedelta(minutes=10))
    assert latest is not None
    assert latest.observed_at == T0 + timedelta(minutes=10)


def test_measuring_goes_on_when_the_time_of_the_clock_that_ran_ahead_comes(ledger: Ledger) -> None:
    """The rows of that clock are still there when their time comes."""
    for minute in range(40):
        run_once(ledger, T0 + timedelta(minutes=60 + minute))
    every = timedelta(seconds=PULL_CHECK.interval_seconds)
    now = T0 + timedelta(minutes=40)
    while now < T0 + timedelta(minutes=125):
        assert PULL_CHECK.id in {o.check.id for o in run_once(ledger, now)}, now
        latest = ledger.latest(PULL_CHECK.id, now)
        assert latest is not None
        assert latest.observed_at == now
        now += every


def test_late_results_do_not_push_the_current_one_aside(ledger: Ledger) -> None:
    run_once(ledger, T0)
    for hours in (4, 3):
        # As the agents' late results are stored: without a moment of receipt.
        ledger.add_observation(PULL_CHECK.id, obs(Status.FAILED, T0 - timedelta(hours=hours)))
    latest = ledger.latest(PULL_CHECK.id, T0)
    assert latest is not None
    assert latest.observed_at == T0


def test_a_clock_that_fell_back_does_not_hide_the_last_measurement(ledger: Ledger) -> None:
    run_once(ledger, T0)
    run_once(ledger, T0 - timedelta(days=5))  # for one round
    later = T0 + timedelta(minutes=1)
    assert len(run_once(ledger, later)) == 2
    latest = ledger.latest(PULL_CHECK.id, later)
    assert latest is not None
    assert latest.observed_at == later


def test_a_clock_that_ran_ahead_does_not_hold_back_the_reminders(ledger: Ledger) -> None:
    state = CheckState(incident_open=True, last_notified=T0 + timedelta(days=2))
    assert should_notify(state, [], T0, P, 1)
    assert not should_notify(replace(state, last_notified=T0), [], T0, P, 1)


def test_a_notice_claimed_by_a_clock_that_ran_ahead_is_still_sent(ledger: Ledger) -> None:
    ledger.add_notice("web-app.http", None, "opened", 2, obs(Status.FAILED), T0)
    (notice,) = ledger.pending_notices()
    stale = timedelta(minutes=10)
    assert ledger.claim_notices([notice.id], T0 + timedelta(days=2), stale) == [notice.id]
    assert ledger.claim_notices([notice.id], T0, stale) == [notice.id]
    assert ledger.claim_notices([notice.id], T0 + timedelta(minutes=1), stale) == []
