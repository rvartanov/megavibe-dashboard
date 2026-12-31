"""Approvals reach the people who decide (plan step 0a): a mail once per request to every
person who may decide, withdrawing an own request, waking the requester. Synthetic data."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core import web as core_web
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.notices import NOTICE_LEASE
from mvd.core.permissions import Mode

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
SESSION = "/api/core/session"
BODY = {"name": "agent-x", "kind": "agent"}


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, recipient: str, subject: str, text: str) -> None:
        self.sent.append((recipient, subject, text))


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture
def core(tmp_path: Path, outbox: Outbox) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], mail_sender=outbox)
    yield built
    built.store.close()


def _person(core: Core, name: str, address: str | None) -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.principal.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    if address is not None:
        _, code = core.credentials.email_begin(who, address)
        core.credentials.email_confirm(who, code)
    return who, core.identities.issue_token(who.id, "test")[1]


def _agent(core: Core, admin: Principal) -> tuple[Principal, str]:
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    return agent, core.identities.issue_token(agent.id, "t")[1]


def _ask(client: TestClient, token: str) -> str:
    asked = client.post(
        "/api/core/principals", json=BODY, headers={"Authorization": f"Bearer {token}"}
    )
    assert asked.status_code == 202, asked.text
    return str(asked.json()["detail"]["approval"])


def test_a_new_request_is_mailed_once_to_each_person_who_may_decide(
    core: Core, outbox: Outbox
) -> None:
    admin, _ = _person(core, "person-a", "person-a@example.test")
    _person(core, "person-b", None)  # may decide, but has no confirmed address
    viewer = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(viewer, by=viewer, bootstrap=True, role="viewer")
    _, code = core.credentials.email_begin(viewer, "person-c@example.test")
    core.credentials.email_confirm(viewer, code)
    _, token = _agent(core, admin)
    outbox.sent.clear()  # the address codes
    approval = _ask(TestClient(create_app(core), base_url=MVD), token)

    assert core_web.notify_approvals(core) == 1
    assert [m[0] for m in outbox.sent] == ["person-a@example.test"]
    text = outbox.sent[0][2]
    assert f"{MVD}/#/approvals?id={approval}" in text
    assert "agent-a" in text
    # Told once: the next round sends nothing.
    assert core_web.notify_approvals(core) == 0
    assert len(outbox.sent) == 1


def test_without_a_mail_server_nothing_is_marked_as_told(tmp_path: Path) -> None:
    built = build_core(tmp_path / "quiet", origins=[MVD], mail_sender=None)
    try:
        admin, _ = _person(built, "person-a", None)
        _, token = _agent(built, admin)
        _ask(TestClient(create_app(built), base_url=MVD), token)
        assert core_web.notify_approvals(built) == 0
        assert len(built.approvals.to_notify()) == 1
    finally:
        built.store.close()


def test_the_requester_withdraws_its_own_request_and_nobody_else_can(core: Core) -> None:
    admin, admin_token = _person(core, "person-a", None)
    agent, token = _agent(core, admin)
    client = TestClient(create_app(core), base_url=MVD)
    approval = _ask(client, token)
    other = core.identities.add("agent-b", Kind.AGENT)
    other_token = core.identities.issue_token(other.id, "t")[1]

    refused = client.post(
        f"/api/core/approvals/{approval}/withdraw",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert refused.status_code == 404
    taken = client.post(
        f"/api/core/approvals/{approval}/withdraw", headers={"Authorization": f"Bearer {token}"}
    )
    assert taken.status_code == 200, taken.text
    assert taken.json()["status"] == "rejected"
    assert taken.json()["reason"] == "withdrawn"
    # Gone from the person's list, and it cannot be used or withdrawn again.
    browser = TestClient(create_app(core), base_url=MVD)
    assert browser.post(SESSION, json={"token": admin_token}, headers=ORIGIN).status_code == 200
    assert browser.get("/api/core/approvals").json()["to_decide"] == []
    again = client.post(
        f"/api/core/approvals/{approval}/withdraw", headers={"Authorization": f"Bearer {token}"}
    )
    assert again.status_code == 404
    used = client.post(
        "/api/core/principals",
        json=BODY,
        headers={"Authorization": f"Bearer {token}", "MVD-Approval": approval},
    )
    assert used.status_code == 403
    assert core.identities.by_name("agent-x") is None
    assert any(
        e.action == "core.approval.withdraw" and e.actor == agent.actor
        for e in core.audit.entries()
    )


def test_a_decision_wakes_the_requester(core: Core) -> None:
    admin, admin_token = _person(core, "person-a", None)
    agent, token = _agent(core, admin)
    core.wakes.set_webhook(agent.id, "https://hook.example.test/wake", admin)
    client = TestClient(create_app(core), base_url=MVD)
    approval = _ask(client, token)
    browser = TestClient(create_app(core), base_url=MVD)
    assert browser.post(SESSION, json={"token": admin_token}, headers=ORIGIN).status_code == 200
    make_strong(core, browser)
    decided = browser.post(
        f"/api/core/approvals/{approval}/decision", json={"approve": True}, headers=ORIGIN
    )
    assert decided.status_code == 200, decided.text
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.pending_since is not None


def test_a_failed_mail_is_tried_again_without_mailing_the_others_twice(
    core: Core, outbox: Outbox
) -> None:
    admin, _ = _person(core, "person-a", "person-a@example.test")
    _person(core, "person-b", "person-b@example.test")
    _, token = _agent(core, admin)
    outbox.sent.clear()
    approval = _ask(TestClient(create_app(core), base_url=MVD), token)
    failing = {"person-b@example.test"}

    def flaky(recipient: str, subject: str, text: str) -> None:
        if recipient in failing:
            raise OSError("mail server away")
        outbox(recipient, subject, text)

    core.credentials.sender = flaky
    assert core_web.notify_approvals(core) == 1
    # Held by that round for a while, then taken over.
    assert core_web.notify_approvals(core) == 0
    later = datetime.now(UTC) + NOTICE_LEASE + timedelta(seconds=1)
    assert [a.id for a in core.approvals.to_notify(later)] == [approval]
    failing.clear()
    with core.store.transaction() as conn:
        conn.execute("UPDATE approval SET notice_claimed_at = NULL WHERE id = ?", (approval,))
    assert core_web.notify_approvals(core) == 1
    assert sorted(m[0] for m in outbox.sent) == ["person-a@example.test", "person-b@example.test"]
    assert core.approvals.to_notify(later) == []


def _phone(core: Core, who: Principal) -> None:
    """A device for ``who``, without quiet hours so the test does not depend on the clock."""
    from cryptography.hazmat.primitives.asymmetric import ec

    from mvd.core.webpush import b64url, public_bytes

    key = ec.generate_private_key(ec.SECP256R1())
    core.push.add_device(
        who,
        f"https://web.push.apple.com/device-{who.name}",
        b64url(public_bytes(key.public_key())),
        b64url(b"0123456789abcdef"),
        "phone",
    )
    core.push.set_quiet(who, None, None, "UTC")


def test_a_decider_with_a_device_also_gets_one_push(core: Core, outbox: Outbox) -> None:
    admin, _ = _person(core, "person-a", "person-a@example.test")
    nomail, _ = _person(core, "person-b", None)
    _phone(core, admin)
    _phone(core, nomail)
    _, token = _agent(core, admin)
    approval = _ask(TestClient(create_app(core), base_url=MVD), token)
    assert core_web.notify_approvals(core) == 1
    assert core_web.notify_approvals(core) == 0  # once
    core.push.poster = lambda url, headers, body: 201
    later = datetime.now(UTC) + timedelta(minutes=1)
    assert core.push.deliver_due(now=later) == 2  # one per person, also without a mail address
    with core.store.reading() as conn:
        links = {r[0] for r in conn.execute("SELECT link FROM push_message")}
    assert links == {f"#/approvals?id={approval}"}


def _pushes(core: Core) -> int:
    with core.store.reading() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM push_message").fetchone()[0])


@pytest.mark.parametrize(
    ("way", "pushed", "mailed"), [("push", 1, 0), ("mail", 0, 1), ("both", 1, 1), ("none", 0, 0)]
)
def test_a_decider_chooses_push_mail_both_or_nothing(
    core: Core, outbox: Outbox, way: str, pushed: int, mailed: int
) -> None:
    admin, _ = _person(core, "person-a", "person-a@example.test")
    _phone(core, admin)
    core.push.set_choice(admin, "approval", way)
    _, token = _agent(core, admin)
    outbox.sent.clear()
    _ask(TestClient(create_app(core), base_url=MVD), token)
    assert core_web.notify_approvals(core) == mailed
    assert (_pushes(core), len(outbox.sent)) == (pushed, mailed)
    assert core.approvals.to_notify() == []


def test_many_approvals_in_an_hour_are_all_told(core: Core) -> None:
    admin, _ = _person(core, "person-a", None)
    _phone(core, admin)
    core.push.set_choice(admin, "approval", "push")
    request: Any = SimpleNamespace(actor="agent-a", action="core.principal.manage")
    for number in range(13):
        request.id = f"ap_{number}"
        core_web.push_approval(core, admin, request)
    with core.store.reading() as conn:
        found = conn.execute("SELECT bundle FROM push_message").fetchall()
    assert sum(json.loads(r[0])["counts"]["approval"] for r in found) == 13


def test_the_push_does_not_wait_for_a_failing_mail(core: Core) -> None:
    admin, _ = _person(core, "person-a", "person-a@example.test")
    _phone(core, admin)
    _, token = _agent(core, admin)
    approval = _ask(TestClient(create_app(core), base_url=MVD), token)

    def down(recipient: str, subject: str, text: str) -> None:
        raise OSError("mail server away")

    core.credentials.sender = down
    assert core_web.notify_approvals(core) == 0
    assert _pushes(core) == 1
    with core.store.transaction() as conn:
        conn.execute("UPDATE approval SET notice_claimed_at = NULL WHERE id = ?", (approval,))
    assert core_web.notify_approvals(core) == 0  # the mail is tried again, the push is not
    assert _pushes(core) == 1


def test_without_mail_set_up_a_decider_with_a_device_still_gets_a_push(core: Core) -> None:
    admin, _ = _person(core, "person-a", None)
    _phone(core, admin)
    _, token = _agent(core, admin)
    _ask(TestClient(create_app(core), base_url=MVD), token)
    core.credentials.sender = None
    assert core_web.notify_approvals(core) == 0
    assert _pushes(core) == 1
