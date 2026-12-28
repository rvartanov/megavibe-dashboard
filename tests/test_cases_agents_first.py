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
from mvd.concierge.cases import PERSON, VAULT_READS, WORKING, Cases
from mvd.core.care import AGENTS, FIRST
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Kind
from mvd.core.settings import LANGUAGE
from mvd.tasks import Service as Tasks


class Night:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        self.mails: list[tuple[str, str]] = []
        self.to: list[str] = []
        self.refuse = False
        self.core: Core = build_core(root / "data", mail_sender=self._send)
        create_app(self.core)
        for module in (cases_module, tasks_module, settings_module):
            monkeypatch.setattr(module, "utc_now", lambda: self.now.isoformat())
        self.boss = maintainer(self.core)
        confirm(self.core, self.boss, "boss@example.test")
        self.one = self.core.identities.add("one", Kind.AGENT)
        for right in ("tasks.task.*", "tasks.board.*"):
            self.core.permissions.grant(self.one, by=self.boss, bootstrap=True, pattern=right)
        self.core.settings.save(LANGUAGE, "en", "person:maintainer")
        self.cases = Cases(self.core.store)

    def _send(self, to: str, subject: str, text: str, html: str) -> None:
        if self.refuse:
            raise OSError("no mail server")
        self.mails.append((subject, text))
        self.to.append(to)
        self.html = html

    def first(self) -> None:
        self.core.settings.save(FIRST, AGENTS, "person:maintainer")
        self.now += MINUTE

    def silent(self, machine: str = "server-a") -> str:
        data = {"machine": machine, "last_seen": "yesterday"}
        self.core.events.publish("system.machine.silent", "operator:cli", data)
        return self.cases.all(open_only=True)[0].id

    def back(self) -> None:
        self.core.events.publish("system.machine.back", "operator:cli", {"machine": "server-a"})

    def heard(self, machine: str = "server-a") -> str:
        """A case that nobody took up in time, so the person knows of it."""
        case = self.silent(machine)
        self.round(HOUR)
        assert translate("mail.story.untaken", "en") in self.mails[-1][1]
        self.mails.clear()
        return case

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
    assert "\nOn it." in night.mails[0][1]


def test_solved_says_who_did_what(night: Night) -> None:
    case = night.heard()
    _device(night.core, night.boss, Browser())
    night.cases.note(night.one, case, "Its plug was out; it is back in.", WORKING)
    night.back()
    night.round()
    assert night.mails == []
    night.round(HOUR / 2)
    ((subject, text),) = night.mails
    assert subject == "MVD: Solved: Machine silent: server-a"
    assert "\nIts plug was out; it is back in." in text
    assert queued(night.core, night.boss) == []


def test_closed_by_an_agent_is_told_and_by_a_person_is_not(night: Night) -> None:
    night.cases.close(night.boss, night.heard("server-b"), "I know.")
    night.round()
    assert night.mails == []
    night.cases.close(night.one, night.heard(), "It was the test of today.")
    night.round()
    assert "\nIt was the test of today." in night.mails[0][1]


def test_solved_before_anyone_heard_of_it_is_not_told(night: Night) -> None:
    """However it ended: work with a note, a task that was done, or closed by an agent."""
    _device(night.core, night.boss, Browser())
    case = night.silent()
    night.cases.note(night.one, case, "Its plug was out; it is back in.", WORKING)
    night.back()
    night.round(HOUR)
    case = night.silent()
    _close(night, _task(night, case), note="The plug is back in.")
    night.round(HOUR)  # the case is still open
    night.round(6 * HOUR)
    night.back()
    night.round(HOUR)
    night.cases.close(night.one, night.silent(), "It was the test of today.")
    night.round(HOUR)
    assert (night.mails, queued(night.core, night.boss)) == ([], [])
    assert len(night.cases.all(open_only=False)) == 3  # it stays in MVD


def test_who_had_to_do_something_hears_that_it_is_solved(night: Night) -> None:
    case = night.silent()
    night.cases.note(night.one, case, "Put the plug back in.", PERSON)
    night.round()
    night.cases.note(night.one, case, "The plug is back in.", WORKING)
    night.back()
    night.round(HOUR)
    assert [s.split(":")[1] for s, _ in night.mails] == [" You have to do something", " Solved"]


def test_only_who_heard_of_it_hears_how_it_ended(night: Night) -> None:
    """Per person: somebody who began to watch later gets no word about the end."""
    core, boss = night.core, night.boss
    for action in ("core.role.manage", "core.grant.manage", "concierge.case.watch"):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=action)
    role = core.roles.create_role("night-watch", by=boss)
    core.permissions.grant_holder(role.holder, by=boss, pattern="concierge.case.watch")

    def watch(name: str) -> None:
        person = core.identities.add(name, Kind.PERSON)
        confirm(core, person, f"{name}@example.test")
        core.roles.assign(role.id, by=boss, principal=person)

    watch("person-a")
    case = night.heard()
    watch("person-b")
    night.cases.close(night.one, case, "It was the test of today.")
    night.round()
    assert night.to == ["person-a@example.test", "person-a@example.test"]


def test_a_new_round_that_nobody_heard_of_ends_in_silence(night: Night) -> None:
    case = night.heard()
    _close(night, _task(night, case), note="The plug is back in.")
    night.round(HOUR / 2)
    assert len(night.mails) == 1
    night.silent()  # the same case, seen again
    _close(night, _task(night, case), note="Again.")
    night.round(HOUR)
    night.back()
    night.round(HOUR)
    assert len(night.mails) == 1


def test_a_signal_in_between_does_not_lose_the_end(night: Night) -> None:
    """Who heard that nobody took it up hears the end, also when it was seen again meanwhile."""
    case = night.heard()
    _close(night, _task(night, case), note="The plug is back in.")
    night.now += MINUTE
    night.silent()
    night.back()
    night.round(HOUR)
    assert len(night.mails) == 1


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
    assert "\nPut the plug back in." in text


def _task(night: Night, case: str, title: str = "Look at it") -> str:
    links = [{"kind": "case", "ref": case}]
    made = Tasks(night.core, night.core.perform).create(night.boss, title, owner="one", links=links)
    return str(made["id"])


def _close(night: Night, task: str, outcome: str = "done", note: str = "") -> None:
    Tasks(night.core, night.core.perform).close(night.boss, task, outcome, note)


def test_done_work_is_told_once_also_while_the_case_stays_open(night: Night) -> None:
    case = night.heard()
    _close(night, _task(night, case), note="The plug is back in.")
    night.round(HOUR / 2 - MINUTE)
    assert night.mails == []
    night.round()
    ((subject, text),) = night.mails
    assert subject == "MVD: Solved: Machine silent: server-a"
    assert "\nThe plug is back in." in text
    night.round(6 * HOUR)  # no word that nobody took it up
    night.cases.close(night.one, case, "It was a trial.")
    night.round()
    assert len(night.mails) == 1


def test_done_work_after_which_the_signal_clears_is_solved_too(night: Night) -> None:
    _close(night, _task(night, night.heard()), note="The plug is back in.")
    night.now += MINUTE
    night.back()
    night.round(HOUR / 2)
    night.round(HOUR)
    ((subject, text),) = night.mails
    assert subject == "MVD: Solved: Machine silent: server-a"
    assert "The plug is back in." in text


@pytest.mark.parametrize(
    ("outcome", "note"), [("dropped", "Not needed."), ("refused", "Not ours."), ("done", "")]
)
def test_work_that_was_not_done_or_says_nothing_leaves_the_net(
    night: Night, outcome: str, note: str
) -> None:
    _close(night, _task(night, night.silent()), outcome, note)
    night.round(HOUR - MINUTE)
    assert night.mails == []
    night.round()
    ((subject, _),) = night.mails
    assert subject.startswith("MVD: Needs attention")


def test_an_open_task_means_that_it_is_not_solved(night: Night) -> None:
    case = night.heard()
    first, second = _task(night, case), _task(night, case, "The other half")
    _close(night, first, note="Half of it is done.")
    night.round(3 * HOUR)
    assert night.mails == []
    _close(night, second, note="The rest too.")
    night.round(HOUR / 2)
    ((subject, text),) = night.mails
    assert "Solved" in subject
    assert "Half of it is done." in text
    assert "The rest too." in text


def test_a_new_signal_or_a_person_starts_it_again(night: Night) -> None:
    case = night.heard()
    _close(night, _task(night, case), note="The plug is back in.")
    night.round(HOUR / 2)
    night.now += 5 * HOUR
    data = {"machine": "server-a", "last_seen": "today"}
    night.core.events.publish("system.machine.silent", "operator:cli", data)
    night.round(HOUR - MINUTE)
    assert len(night.mails) == 1
    night.round()
    assert night.mails[-1][0].startswith("MVD: Needs attention")
    assert "The plug is back in." not in night.mails[-1][1]
    night.cases.note(night.one, case, "Buy a new cable.", PERSON)
    night.round()
    assert night.mails[-1][0].startswith("MVD: You have to do something")
    assert len(night.mails) == 3


def test_unusual_reads_of_the_vault_stay_out_of_it(night: Night) -> None:
    case = night.cases.signal(VAULT_READS, "agent:one", key="case.signal.silent")
    assert case is not None
    _close(night, _task(night, case), note="It was a trial.")
    night.round(HOUR)
    assert night.mails == []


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


def test_more_signals_neither_lose_a_question_nor_put_off_the_net(night: Night) -> None:
    """After work that was done, the round begins at the first signal, not at the newest."""

    def seen(at: str) -> None:
        data = {"machine": "server-a", "last_seen": at}
        night.core.events.publish("system.machine.silent", "operator:cli", data)

    case = night.silent()
    _close(night, _task(night, case), note="The plug is back in.")
    night.now += MINUTE
    for n in range(4):
        seen(f"time {n}")
        night.round(HOUR / 2)
    ((subject, _),) = night.mails
    assert subject.startswith("MVD: Needs attention")
    night.cases.note(night.one, case, "Buy a new cable.", PERSON)
    night.now += MINUTE
    seen("today")
    night.round()
    assert night.mails[-1][0].startswith("MVD: You have to do something")
    assert len(night.mails) == 2


def test_a_case_opened_again_is_told_again(night: Night) -> None:
    case = night.heard()
    night.cases.close(night.one, case, "It was the test of today.")
    night.round()
    night.cases.reopen(night.boss, case, "It is still silent.")
    night.round(HOUR - MINUTE)
    assert len(night.mails) == 1
    night.round()
    assert night.mails[-1][0].startswith("MVD: Needs attention")
    night.cases.close(night.one, case, "Now it was the cable.")
    night.round()
    night.round(HOUR)
    assert "\nNow it was the cable." in night.mails[-1][1]
    assert len(night.mails) == 3


def test_opening_a_case_again_is_no_work_on_it(night: Night) -> None:
    case = night.heard()
    night.cases.close(night.one, case, "It was the test of today.")
    night.round()
    night.cases.reopen(night.boss, case, "It is still silent.")
    night.silent()
    night.round(HOUR)
    night.back()
    night.round(HOUR)
    assert translate("mail.story.passed", "en") in night.mails[-1][1]
