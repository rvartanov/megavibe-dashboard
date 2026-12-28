"""A problem goes to the agents first, and people hear how it ends: solved, something only they can
do, or nobody on it in time. Synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_monitoring_api import REGISTRY, World
from test_push import Browser, _device
from test_push_senders import queued
from test_settings_part2 import confirm, mail_env, maintainer

import mvd.concierge.cases as cases_module
import mvd.tasks.store as tasks_module
from mvd import app, monitoring
from mvd.app import DOMAINS, build_core, create_app
from mvd.concierge.cases import PERSON, WORKING, CaseError, Cases
from mvd.core.care import AGENTS, FIRST
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Kind, Principal
from mvd.core.settings import LANGUAGE
from mvd.monitoring import notify
from mvd.monitoring.model import Status
from mvd.monitoring.monitors import PullType
from mvd.tasks import Service as Tasks

MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


class Estate:
    """One http check, a person who gets notices, and the agent ``one`` in the role of sysadmin."""

    def __init__(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, severity: int = 2, first: bool = True
    ) -> None:
        self.world = World(root)
        self.mails: list[notify.Mail] = []
        self.refuse = False
        only = REGISTRY[: REGISTRY.index('[[check]]\nid = "web-app.backup"')]
        registry = root / "monitoring.toml"
        registry.write_text(only.replace("severity = 1", f"severity = {severity}"))
        self.settings = monitoring.Settings(
            registry=registry,
            pull={"http": PullType(self.world.measure, lambda check: None)},
            clock=lambda: self.world.now,
            environ={},
            send=self._send,
            on_it=app.MONITORING.on_it,
        )
        domains = [
            monitoring.domain(self.settings) if d.name == "monitoring" else d for d in DOMAINS
        ]
        self.core: Core = build_core(root / "data", domains=domains, environ=mail_env(root))
        for module in (cases_module, tasks_module):
            monkeypatch.setattr(module, "utc_now", lambda: self.world.now.isoformat())
        create_app(self.core)  # connects the cases to the events
        self.boss = maintainer(self.core)
        confirm(self.core, self.boss, "boss@example.test")
        self.core.settings.save(LANGUAGE, "en", "person:maintainer")
        if first:
            self.core.settings.save(FIRST, AGENTS, "person:maintainer")
        agent = self.core.identities.add("one", Kind.AGENT)
        for right in ("concierge.case.*", "tasks.task.*", "tasks.board.*"):
            self.core.permissions.grant(agent, by=self.boss, bootstrap=True, pattern=right)
        self.one: Principal = agent
        self.service = monitoring.Service(self.core, self.settings)
        self.cases = Cases(self.core.store)
        self.tasks = Tasks(self.core, self.core.perform)

    def _send(self, mail: notify.Mail, config: notify.MailConfig) -> None:
        if self.refuse:
            raise notify.NotifyError("sending failed: OSError")
        self.mails.append(mail)

    def run(self, status: str | None = None, after: timedelta = MINUTE) -> None:
        if status:
            self.world.http = Status(status)
        self.world.now += after
        self.service.run()

    def fail(self) -> None:
        """The check is bad twice, so an incident opens now."""
        self.run("failed")
        self.run()
        assert len(self.service.ledger.open_incidents()) == 1

    def recover(self) -> None:
        for _ in range(3):
            self.run("healthy")
        assert self.service.ledger.open_incidents() == []

    def heard(self) -> None:
        """Nobody took it up in time, so the person knows of it."""
        self.run(after=HOUR)
        assert translate("mail.story.untaken", "en") in self.last
        self.mails.clear()

    @property
    def case(self) -> str:
        return self.cases.of_incident(1)[0]

    def note(self, text: str, state: str | None = None) -> None:
        self.cases.note(self.one, self.case, text, state)

    @property
    def last(self) -> str:
        return notify.render_text(self.mails[-1])


@pytest.fixture
def estate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Estate:
    return Estate(tmp_path, monkeypatch)


# -- the net ------------------------------------------------------------------------------


@pytest.mark.parametrize(("severity", "untaken"), [(1, HOUR / 4), (2, HOUR), (3, 24 * HOUR)])
def test_a_problem_without_a_reaction_reaches_the_person_in_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    severity: int,
    untaken: timedelta,
) -> None:
    estate = Estate(tmp_path, monkeypatch, severity)
    _device(estate.core, estate.boss, Browser())
    estate.fail()
    estate.run(after=untaken - MINUTE)
    assert (estate.mails, queued(estate.core, estate.boss)) == ([], [])
    estate.run()
    assert len(estate.mails) == 1
    assert translate("mail.story.untaken", "en") in estate.last
    assert len(queued(estate.core, estate.boss)) == 1


def test_a_concierge_that_fails_stops_no_clock(estate: Estate) -> None:
    """Its fixed words, a first look and a plain note say nothing about who is on it."""
    estate.fail()
    fixed = translate("concierge.ai.case.failed", "en")
    estate.cases.report(estate.one, estate.case, fixed, automatic=True)
    estate.cases.report(estate.one, estate.case, "It is down.")
    estate.note("I saw this too.")
    estate.run(after=HOUR)
    assert len(estate.mails) == 1
    assert fixed not in estate.last
    assert "\nI saw this too." in estate.last  # the last word; the rest is in MVD


def test_the_net_goes_off_when_nobody_can_say_who_is_on_it(
    estate: Estate, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_: Any) -> Any:
        raise RuntimeError("database is locked")

    object.__setattr__(estate.settings, "on_it", broken)
    estate.fail()
    estate.run(after=HOUR)
    assert len(estate.mails) == 1
    assert "database is locked" not in caplog.text


def test_who_took_it_up_and_falls_silent_is_told(estate: Estate) -> None:
    estate.fail()
    estate.run(after=HOUR / 2)
    estate.note("Looking at the disk.", WORKING)
    estate.run(after=4 * HOUR - MINUTE)
    assert estate.mails == []
    estate.run()
    assert translate("mail.story.silent", "en") in estate.last
    assert "\nLooking at the disk." in estate.last


def test_a_task_with_an_owner_counts_and_one_without_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, owner, mails in (("a", "one", 0), ("b", None, 1)):
        (tmp_path / name).mkdir()
        estate = Estate(tmp_path / name, monkeypatch)
        estate.fail()
        links = [{"kind": "incident", "ref": "1"}]
        estate.tasks.create(estate.boss, "Look at it", owner=owner, links=links)
        estate.run(after=2 * HOUR)
        assert len(estate.mails) == mails


def test_quiet_hours_hold_the_net_except_for_severity_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for severity, mails in ((1, 1), (2, 0)):
        root = tmp_path / str(severity)
        root.mkdir()
        estate = Estate(root, monkeypatch, severity)
        estate.world.now = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # 00:30 in Amsterdam
        estate.fail()
        estate.run(after=2 * HOUR)
        assert len(estate.mails) == mails
        if severity == 2:
            estate.run(after=8 * HOUR)
            assert len(estate.mails) == 1


def test_the_server_sends_when_the_scheduled_run_stands_still(estate: Estate) -> None:
    estate.fail()
    estate.world.now += HOUR
    estate.service.rescue()
    assert len(estate.mails) == 1
    estate.service.rescue()
    assert len(estate.mails) == 1  # once


def test_the_server_leaves_it_to_a_run_that_works(estate: Estate) -> None:
    estate.fail()
    estate.run(after=HOUR - 2 * MINUTE)
    estate.world.now += 3 * MINUTE
    estate.service.rescue()
    assert estate.mails == []


def test_a_failing_mail_is_tried_again(estate: Estate) -> None:
    estate.fail()
    estate.refuse = True
    estate.run(after=HOUR)
    estate.refuse = False
    estate.run()
    assert len(estate.mails) == 1


# -- something only a person can do -------------------------------------------------------


def test_what_only_a_person_can_do_reaches_them_at_once_and_once(estate: Estate) -> None:
    _device(estate.core, estate.boss, Browser())
    estate.fail()
    estate.note("Pay the bill of the host at https://pay.example.test/x today.", PERSON)
    estate.run()
    assert len(estate.mails) == 1
    assert estate.mails[0].subject.endswith("You have to do something: Example web app")
    assert "WHAT YOU HAVE TO DO\nPay the bill of the host at [link, see MVD] today." in estate.last
    assert "pay.example.test" not in estate.last
    (push,) = queued(estate.core, estate.boss)
    assert push["title"].endswith("You have to do something")
    for _ in range(3):
        estate.run(after=24 * HOUR)
    assert len(estate.mails) == 1


def test_a_person_who_heard_of_it_before_still_hears_what_to_do(estate: Estate) -> None:
    estate.fail()
    estate.run(after=HOUR)
    assert len(estate.mails) == 1
    estate.run()
    estate.note("Sign in to the host again.", PERSON)
    estate.run()
    assert len(estate.mails) == 2
    assert "Sign in to the host again." in estate.last


# -- how it ended -------------------------------------------------------------------------


def test_over_by_itself_before_anyone_acted_is_no_mail(estate: Estate) -> None:
    _device(estate.core, estate.boss, Browser())
    estate.fail()
    estate.cases.report(estate.one, estate.case, "It is down.")
    estate.recover()
    estate.run(after=HOUR)
    assert (estate.mails, queued(estate.core, estate.boss)) == ([], [])
    assert estate.service.ledger.pending_notices() == []
    assert estate.cases.get(estate.case).closed_at is not None  # it stays in MVD


def test_over_by_itself_is_one_mail_at_severity_1_or_when_it_was_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for severity, told in ((1, False), (2, True)):
        root = tmp_path / str(severity)
        root.mkdir()
        estate = Estate(root, monkeypatch, severity)
        estate.fail()
        if told:
            estate.run(after=HOUR)
        before = len(estate.mails)
        assert before == int(told)
        estate.recover()
        estate.run(after=HOUR)
        assert len(estate.mails) == before + 1
        assert translate("mail.story.passed", "en") in estate.last


def test_solved_by_an_agent_says_who_did_what(estate: Estate) -> None:
    estate.fail()
    estate.heard()
    _device(estate.core, estate.boss, Browser())
    estate.note("I am on it.", WORKING)
    estate.recover()
    assert estate.mails == []  # the last word may still come
    estate.note("The disk was full; I removed old logs.")
    estate.run()
    assert len(estate.mails) == 1
    assert estate.mails[0].subject.endswith("Solved: Example web app")
    assert "WHAT WAS WRONG\nAnswer is failed" in estate.last
    assert "SOLUTION\nThe disk was full; I removed old logs." in estate.last
    assert queued(estate.core, estate.boss) == []
    estate.run(after=24 * HOUR)
    assert len(estate.mails) == 1


@pytest.mark.parametrize("by_hand", [False, True])
def test_solved_before_anyone_heard_of_it_is_no_mail(estate: Estate, by_hand: bool) -> None:
    _device(estate.core, estate.boss, Browser())
    estate.fail()
    estate.note("The disk was full; I removed old logs.", WORKING)
    if by_hand:
        estate.run("healthy")
        estate.service.close_incident(1, "Moved to another host", "agent:one")
    else:
        estate.recover()
    estate.run(after=HOUR)
    estate.run(after=24 * HOUR)
    assert (estate.mails, queued(estate.core, estate.boss)) == ([], [])
    assert estate.service.ledger.pending_notices() == []
    texts = [str(e.body.get("note")) for e in estate.cases.entries(estate.case)]
    assert "The disk was full; I removed old logs." in texts  # it stays in MVD


def test_who_had_to_do_something_hears_that_it_is_solved(estate: Estate) -> None:
    estate.fail()
    estate.note("Sign in to the host again.", PERSON)
    estate.run()
    assert len(estate.mails) == 1
    estate.note("The sign-in worked.", WORKING)
    estate.recover()
    estate.run(after=HOUR)
    assert len(estate.mails) == 2
    assert estate.mails[-1].subject.endswith("Solved: Example web app")


def test_solved_at_severity_1_is_told_always(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    estate = Estate(tmp_path, monkeypatch, severity=1)
    estate.fail()
    estate.note("I restarted it.", WORKING)
    estate.recover()
    estate.run(after=HOUR / 2)
    assert len(estate.mails) == 1
    assert "SOLUTION\nI restarted it." in estate.last


def test_without_a_last_word_the_mail_goes_after_half_an_hour(estate: Estate) -> None:
    estate.fail()
    estate.heard()
    estate.note("I restarted it.", WORKING)
    estate.recover()
    estate.run(after=HOUR / 2)
    assert "SOLUTION\nI restarted it." in estate.last


def test_the_word_a_task_is_closed_with_is_in_the_mail(estate: Estate) -> None:
    estate.fail()
    estate.heard()
    links = [{"kind": "case", "ref": estate.case}]
    made = estate.tasks.create(estate.boss, "Look at it", owner="one", links=links)
    estate.recover()
    estate.tasks.close(estate.one, made["id"], "done", "The certificate had ended.")
    estate.run()
    assert "SOLUTION\nThe certificate had ended." in estate.last


def test_closed_by_hand_by_an_agent_is_told_and_by_the_person_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actors = (
        ("agent:one", 1),
        ("role:sysadmin via agent:one", 1),
        ("agent:one on behalf of person:maint-a", 1),
        ("person:maint-a", 0),
        ("role:sysadmin via person:maint-a", 0),
    )
    for number, (actor, mails) in enumerate(actors):
        root = tmp_path / str(number)
        root.mkdir()
        estate = Estate(root, monkeypatch)
        estate.fail()
        estate.heard()
        estate.run("healthy")
        estate.service.close_incident(1, "Moved to another host", actor)
        estate.run()
        assert len(estate.mails) == mails, actor
        if mails:
            assert "\nMoved to another host" in estate.last


def test_an_earlier_problem_does_not_speak_for_this_one(estate: Estate) -> None:
    """A case can be older than the problem: who was on that is not on this."""
    estate.fail()
    estate.note("I am on it.", WORKING)
    incident = estate.service.ledger.incident(1)
    assert incident is not None
    assert estate.service._on_it(incident).taken_at is not None
    later = replace(incident, opened_at=(estate.world.now + HOUR).isoformat())
    assert estate.service._on_it(later).taken_at is None


# -- the switch, and who reads what -------------------------------------------------------


def test_without_the_switch_all_stays_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    estate = Estate(tmp_path, monkeypatch, first=False)
    estate.fail()
    assert len(estate.mails) == 1
    assert "mail.story" not in estate.last
    estate.recover()
    assert len(estate.mails) == 2
    estate.world.now += HOUR
    estate.service.rescue()
    assert len(estate.mails) == 2


def test_turning_it_on_does_not_tell_old_problems_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    estate = Estate(tmp_path, monkeypatch, first=False)
    estate.fail()
    estate.core.settings.save(FIRST, AGENTS, "person:maintainer")
    estate.run()
    assert len(estate.mails) == 1


def test_turning_it_off_loses_nothing(estate: Estate) -> None:
    estate.fail()
    estate.core.settings.save(FIRST, "people", "person:maintainer")
    estate.run()
    assert len(estate.mails) == 1


def test_words_go_only_to_who_may_read_them(estate: Estate) -> None:
    reader = estate.core.identities.add("person-b", Kind.PERSON)
    confirm(estate.core, reader, "b@example.test")
    estate.core.settings.save(
        monitoring.service.RECIPIENTS, [estate.boss.id, reader.id], "person:maintainer"
    )
    estate.fail()
    estate.note("A private matter.", WORKING)
    estate.run(after=4 * HOUR)
    assert "A private matter." not in estate.last
    assert "WHO\none\nWhat was written about it is in MVD." in estate.last


def test_the_word_it_was_closed_with_goes_only_to_who_may_read_problems(estate: Estate) -> None:
    reader = estate.core.identities.add("person-b", Kind.PERSON)
    confirm(estate.core, reader, "b@example.test")
    estate.core.settings.save(
        monitoring.service.RECIPIENTS, [estate.boss.id, reader.id], "person:maintainer"
    )
    estate.fail()
    estate.heard()
    estate.run("healthy")
    estate.service.close_incident(1, "A private matter.", "agent:one")
    estate.run()
    assert estate.mails[-1].subject.endswith("Solved: Example web app")
    assert "A private matter." not in estate.last


def test_the_page_says_that_the_agents_look_first(estate: Estate) -> None:
    estate.fail()
    (row,) = estate.service.incidents()
    assert (row["agents_first"], row["notified_at"]) == (True, None)
    estate.run(after=HOUR)
    (row,) = estate.service.incidents()
    assert (row["agents_first"], row["notified_at"] is not None) == (False, True)


# -- the note -----------------------------------------------------------------------------


def test_a_closed_case_takes_a_last_note_only_when_its_signal_cleared(estate: Estate) -> None:
    estate.fail()
    estate.recover()
    estate.note("The cause was a full disk.")
    with pytest.raises(CaseError):
        estate.note("I am on it.", WORKING)
    with pytest.raises(CaseError):
        estate.cases.note(estate.one, estate.case, "x", "asleep")


def test_the_state_of_a_note_comes_in_through_the_web(estate: Estate) -> None:
    estate.fail()
    client = TestClient(create_app(estate.core))
    token = estate.core.identities.issue_token(estate.one.id, "t")[1]
    auth = {"Authorization": f"Bearer {token}"}
    url = f"/api/concierge/cases/{estate.case}/notes"
    wrong = client.post(url, json={"note": "x", "state": "asleep"}, headers=auth)
    assert wrong.status_code == 422
    made = client.post(url, json={"note": "On it.", "state": WORKING}, headers=auth)
    assert made.status_code == 201, made.text
    assert estate.cases.care(estate.case).taken_at is not None
