"""The Concierge is woken (ADR 0009 decision 5): by a new case or news on one, by a message
to it; and a reply wakes the agent it answers."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd.app import build_core
from mvd.concierge.threads import ASK, THREAD_READ, THREAD_REPLY, Threads
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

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
    _, concierge, _ = _setup(core)
    data = {"check": "c1", "incident": 1, "severity": "high", "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", data)
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    assert inbox.entities == [concierge.id]
    core.events.publish("monitoring.incident.opened", "monitoring", data)  # the same again
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2)) == 0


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


def test_a_watching_role_is_woken_on_opened_and_resolved_incidents(core: Core) -> None:
    person, concierge, _ = _setup(core)
    watcher = _watcher(core, person, watch=True)
    bystander = _watcher(core, person, watch=False)
    opened = {"check": "c1", "incident": 1, "severity": "high", "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", opened)
    inbox = Inbox()
    core.wakes.deliver_due(inbox, now=T0)
    assert sorted(inbox.entities) == sorted([concierge.id, watcher.id])
    assert bystander.id not in inbox.entities
    inbox.entities.clear()
    closed = {"check": "c1", "incident": 1, "how": "recovered"}
    core.events.publish("monitoring.incident.closed", "monitoring", closed)
    core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2))
    assert sorted(inbox.entities) == sorted([concierge.id, watcher.id])


def test_nobody_is_woken_for_a_case_that_its_own_work_cleared(core: Core) -> None:
    person, concierge, _ = _setup(core)
    watcher = _watcher(core, person, watch=True)
    opened = {"check": "c1", "incident": 1, "severity": "high", "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", opened)
    core.wakes.deliver_due(Inbox(), now=T0)
    inbox = Inbox()
    by = f"role:concierge via agent:{concierge.name}"
    closed = {"check": "c1", "incident": 1, "how": "manual"}
    core.events.publish("monitoring.incident.closed", by, closed)
    core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2))
    assert inbox.entities == [watcher.id]


def test_who_only_ran_the_checks_still_hears_that_it_recovered(core: Core) -> None:
    _, concierge, _ = _setup(core)
    opened = {"check": "c1", "incident": 1, "severity": "high", "status": "down", "system": "s"}
    core.events.publish("monitoring.incident.opened", "monitoring", opened)
    core.wakes.deliver_due(Inbox(), now=T0)
    inbox = Inbox()
    closed = {"check": "c1", "incident": 1, "how": "recovered"}
    core.events.publish("monitoring.incident.closed", f"agent:{concierge.name}", closed)
    core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2))
    assert inbox.entities == [concierge.id]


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
