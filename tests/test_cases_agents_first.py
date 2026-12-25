"""Other cases than monitoring problems, with the agents first. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_agents_first import HOUR, MINUTE
from test_push import Browser, _device
from test_push_senders import queued
from test_settings_part2 import confirm, maintainer

import mvd.concierge.cases as cases_module
import mvd.core.settings as settings_module
import mvd.tasks.store as tasks_module
from mvd import app, concierge
from mvd.app import build_core, create_app
from mvd.concierge.cases import PERSON, WORKING, Cases
from mvd.core.care import AGENTS, FIRST
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Kind
from mvd.core.settings import LANGUAGE


class Night:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        self.mails: list[tuple[str, str]] = []
        self.refuse = False
        self.core: Core = build_core(root / "data", mail_sender=self._send)
        create_app(self.core)
        for module in (cases_module, tasks_module, settings_module):
            monkeypatch.setattr(module, "utc_now", lambda: self.now.isoformat())
        self.boss = maintainer(self.core)
        confirm(self.core, self.boss, "boss@example.test")
        self.one = self.core.identities.add("one", Kind.AGENT)
        self.core.settings.save(LANGUAGE, "en", "person:maintainer")
        self.cases = Cases(self.core.store)

    def _send(self, to: str, subject: str, text: str) -> None:
        if self.refuse:
            raise OSError("no mail server")
        self.mails.append((subject, text))

    def first(self) -> None:
        self.core.settings.save(FIRST, AGENTS, "person:maintainer")
        self.now += MINUTE

    def silent(self, machine: str = "server-a") -> str:
        data = {"machine": machine, "last_seen": "yesterday"}
        self.core.events.publish("system.machine.silent", "operator:cli", data)
        return self.cases.all(open_only=True)[0].id

    def back(self) -> None:
        self.core.events.publish("system.machine.back", "operator:cli", {"machine": "server-a"})

    def round(self, after: timedelta = MINUTE) -> None:
        self.now += after
        concierge.tell_case_news(self.core, app._who_is_on_case, self.now)


@pytest.fixture
def night(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Night:
    made = Night(tmp_path, monkeypatch)
    made.first()
    return made


def test_a_case_nobody_takes_up_reaches_the_person_after_an_hour_once(night: Night) -> None:
    night.silent()
    night.round(HOUR - MINUTE)
    assert night.mails == []
    night.round()
    night.round(HOUR)
    ((subject, text),) = night.mails
    assert subject == "MVD: Needs attention: Machine silent: server-a"
    assert translate("mail.story.untaken", "en") in text


def test_with_a_device_that_is_a_push_as_chosen(night: Night) -> None:
    _device(night.core, night.boss, Browser())
    night.silent()
    assert queued(night.core, night.boss) == []
    night.round(HOUR)
    night.round(HOUR)
    (found,) = queued(night.core, night.boss)
    assert found["title"] == "Vraagt aandacht / Needs attention"
    assert found["body"] == "Machine stil / Machine silent: server-a"
    assert night.mails == []


def test_who_is_on_it_holds_it_back(night: Night) -> None:
    case = night.silent()
    night.cases.note(night.one, case, "On it.", WORKING)
    night.round(4 * HOUR - MINUTE)
    assert night.mails == []
    night.round(2 * MINUTE)
    assert "one: On it." in night.mails[0][1]


def test_solved_says_who_did_what(night: Night) -> None:
    _device(night.core, night.boss, Browser())
    case = night.silent()
    night.cases.note(night.one, case, "Its plug was out; it is back in.", WORKING)
    night.back()
    night.round()
    assert night.mails == []
    night.round(HOUR / 2)
    ((subject, text),) = night.mails
    assert subject == "MVD: Solved: Machine silent: server-a"
    assert "one: Its plug was out; it is back in." in text
    assert queued(night.core, night.boss) == []


def test_closed_by_an_agent_is_told_and_by_a_person_is_not(night: Night) -> None:
    night.cases.close(night.boss, night.silent("server-b"), "I know.")
    night.round()
    assert night.mails == []
    night.cases.close(night.one, night.silent(), "It was the test of today.")
    night.round()
    assert "one: It was the test of today." in night.mails[0][1]


def test_over_by_itself_is_told_only_when_people_had_heard_of_it(night: Night) -> None:
    night.silent()
    night.back()
    night.round(HOUR)
    assert night.mails == []
    night.silent()
    night.round(HOUR)
    night.back()
    night.round()
    assert [translate("mail.story.passed", "en") in text for _, text in night.mails] == [
        False,
        True,
    ]


def test_what_only_a_person_can_do_is_told_at_once(night: Night) -> None:
    case = night.silent()
    night.cases.note(night.one, case, "Put the plug back in.", PERSON)
    night.round()
    night.round(24 * HOUR)
    ((subject, text),) = night.mails
    assert subject.startswith("MVD: You have to do something")
    assert "one: Put the plug back in." in text


def test_a_failing_mail_is_tried_again_and_the_quiet_hours_count(night: Night) -> None:
    night.now = datetime(2026, 12, 11, 22, 30, tzinfo=UTC)  # 23:30 in Amsterdam
    night.silent()
    night.round(HOUR)
    assert night.mails == []
    night.refuse = True
    night.round(9 * HOUR)
    night.refuse = False
    night.round()
    assert len(night.mails) == 1


def test_cases_from_before_the_choice_are_not_told_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    night = Night(tmp_path, monkeypatch)
    case = night.silent()
    night.round(MINUTE)
    night.first()
    night.round(3 * HOUR)
    assert night.mails == []
    night.cases.note(night.one, case, "Put the plug back in.", PERSON)
    night.round()
    assert len(night.mails) == 1


def test_a_problem_of_monitoring_and_the_vault_tell_their_own_people(night: Night) -> None:
    night.core.events.publish("monitoring.incident.opened", "operator:cli", {"check": "web-a"})
    night.round(2 * HOUR)
    assert night.mails == []


def test_the_net_goes_off_when_nobody_can_say_who_is_on_it(night: Night) -> None:
    def broken(*_: object) -> object:
        raise RuntimeError("database is locked")

    night.silent()
    night.now += HOUR
    concierge.tell_case_news(night.core, broken, night.now)  # type: ignore[arg-type]
    assert len(night.mails) == 1
