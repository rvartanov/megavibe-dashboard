"""Waking agents (ADR 0004 decision 7, ADR 0009 decision 5): wake options per agent entity, a
signed webhook that says only that something waits, one a minute at most, a reminder after an
hour when the agent did not call in, and growing pauses after failures."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.wake import WakeError, signature

MVD = "https://mvd.example.test"
HOOK = "https://agent.example.test/wake"
# A moment just past, so a call-in at the real current time comes after the wake.
T0 = (datetime.now(UTC) - timedelta(minutes=1)).replace(microsecond=0)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


class Inbox:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], bytes]] = []
        self.fail: str | None = None

    def __call__(self, url: str, headers: Mapping[str, str], body: bytes) -> None:
        self.calls.append((url, dict(headers), body))
        if self.fail:
            raise RuntimeError(self.fail)


def _person(core: Core) -> Principal:
    who = core.identities.add("maintainer", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.wake.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _verify(secret: str, headers: Mapping[str, str], body: bytes) -> bool:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
    expected = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, headers["webhook-signature"])


def test_a_wake_is_signed_and_says_only_that_something_waits(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    secret = core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0) == 0  # nothing waits
    core.wakes.wake([agent.id])
    core.wakes.wake([agent.id])  # one wake per change, however many changes
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    url, headers, body = inbox.calls[0]
    assert url == HOOK
    assert _verify(secret, headers, body)
    assert json.loads(body) == {
        "type": "mvd.wake",
        "entity": agent.id,
        "reminder": False,
        "time": T0.isoformat(timespec="seconds"),
    }
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=5)) == 0


def test_at_most_one_wake_a_minute(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    core.wakes.deliver_due(inbox, now=T0)
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=30)) == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=61)) == 1


def test_a_reminder_after_an_hour_unless_the_agent_called_in(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    other = core.identities.add("agent-b", Kind.AGENT)
    for who in (agent, other):
        core.wakes.set_webhook(who.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id, other.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 2
    core.wakes.seen(other.id)  # it called in
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=59)) == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=61)) == 1
    assert json.loads(inbox.calls[-1][2])["entity"] == agent.id
    assert json.loads(inbox.calls[-1][2])["reminder"] is True
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=3)) == 0  # once


def test_a_failure_is_recorded_and_tried_again_after_a_pause(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    inbox.fail = "connection refused"
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.failures == 1
    assert option.last_error == "connection refused"
    inbox.fail = None
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=90)) == 0  # pause 2 min
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=3)) == 1
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.failures == 0


def test_a_paused_agent_is_woken_once_when_it_is_on_again(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    core.identities.set_active(agent.id, False)
    core.wakes.wake([agent.id])  # what comes in meanwhile waits too
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    assert inbox.calls == []
    core.identities.set_active(agent.id, True)
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=5)) == 1
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=5, minutes=2)) == 0


def test_a_paused_agent_gets_no_retry_and_no_reminder(core: Core) -> None:
    person = _person(core)
    failed = core.identities.add("agent-a", Kind.AGENT)
    silent = core.identities.add("agent-b", Kind.AGENT)
    for who in (failed, silent):
        core.wakes.set_webhook(who.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([silent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    inbox.fail = "connection refused"
    core.wakes.wake([failed.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    inbox.fail = None
    for who in (failed, silent):
        core.identities.set_active(who.id, False)
    before = len(inbox.calls)
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=2)) == 0
    assert len(inbox.calls) == before
    for who in (failed, silent):
        core.identities.set_active(who.id, True)
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=3)) == 2
    told = {b["entity"]: b["reminder"] for b in (json.loads(c[2]) for c in inbox.calls[before:])}
    assert told == {failed.id: False, silent.id: True}


def test_what_is_over_when_the_agent_is_on_again_wakes_nobody(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    waits = [True]
    core.wakes.check("case", lambda *_: waits[0])
    inbox = Inbox()
    core.identities.set_active(agent.id, False)
    core.wakes.wake([agent.id], "case", "1")
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    waits[0] = False
    core.identities.set_active(agent.id, True)
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=1)) == 0
    assert inbox.calls == []


def test_a_schedule_sends_nothing(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_schedule(agent.id, 30, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    assert inbox.calls == []


def test_wake_options_are_checked(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    for url in (
        "http://agent.example.test/wake",
        "https://user:pw@agent.example.test/",
        "https:///nohost",
        "https://agent.example.test/a b",
        "https://agent.example.test/#x",
        "https://" + "a" * 500,
        "https://[",
        "https://agent.example.test:abc/wake",
        "https://agent.example.test:99999/wake",
        "https://agent.example.test/\x7fwake",
        "https://[agent.example.test]/wake",
    ):
        with pytest.raises(WakeError):
            core.wakes.set_webhook(agent.id, url, person)
    for minutes in (0, 4, 1441, True, "30"):
        with pytest.raises(WakeError):
            core.wakes.set_schedule(agent.id, minutes, person)
    with pytest.raises(WakeError):  # people are not woken by webhook
        core.wakes.set_webhook(person.id, HOOK, person)


def test_setting_again_gives_a_new_secret(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    first = core.wakes.set_webhook(agent.id, HOOK, person)
    second = core.wakes.set_webhook(agent.id, HOOK, person)
    assert first != second
    with core.store.reading() as conn:
        stored = " ".join(str(v) for v in conn.execute("SELECT * FROM wake_option").fetchone() if v)
    assert second.removeprefix("whsec_") not in stored  # never stored


def test_wake_role_wakes_who_fills_it(core: Core) -> None:
    person = _person(core)
    role = core.roles.create_role("concierge", by=person)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    idle = core.identities.add("agent-b", Kind.AGENT)
    core.roles.assign(role.id, by=person, principal=agent)
    for who in (agent, idle):
        core.wakes.set_webhook(who.id, HOOK, person)
    core.wakes.wake_role("concierge")
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    assert json.loads(inbox.calls[0][2])["entity"] == agent.id


def test_the_api_sets_a_wake_option_once_with_its_secret(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    auth = strong_headers(core, core.identities.issue_token(person.id, "t")[1])
    with TestClient(create_app(core), base_url=MVD) as client:
        made = client.put(
            f"/api/core/wake/{agent.id}", json={"kind": "webhook", "url": HOOK}, headers=auth
        )
        assert made.status_code == 200, made.text
        assert made.json()["secret"].startswith("whsec_")
        listed = client.get("/api/core/wake", headers=auth).json()["options"]
        assert [o["url"] for o in listed] == [HOOK]
        assert "secret" not in json.dumps(listed)
        bad = client.put(
            f"/api/core/wake/{agent.id}",
            json={"kind": "schedule", "every_minutes": 1},
            headers=auth,
        )
        assert bad.status_code == 400
        broken = client.put(
            f"/api/core/wake/{agent.id}", json={"kind": "webhook", "url": "https://["}, headers=auth
        )
        assert broken.status_code == 400
        assert client.delete(f"/api/core/wake/{agent.id}", headers=auth).json() == {"cleared": True}
        # An agent cannot set its own wake option.
        own = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
        refused = client.put(
            f"/api/core/wake/{agent.id}", json={"kind": "webhook", "url": HOOK}, headers=own
        )
        assert refused.status_code == 403


def test_the_signature_matches_the_standard_webhooks_scheme() -> None:
    secret = b"k" * 32
    body = b'{"a":1}'
    expected = base64.b64encode(
        hmac.new(secret, b"msg_1.1700000000." + body, hashlib.sha256).digest()
    ).decode()
    assert signature(secret, "msg_1", 1700000000, body) == "v1," + expected


def test_a_filed_proposal_wakes_the_concierge(core: Core) -> None:
    from collections.abc import Mapping as M

    from mvd.core.mcp import run_tool
    from mvd.core.tools import Tool

    person = _person(core)
    role = core.roles.create_role("concierge", by=person)
    concierge = core.identities.add("concierge-ai", Kind.AGENT)
    core.roles.assign(role.id, by=person, principal=concierge)
    core.wakes.set_webhook(concierge.id, HOOK, person)
    agent = core.identities.add("agent-a", Kind.AGENT)

    def make(who: Principal, args: M[str, Any]) -> None:
        core.perform(who, "core.principal.manage", lambda: None)

    tool = Tool("make", "test", make, action="core.principal.manage", read_only=False)
    filed = run_tool(core, agent, tool, {"mvd_propose": True})
    assert filed.structured_content["status"] == "proposal_filed"
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    assert json.loads(inbox.calls[0][2])["entity"] == concierge.id


def test_a_delivery_claimed_by_a_stopped_process_is_sent_after_the_lease(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    core.wakes.wake([agent.id])
    assert core.wakes._claim(T0) is not None  # claimed, then the process stops
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=1)) == 0  # still leased
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=3)) == 1
    assert json.loads(inbox.calls[0][2])["reminder"] is False


def test_a_failed_reminder_is_tried_again_as_a_reminder(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    inbox.fail = "timeout"
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=61)) == 0
    inbox.fail = None
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=64)) == 1
    assert json.loads(inbox.calls[-1][2])["reminder"] is True
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.failures == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=4)) == 0  # one reminder


def test_wake_role_wakes_group_and_umbrella_members(core: Core) -> None:
    person = _person(core)
    role = core.roles.create_role("concierge", by=person)
    direct = core.roles.create_group("keepers", by=person)
    inner = core.roles.create_group("night-shift", by=person)
    umbrella = core.roles.create_group("all-keepers", by=person, umbrella=True)
    in_group = core.identities.add("agent-a", Kind.AGENT)
    in_umbrella = core.identities.add("agent-b", Kind.AGENT)
    outside = core.identities.add("agent-c", Kind.AGENT)
    core.roles.add_member(direct.id, in_group, by=person)
    core.roles.add_member(inner.id, in_umbrella, by=person)
    core.roles.add_to_umbrella(umbrella.id, inner.id, by=person)
    core.roles.assign(role.id, by=person, group_id=direct.id)
    core.roles.assign(role.id, by=person, group_id=umbrella.id)
    for who in (in_group, in_umbrella, outside):
        core.wakes.set_webhook(who.id, HOOK, person)
    core.wakes.wake_role("concierge")
    inbox = Inbox()
    assert core.wakes.deliver_due(inbox, now=T0) == 2
    assert {json.loads(c[2])["entity"] for c in inbox.calls} == {in_group.id, in_umbrella.id}


def test_a_wake_that_comes_in_while_sending_is_not_lost(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    calls: list[bytes] = []

    def send(url: str, headers: Mapping[str, str], body: bytes) -> None:
        if not calls:
            core.wakes.wake([agent.id])  # a new change while the first wake is sent
        calls.append(body)

    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(send, now=T0) == 1
    assert core.wakes.deliver_due(send, now=T0 + timedelta(seconds=30)) == 0  # spacing
    assert core.wakes.deliver_due(send, now=T0 + timedelta(minutes=1)) == 1
    assert core.wakes.deliver_due(send, now=T0 + timedelta(minutes=3)) == 0


def test_each_delivery_is_claimed_right_before_it_is_sent(core: Core) -> None:
    person = _person(core)
    agents = [core.identities.add(f"agent-{n}", Kind.AGENT) for n in "abc"]
    for who in agents:
        core.wakes.set_webhook(who.id, HOOK, person)
    claimed: list[int] = []

    def send(url: str, headers: Mapping[str, str], body: bytes) -> None:
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT count(*) FROM wake_option WHERE claimed_at IS NOT NULL"
            ).fetchone()
        claimed.append(int(row[0]))

    core.wakes.wake(a.id for a in agents)
    assert core.wakes.deliver_due(send, now=T0) == 3
    assert claimed == [1, 1, 1]


def test_a_call_in_while_the_wake_is_sent_counts(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    calls: list[bytes] = []

    def send(url: str, headers: Mapping[str, str], body: bytes) -> None:
        core.wakes.seen(agent.id)  # the receiver calls MVD before it answers
        calls.append(body)

    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(send, now=T0) == 1
    assert core.wakes.deliver_due(send, now=T0 + timedelta(hours=2)) == 0  # no reminder


def test_a_call_in_during_a_reminder_pause_cancels_the_reminder(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    early = T0 - timedelta(hours=2)
    assert core.wakes.deliver_due(inbox, now=early) == 1
    inbox.fail = "timeout"
    assert core.wakes.deliver_due(inbox, now=early + timedelta(minutes=61)) == 0
    core.wakes.seen(agent.id)  # now, after the failed reminder
    inbox.fail = None
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=5)) == 0
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.failures == 0
    assert len(inbox.calls) == 2  # the wake and the one failed reminder


@pytest.mark.parametrize("old_fails", [True, False])
def test_replacing_a_webhook_during_a_send_drops_the_old_delivery(
    core: Core, old_fails: bool
) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    new_hook = "https://agent.example.test/new"
    urls: list[str] = []

    def send(url: str, headers: Mapping[str, str], body: bytes) -> None:
        urls.append(url)
        if url == HOOK:
            core.wakes.set_webhook(agent.id, new_hook, person)
            if old_fails:
                raise RuntimeError("old endpoint gone")

    core.wakes.wake([agent.id])
    core.wakes.deliver_due(send, now=T0)
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.failures == 0
    assert option.last_error is None
    assert core.wakes.deliver_due(send, now=T0 + timedelta(seconds=10)) == 1
    assert urls == [HOOK, new_hook]


def test_a_schedule_in_between_leaves_no_old_reminder(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 1  # not answered
    core.wakes.set_schedule(agent.id, 30, person)
    core.wakes.set_webhook(agent.id, HOOK, person)
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(hours=2)) == 0


def test_a_try_is_signed_marked_and_changes_nothing_that_waits(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mvd.core.wake.TEST_SPACING", 0.0)
    person = _person(core)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    secret = core.wakes.set_webhook(agent.id, HOOK, person)
    core.wakes.wake([agent.id])
    before = core.wakes.get(agent.id)
    inbox = Inbox()
    assert core.wakes.attempt(core.wakes.hook(agent.id), inbox) is None
    url, headers, body = inbox.calls[0]
    assert url == HOOK
    assert _verify(secret, headers, body)
    told = json.loads(body)
    assert (told["type"], told["test"], told["reminder"]) == ("mvd.wake", True, False)
    inbox.fail = "HTTP 500"
    assert core.wakes.attempt(core.wakes.hook(agent.id), inbox) == "HTTP 500"
    assert core.wakes.get(agent.id) == before
    # What waited still goes out by itself, and is no try.
    inbox.fail = None
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    assert "test" not in json.loads(inbox.calls[-1][2])


def test_only_a_webhook_can_be_tried(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("round-ai", Kind.AGENT)
    with pytest.raises(WakeError, match="no webhook"):
        core.wakes.hook(agent.id)
    core.wakes.set_schedule(agent.id, 30, person)
    with pytest.raises(WakeError, match="no webhook"):
        core.wakes.hook(agent.id)


def test_the_api_tries_a_webhook_for_who_may_set_it(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(core)
    other = core.identities.add("reader", Kind.PERSON)
    core.permissions.grant(other, by=person, bootstrap=True, pattern="core.wake.read")
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    core.wakes.set_webhook(agent.id, HOOK, person)
    inbox = Inbox()
    monkeypatch.setattr("mvd.core.wake.http_send", inbox)
    client = TestClient(create_app(core), base_url=MVD)

    def post(who: Principal) -> Any:
        token = core.identities.issue_token(who.id, "t")[1]
        return client.post(
            f"/api/core/wake/{agent.id}/test", headers={"Authorization": f"Bearer {token}"}
        )

    assert post(other).status_code == 403
    assert inbox.calls == []
    assert post(person).json() == {"sent": True, "error": None}
    assert post(person).status_code == 429  # not a way to flood somebody
    assert len(inbox.calls) == 1
    asked = [e for e in core.audit.entries() if e.target.endswith("test") and e.outcome == "ok"]
    assert len(asked) == 1  # what was not sent is not told as done
    said = [e for e in core.audit.entries() if e.action == "core.wake.manage"][-1]
    assert said.target.endswith("test")
    core.wakes.clear(agent.id)
    assert post(person).status_code == 400
