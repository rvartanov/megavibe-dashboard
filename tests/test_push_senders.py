"""Who gets a push for what (ADR 0014 build steps 3 and 4): mentions, private messages and
tasks in Conversations, a case, a monitoring problem. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_push import Browser, _device
from test_settings_part2 import confirm, mail_env, maintainer

from mvd import monitoring
from mvd.app import DOMAINS, build_core, create_app
from mvd.communication import Service
from mvd.communication.conversations import CREATE, MANAGE, READ, TASK_ASSIGN, WRITE
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.monitoring import notify

SECRET = "the secret words of this message"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def queued(core: Core, who: Principal) -> list[dict[str, Any]]:
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT title, body, link, urgent, way, bundle FROM push_message WHERE principal = ?"
            " ORDER BY created_at, id",
            (who.id,),
        ).fetchall()
    return [
        dict(zip(("title", "body", "link", "urgent", "way"), r[:5], strict=True))
        | {"counts": json.loads(r[5])["counts"]}
        for r in rows
    ]


# -- conversations ----------------------------------------------------------------------


class Talk:
    def __init__(self, core: Core) -> None:
        self.person = core.identities.add("person-a", Kind.PERSON)
        self.other = core.identities.add("person-b", Kind.PERSON)
        self.agent = core.identities.add("scout", Kind.AGENT)
        for who in (self.person, self.other, self.agent):
            for action in (READ, CREATE, WRITE, MANAGE, TASK_ASSIGN):
                core.permissions.grant(who, by=self.person, bootstrap=True, pattern=action)
        self.service = Service(core, core.perform)
        self.group = self.service.start(self.agent, "Plan", members=["person-a", "person-b"])
        self.link = f"#/conversations?c={self.group.id}"


def test_a_mention_pushes_the_person_named_without_the_text(core: Core) -> None:
    talk = Talk(core)
    talk.service.post(talk.agent, talk.group.id, f"@person-a {SECRET}")
    assert queued(core, talk.other) == []
    assert queued(core, talk.person) == [
        {
            "title": "Je bent genoemd / You were mentioned",
            "body": "scout",
            "link": talk.link,
            "urgent": 0,
            "way": "mail",  # no device yet
            "counts": {"mention": 1},
        }
    ]
    with core.store.reading() as conn:
        assert SECRET not in str(conn.execute("SELECT * FROM push_message").fetchall())


def test_a_plain_message_or_one_s_own_pushes_nobody(core: Core) -> None:
    talk = Talk(core)
    talk.service.post(talk.agent, talk.group.id, "all quiet")
    talk.service.post(talk.person, talk.group.id, "@person-a note to self, @scout look")
    assert queued(core, talk.person) == []
    assert queued(core, talk.other) == []


def test_a_task_that_also_names_the_person_pushes_once(core: Core) -> None:
    talk = Talk(core)
    talk.service.post(
        talk.agent, talk.group.id, "@person-a please look", kind="task", assignee="person-a"
    )
    (found,) = queued(core, talk.person)
    assert found["title"] == "Een taak voor jou / A task for you"
    assert found["counts"] == {"task": 1}


def test_a_private_message_pushes_the_other_member(core: Core) -> None:
    talk = Talk(core)
    private = talk.service.start(talk.agent, "Us", members=["person-a"], private=True)
    talk.service.post(talk.agent, private.id, SECRET)
    (found,) = queued(core, talk.person)
    assert found["title"] == "Een privébericht voor jou / A private message for you"
    assert found["counts"] == {"mention": 1}


def test_a_failing_push_never_holds_the_message_back(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    talk = Talk(core)

    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("push is broken")

    monkeypatch.setattr(core.push, "event", broken)
    talk.service.post(talk.agent, talk.group.id, "@person-a hello")
    assert len(talk.service.read(talk.person, talk.group.id)["messages"]) == 1


# -- cases ------------------------------------------------------------------------------


def _silent(core: Core, machine: str = "server-a", seen: str = "yesterday") -> None:
    core.events.publish(
        "system.machine.silent", "operator:cli", {"machine": machine, "last_seen": seen}
    )


def test_a_new_case_pushes_the_maintainer_when_no_person_watches(core: Core) -> None:
    boss = maintainer(core)
    _silent(core)
    _silent(core, seen="today")  # news on the same case is no new push
    (found,) = queued(core, boss)
    assert found["title"] == "Vraagt aandacht / Needs attention"
    assert found["body"] == "Machine stil / Machine silent: server-a"
    assert (found["link"], found["counts"]) == ("#/concierge", {"case": 1})


def test_a_case_goes_to_the_people_in_a_watching_role(core: Core) -> None:
    boss = maintainer(core)
    for action in ("core.role.manage", "core.grant.manage", "concierge.case.watch"):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=action)
    role = core.roles.create_role("night-watch", by=boss)
    core.permissions.grant_holder(role.holder, by=boss, pattern="concierge.case.watch")
    guard = core.identities.add("person-g", Kind.PERSON)
    core.roles.assign(role.id, by=boss, principal=guard)
    _silent(core)
    (found,) = queued(core, guard)
    assert found["body"] == "Machine stil / Machine silent"  # may not read cases: no name
    assert queued(core, boss) == []


def test_a_watcher_who_left_does_not_hide_a_case(core: Core) -> None:
    boss = maintainer(core)
    for action in ("core.role.manage", "core.grant.manage", "concierge.case.watch"):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=action)
    role = core.roles.create_role("night-watch", by=boss)
    core.permissions.grant_holder(role.holder, by=boss, pattern="concierge.case.watch")
    guard = core.identities.add("person-g", Kind.PERSON)
    core.roles.assign(role.id, by=boss, principal=guard)
    core.identities.set_active(guard.id, False)
    _silent(core)
    assert len(queued(core, boss)) == 1


def test_a_monitoring_incident_is_no_second_push_through_its_case(core: Core) -> None:
    boss = maintainer(core)
    core.events.publish("monitoring.incident.opened", "operator:cli", {"check": "web-a"})
    assert queued(core, boss) == []


# -- monitoring -------------------------------------------------------------------------


class Watch:
    """A monitoring domain with one http check, and the mails it sent."""

    def __init__(self, tmp_path: Path, *, severity: int = 2, mail: bool = True) -> None:
        tmp_path.mkdir(exist_ok=True)
        from test_monitoring_api import REGISTRY, World
        from test_monitoring_api import person as monitoring_person

        from mvd.monitoring.monitors import PullType

        self.world = World(tmp_path)
        self.mails: list[str] = []
        self.refuse = False
        registry = tmp_path / "monitoring.toml"
        registry.write_text(REGISTRY.replace("severity = 1", f"severity = {severity}"))
        settings = monitoring.Settings(
            registry=registry,
            pull={"http": PullType(self.world.measure, lambda check: None)},
            clock=lambda: self.world.now,
            environ={},
            send=self._send,
        )
        domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS]
        self.core = build_core(
            tmp_path / "data", domains=domains, environ=mail_env(tmp_path) if mail else {}
        )
        self.client = TestClient(create_app(self.core))
        self.boss = maintainer(self.core)
        confirm(self.core, self.boss, "boss@example.test")
        self.operator = monitoring_person(self.core, "operator", {"role": "monitoring-operator"})

    def _send(self, notice: notify.Mail, config: notify.MailConfig) -> None:
        if self.refuse:
            raise notify.NotifyError("sending failed: OSError")
        self.mails.append(config.recipient)

    def go(self, status: str, rounds: int = 2) -> str:
        from mvd.monitoring.model import Status

        self.world.http = Status(status)
        last = ""
        for _ in range(rounds):
            self.world.now += timedelta(seconds=60)
            answer = self.client.post("/api/monitoring/checks/run", headers=self.operator)
            last = answer.json()["mail"]
        return last


def test_a_problem_and_its_recovery_push_and_mail_by_default(tmp_path: Path) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    assert watch.go("failed") == "sent"
    (found,) = queued(watch.core, watch.boss)
    assert found["title"] == "Storing / Problem"
    # On the problem itself: there it can be looked at and given to someone.
    assert (found["link"], found["way"]) == ("#/monitoring/problem/1", "push_only")
    assert watch.mails == ["boss@example.test"]
    watch.go("healthy", 3)
    assert queued(watch.core, watch.boss)[0]["counts"] == {"monitoring": 2}
    assert len(watch.mails) == 2


def test_push_only_means_no_mail_and_the_notice_is_done(tmp_path: Path) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    watch.core.push.set_choice(watch.boss, "monitoring", "push")
    assert watch.go("failed", 4) == "none"
    assert watch.mails == []
    assert [m["counts"] for m in queued(watch.core, watch.boss)] == [{"monitoring": 1}]
    service = monitoring.Service(watch.core)
    assert service.ledger.pending_notices() == []


def test_nothing_means_nothing_but_severity_1_always_goes(tmp_path: Path) -> None:
    calm = Watch(tmp_path / "calm")
    calm.core.push.set_choice(calm.boss, "monitoring", "none")
    calm.go("failed", 3)
    assert (calm.mails, queued(calm.core, calm.boss)) == ([], [])
    (row,) = calm.client.get("/api/monitoring/incidents", headers=calm.operator).json()
    assert row["notified_at"] is None
    assert row["unwanted"] is True

    severe = Watch(tmp_path / "severe", severity=1)
    _device(severe.core, severe.boss, Browser())
    severe.core.push.set_choice(severe.boss, "monitoring", "none")
    severe.go("failed")
    assert severe.mails == ["boss@example.test"]
    (found,) = queued(severe.core, severe.boss)
    assert found["urgent"] == 1


def test_a_failing_mail_is_tried_again_without_a_second_push(tmp_path: Path) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    watch.refuse = True
    assert watch.go("failed", 3) == "failed"
    assert [m["counts"] for m in queued(watch.core, watch.boss)] == [{"monitoring": 1}]
    watch.refuse = False
    assert watch.go("failed", 1) == "sent"
    assert [m["counts"] for m in queued(watch.core, watch.boss)] == [{"monitoring": 1}]


def test_without_mail_set_up_a_person_with_a_device_is_still_told(tmp_path: Path) -> None:
    watch = Watch(tmp_path, mail=False)
    _device(watch.core, watch.boss, Browser())
    watch.go("failed")
    assert len(queued(watch.core, watch.boss)) == 1
    (row,) = watch.client.get("/api/monitoring/incidents", headers=watch.operator).json()
    assert row["notified_at"] is not None


def test_a_push_that_cannot_be_queued_becomes_a_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    watch.core.push.set_choice(watch.boss, "monitoring", "push")

    def locked(*args: object, **kwargs: object) -> str:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(watch.core.push, "event", locked)
    assert watch.go("failed") == "sent"
    assert watch.mails == ["boss@example.test"]


@pytest.mark.parametrize(("choice", "mails"), [("push", ["boss@example.test"]), ("none", [])])
def test_a_notice_of_a_check_that_was_removed_meanwhile_goes_by_mail(
    tmp_path: Path, choice: str, mails: list[str]
) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    watch.core.push.set_choice(watch.boss, "monitoring", choice)
    watch.world.now = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)  # quiet hours: it waits
    watch.go("failed")
    registry = tmp_path / "monitoring.toml"
    head, _, rest = registry.read_text().partition('id = "web-app.http"')
    registry.write_text(head + 'id = "web-app.other"' + rest)
    watch.world.now = datetime(2026, 12, 12, 7, 30, tzinfo=UTC)
    watch.go("healthy", 1)
    # No push can name its system any more; without the mail nobody would ever hear of it.
    # Who chose no notices still gets none.
    assert watch.mails == mails


def test_the_maintainer_who_stands_in_is_told_their_own_way(tmp_path: Path) -> None:
    watch = Watch(tmp_path)
    _device(watch.core, watch.boss, Browser())
    watch.core.push.set_choice(watch.boss, "monitoring", "push")
    other = watch.core.identities.add("person-r", Kind.PERSON)  # no device, no address
    watch.core.settings.save("monitoring.notices.recipients", [other.id], "nobody")
    watch.go("failed")
    assert watch.mails == []
    assert len(queued(watch.core, watch.boss)) == 1


def test_severity_1_is_mailed_also_to_who_chose_push(tmp_path: Path) -> None:
    watch = Watch(tmp_path, severity=1)
    _device(watch.core, watch.boss, Browser())
    watch.core.push.set_choice(watch.boss, "monitoring", "push")
    watch.go("failed")
    assert watch.mails == ["boss@example.test"]
    assert len(queued(watch.core, watch.boss)) == 1
