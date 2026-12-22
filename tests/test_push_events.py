"""Pushes MVD sends itself for an event (ADR 0014 build steps 3 and 4): fixed titles without
message text, a choice per kind of event, quiet hours, and several events in one message.
Synthetic data only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_push import MVD, NOON, ORIGIN, Browser, Mail, Service, _device, person, signed_in

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.push import BUNDLE, EVENTS, PER_HOUR, PushError

LATER = NOON + BUNDLE
CONV = "#/conversations?c=cv_0123456789abcdef"
API = "/api/core/push/choices"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _mention(
    core: Core, who: Principal, by: str = "scout", link: str = CONV, **more: object
) -> str:
    return core.push.event(who, "mention", "push.event.mention", link, by, **{"now": NOON, **more})  # type: ignore[arg-type]


def test_an_event_has_a_fixed_title_a_name_and_a_link(core: Core) -> None:
    who, phone, service = person(core), Browser(), Service()
    _device(core, who, phone)
    assert _mention(core, who) == "queued"
    assert core.push.deliver_due(poster=service, now=NOON) == 0  # waits for more
    assert core.push.deliver_due(poster=service, now=LATER) == 1
    assert phone.decrypt(service.calls[0][2])["notification"] == {
        "title": "Je bent genoemd / You were mentioned",
        "body": "scout",
        "navigate": f"{MVD}/{CONV}",
    }


def test_events_shortly_after_each_other_become_one_message(core: Core) -> None:
    who, phone, service = person(core), Browser(), Service()
    _device(core, who, phone)
    _mention(core, who)
    _mention(core, who, "builder", "#/conversations?c=cv_fedcba9876543210")
    core.push.event(who, "task", "push.event.task", CONV, "T-42", now=NOON + timedelta(seconds=5))
    assert core.push.deliver_due(poster=service, now=LATER) == 1
    assert len(service.calls) == 1
    assert phone.decrypt(service.calls[0][2])["notification"] == {
        "title": "3 meldingen in MVD / 3 notices in MVD",
        "body": "Vermeldingen en privéberichten: 2, Taken: 1"
        " / Mentions and private messages: 2, Tasks: 1",
        "navigate": f"{MVD}/#/",
    }
    # What comes after the message went out starts a new one.
    _mention(core, who, now=LATER)
    assert core.push.deliver_due(poster=service, now=LATER + BUNDLE) == 1


def test_the_same_event_again_keeps_its_title_and_link(core: Core) -> None:
    who, phone, service = person(core), Browser(), Service()
    _device(core, who, phone)
    for _ in range(3):
        _mention(core, who)
    assert core.push.deliver_due(poster=service, now=LATER) == 1
    shown = phone.decrypt(service.calls[0][2])["notification"]
    assert shown["title"] == "Je bent genoemd / You were mentioned"
    assert shown["body"] == "scout (3x)"
    assert shown["navigate"] == f"{MVD}/{CONV}"


def test_events_in_the_quiet_hours_wait_together(core: Core) -> None:
    who = person(core)
    core.push.set_quiet(who, "23:00", "08:00", "UTC")
    night = datetime(2026, 6, 1, 23, 30, tzinfo=UTC)
    _mention(core, who, now=night)
    _mention(core, who, "builder", now=night + timedelta(hours=5))
    mail = Mail()
    assert core.push.deliver_due(mailer=mail, now=night + timedelta(hours=6)) == 0
    assert core.push.deliver_due(mailer=mail, now=datetime(2026, 6, 2, 8, 0, tzinfo=UTC)) == 1
    assert len(mail.sent) == 1


def test_an_urgent_event_goes_at_once_also_at_night(core: Core) -> None:
    who = person(core)
    night = datetime(2026, 6, 1, 23, 30, tzinfo=UTC)
    core.push.event(who, "monitoring", "push.event.problem", "", "web-a", urgent=True, now=night)
    mail = Mail()
    assert core.push.deliver_due(mailer=mail, now=night) == 1


def test_past_the_limit_events_wait_and_none_is_lost(core: Core) -> None:
    who, phone, service = person(core), Browser(), Service()
    _device(core, who, phone)
    at = NOON
    for _ in range(PER_HOUR):
        _mention(core, who, now=at)
        at += BUNDLE
        assert core.push.deliver_due(poster=service, now=at) == 1
    _mention(core, who, now=at)
    _mention(core, who, now=at)
    assert core.push.deliver_due(poster=service, now=at + BUNDLE) == 0
    assert core.push.deliver_due(poster=service, now=NOON + timedelta(hours=1)) == 1
    assert phone.decrypt(service.calls[-1][2])["notification"]["body"] == "scout (2x)"


def test_an_event_with_a_reference_is_told_once(core: Core) -> None:
    who = person(core)
    assert _mention(core, who, ref="m_1") == "queued"
    assert _mention(core, who, ref="m_1") == "told"
    assert _mention(core, who, ref="m_2") == "queued"


def test_only_an_active_person_gets_events(core: Core) -> None:
    agent = core.identities.add("agent-b", Kind.AGENT)
    assert _mention(core, agent) == "skipped"
    with pytest.raises(PushError):
        core.push.event(person(core), "nonsense", "push.event.mention", CONV)


def test_an_event_joins_the_transaction_around_it(core: Core) -> None:
    who = person(core)

    def fails_after() -> None:
        with core.store.unit():
            _mention(core, who, ref="m_1")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        fails_after()
    assert _mention(core, who, ref="m_1") == "queued"


# -- the choice per kind --------------------------------------------------------------


def test_the_choice_decides_push_mail_both_or_nothing(core: Core) -> None:
    who = person(core)
    _device(core, who, Browser())
    for way, pushed, mailed in (("push", 1, 0), ("mail", 0, 1), ("both", 1, 1), ("none", 0, 0)):
        core.push.set_choice(who, "mention", way)
        service, mail = Service(), Mail()
        assert _mention(core, who) == ("off" if way == "none" else "queued")
        core.push.deliver_due(poster=service, mailer=mail, now=LATER)
        assert (len(service.calls), len(mail.sent)) == (pushed, mailed), way


def test_both_gives_one_mail_when_the_device_fails_or_is_missing(core: Core) -> None:
    who = person(core)
    core.push.set_choice(who, "mention", "both")
    mail = Mail()
    _mention(core, who)
    core.push.deliver_due(mailer=mail, now=LATER)
    assert len(mail.sent) == 1
    _device(core, who, Browser())
    _mention(core, who, now=LATER)
    for minutes in range(1, 30, 5):
        core.push.deliver_due(
            poster=Service(503), mailer=mail, now=LATER + timedelta(minutes=minutes)
        )
    assert len(mail.sent) == 2


def test_the_choice_holds_for_messages_of_agents_but_not_for_security(core: Core) -> None:
    who = person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.push.set_choice(who, "message", "none")
    assert core.push.send(agent, who, "t", "x", now=NOON)["outcome"] == "off"
    assert core.push.from_system(who, "t", "x")["outcome"] == "queued"
    core.push.set_choice(who, "message", "mail")
    _device(core, who, Browser())
    core.push.send(agent, who, "t", "x", now=NOON)
    service, mail = Service(), Mail()
    core.push.deliver_due(poster=service, mailer=mail, now=NOON)
    assert (len(service.calls), len(mail.sent)) == (0, 1)


def test_a_message_by_push_and_mail_counts_once_for_the_limit(core: Core) -> None:
    who = person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    _device(core, who, Browser())
    core.push.set_choice(who, "message", "both")
    outcomes = [
        core.push.send(agent, who, "t", str(i), now=NOON)["outcome"] for i in range(PER_HOUR + 2)
    ]
    assert outcomes == ["queued"] * PER_HOUR + ["limited", "dropped"]


def test_a_person_reads_and_sets_their_choices_in_the_browser(core: Core) -> None:
    who = person(core)
    client = signed_in(core, who)
    found = client.get(API).json()
    assert [c["event"] for c in found] == list(EVENTS)
    assert {c["event"]: c["way"] for c in found} == {
        "approval": "both",
        "mention": "push",
        "task": "push",
        "case": "push",
        "monitoring": "both",
        "message": "push",
    }
    changed = client.put(API, json={"event": "task", "way": "none"}, headers=ORIGIN)
    assert {c["event"]: c["way"] for c in changed.json()}["task"] == "none"
    assert client.put(API, json={"event": "x", "way": "none"}, headers=ORIGIN).status_code == 422
    assert client.put(API, json={"event": "task", "way": "x"}, headers=ORIGIN).status_code == 422
    other = client.put(
        API, json={"event": "task", "way": "push"}, headers={"Origin": "https://x.example.test"}
    )
    assert other.status_code == 403


def test_a_token_does_not_change_a_choice(core: Core) -> None:
    who = person(core)
    _, token = core.identities.issue_token(who.id, "test")
    client = TestClient(create_app(core), base_url=MVD)
    answer = client.put(
        API,
        json={"event": "task", "way": "none"},
        headers={**ORIGIN, "Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 403


def test_a_message_queued_before_this_change_still_goes(tmp_path: Path) -> None:
    built = build_core(tmp_path / "data", origins=[MVD])
    path = built.store.path
    who = person(built)
    built.store.close()
    conn = sqlite3.connect(path)
    conn.executescript(
        "DROP TABLE push_choice; DROP TABLE push_told;"
        "ALTER TABLE push_message DROP COLUMN way; ALTER TABLE push_message DROP COLUMN bundle;"
        "DELETE FROM mvd_schema WHERE schema_name = 'push' AND version = 2;"
    )
    conn.execute(
        "INSERT INTO push_message (id, principal, sender, kind, title, body, link, urgent,"
        " created_at, due_at, state) VALUES ('pm_1', ?, 'x', 'message', 't', 'b', '#/', 0,"
        " '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', 'waiting')",
        (who.id,),
    )
    conn.commit()
    conn.close()
    again = build_core(tmp_path / "data", origins=[MVD])
    try:
        mail = Mail()
        assert again.push.deliver_due(mailer=mail, now=NOON) == 1
        assert mail.sent[0][1] == "t"
    finally:
        again.store.close()


def test_kinds_with_a_different_choice_share_one_message_and_one_limit(core: Core) -> None:
    who, service = person(core), Service()
    _device(core, who, Browser())
    core.push.set_choice(who, "task", "both")
    at = NOON
    for _ in range(PER_HOUR + 5):
        core.push.event(who, "task", "push.event.task", CONV, "T-1", now=at)
        _mention(core, who, now=at)
        at += timedelta(minutes=1)
        core.push.deliver_due(poster=service, mailer=Mail(), now=at)
    assert len(service.calls) == PER_HOUR


def test_a_shared_message_falls_back_to_mail_when_one_event_needs_it(core: Core) -> None:
    who, mail = person(core), Mail()
    _device(core, who, Browser())
    core.push.event(
        who, "monitoring", "push.event.problem", "", "web-a", mailed=True, now=NOON
    )  # both: the caller mails
    _mention(core, who)
    for minutes in range(1, 30, 5):
        core.push.deliver_due(
            poster=Service(503), mailer=mail, now=NOON + timedelta(minutes=minutes)
        )
    assert len(mail.sent) == 1


def test_what_must_always_go_is_mailed_next_to_the_push(core: Core) -> None:
    who = person(core)
    _device(core, who, Browser())
    for way, expected in (
        ("push", (True, True)),
        ("none", (True, True)),
        ("mail", (False, True)),
        ("both", (True, True)),
    ):
        core.push.set_choice(who, "monitoring", way)
        assert core.push.ways(who.id, "monitoring", always=True) == expected
