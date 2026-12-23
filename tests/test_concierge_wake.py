"""The Concierge is woken (ADR 0009 decision 5): by a new case or news on one, by a message
to it; and a reply wakes the agent it answers."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mvd.app import build_core
from mvd.concierge.cases import Cases
from mvd.concierge.threads import ASK, THREAD_READ, THREAD_REPLY, Threads
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

SOON = timedelta(minutes=7)
HOOK = "https://agent.example.test/wake"
T0 = (datetime.now(UTC) - timedelta(minutes=1)).replace(microsecond=0)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


class Inbox:
    def __init__(self) -> None:
        self.entities: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str], body: bytes) -> None:
        self.entities.append(json.loads(body)["entity"])


def _setup(core: Core) -> tuple[Principal, Principal, Principal]:
    person = core.identities.add("maintainer", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, role="admin")
    for action in ("core.role.manage", "core.grant.manage", "core.wake.manage", ASK):
        core.permissions.grant(person, by=person, bootstrap=True, pattern=action)
    role = core.roles.create_role("concierge", by=person)
    for pattern in (ASK, THREAD_READ, THREAD_REPLY):
        core.permissions.grant_holder(role.holder, by=person, pattern=pattern)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=person, principal=agent)
    token = core.identities.issue_token(agent.id, "t", assignment=assignment.id)[1]
    concierge = core.identities.authenticate(token)
    assert concierge is not None
    asker = core.identities.add("agent-b", Kind.AGENT)
    for who in (agent, asker):
        core.wakes.set_webhook(who.id, HOOK, person)
    return person, concierge, asker


def test_a_new_case_and_news_wake_the_concierge_once_each(core: Core) -> None:
    start = datetime.now(UTC)
    _, concierge, _ = _setup(core)
    data = {"check": "c1", "incident": 1, "severity": "high", "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", data)
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=start) == 0  # whoever caused it may clear it
    assert core.wakes.deliver_due(inbox, now=start + SOON) == 1
    assert inbox.entities == [concierge.id]
    core.events.publish("monitoring.incident.opened", "monitoring", data)  # the same again
    assert core.wakes.deliver_due(inbox, now=start + 2 * SOON) == 0


def test_a_message_wakes_the_concierge_and_a_reply_the_asker(core: Core) -> None:
    _, concierge, asker = _setup(core)
    threads = Threads(core.store, core.audit, core.wakes)
    thread, _ = threads.open(asker, "hello")
    inbox = Inbox()
    core.wakes.deliver_due(inbox, now=T0)
    assert inbox.entities == [concierge.id]
    threads.reply(concierge, thread.id, "hi")
    core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2))
    assert inbox.entities == [concierge.id, asker.id]


def _watcher(core: Core, person: Principal, *, watch: bool) -> Principal:
    """An agent in role "one"; with ``watch`` the role is granted concierge.case.watch."""
    from mvd.concierge.cases import CASE_READ, CASE_WATCH

    role = core.roles.create_role("one" if watch else "other", by=person)
    core.permissions.grant_holder(role.holder, by=person, pattern=CASE_READ)
    if watch:
        core.permissions.grant_holder(role.holder, by=person, pattern=CASE_WATCH)
    agent = core.identities.add("one-ai" if watch else "other-ai", Kind.AGENT)
    core.roles.assign(role.id, by=person, principal=agent)
    core.wakes.set_webhook(agent.id, HOOK, person)
    return agent


def _incident(core: Core, what: str, number: int = 1, **more: Any) -> None:
    data = {"check": f"c{number}", "incident": number, **more}
    if what == "opened":
        data |= {"status": "down", "system": "s"}
    core.events.publish(f"monitoring.incident.{what}", "monitoring", data)


def test_a_watching_role_is_woken_for_what_is_still_open(core: Core) -> None:
    start = datetime.now(UTC)
    person, concierge, _ = _setup(core)
    watcher = _watcher(core, person, watch=True)
    _watcher(core, person, watch=False)
    _incident(core, "opened", severity=2)
    inbox = Inbox()
    core.wakes.deliver_due(inbox, now=start + SOON)
    assert sorted(inbox.entities) == sorted([concierge.id, watcher.id])
    # It recovers: nobody is called for that, and nobody is reminded of it either.
    _incident(core, "closed", how="recovered")
    for minutes in (10, 70, 200):
        assert core.wakes.deliver_due(inbox, now=start + timedelta(minutes=minutes)) == 0


def test_the_worst_kind_does_not_wait(core: Core) -> None:
    start = datetime.now(UTC)
    _, concierge, _ = _setup(core)
    _incident(core, "opened", severity=1)
    inbox = Inbox()
    core.wakes.deliver_due(inbox, now=start)
    assert inbox.entities == [concierge.id]


def test_nobody_is_woken_for_a_case_that_is_over_or_picked_up(core: Core) -> None:
    start = datetime.now(UTC)
    _, concierge, _ = _setup(core)
    cases = Cases(core.store)
    _incident(core, "opened", 1, severity=2)
    _incident(core, "opened", 2, severity=2)
    _incident(core, "closed", 1, how="recovered")
    [case] = cases.all(open_only=True)
    cases.note(concierge, case.id, "I am on it")
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=start + SOON) == 0
    option = core.wakes.get(concierge.id)
    assert option is not None
    assert option.pending_since is None
    # News after the note wakes again.
    core.events.publish(
        "monitoring.incident.opened",
        "monitoring",
        {"check": "c2", "incident": 3, "severity": 3, "status": "down", "system": "s"},
    )
    assert core.wakes.deliver_due(inbox, now=start + 2 * SOON) == 1


def test_a_wildcard_grant_does_not_make_a_role_watch(core: Core) -> None:
    from mvd.concierge import watching_roles

    person, _, _ = _setup(core)
    role = core.roles.create_role("broad", by=person)
    core.permissions.grant_holder(role.holder, by=person, pattern="concierge.*")
    assert "broad" not in watching_roles(core)


def test_a_scoped_watch_grant_does_not_make_a_role_watch(core: Core) -> None:
    from mvd.concierge import watching_roles

    person, _, _ = _setup(core)
    role = core.roles.create_role("narrow", by=person)
    core.permissions.grant_holder(
        role.holder, by=person, pattern="concierge.case.watch", scope="service:app-a"
    )
    assert "narrow" not in watching_roles(core)


def test_a_case_goes_along_with_what_is_called_for_anyway(core: Core) -> None:
    start = datetime.now(UTC)
    _, concierge, asker = _setup(core)
    _incident(core, "opened", severity=2)
    Threads(core.store, core.audit, core.wakes).open(asker, "hello")
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=start) == 1
    # The agent was told, so its reminder still knows the case is open.
    assert core.wakes.deliver_due(inbox, now=start + timedelta(minutes=62)) == 1
    assert inbox.entities == [concierge.id] * 2


def test_news_does_not_put_a_wake_off_for_ever(core: Core) -> None:
    start = datetime.now(UTC)
    _setup(core)
    for number in range(1, 4):
        core.events.publish(
            "monitoring.incident.opened",
            "monitoring",
            {"check": "c1", "incident": number, "severity": 2, "status": "down", "system": "s"},
        )
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE concierge_case_entry SET at = ? WHERE seq ="
            " (SELECT MIN(seq) FROM concierge_case_entry)",
            ((start - SOON).isoformat(),),
        )
    assert core.wakes.deliver_due(Inbox(), now=start) == 1
