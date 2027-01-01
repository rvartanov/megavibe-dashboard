"""Conversations of a group (ADR 0028 decision 14): in it through a right on the space, as long as
that right lasts. Synthetic principals and texts only."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong
from test_communication import (  # noqa: F401 (fixtures)
    API,
    MVD,
    _auth,
    _post,
    _someone,
    _start,
    admin,
    client,
    core,
)

from mvd.communication.conversations import CREATE, GROUP, OVERSEE, READ, WRITE
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Grant, Mode

OPS = "conversation:ops"
ORIGIN = {"Origin": MVD}


def _takes_part(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    who: Principal,
    scope: str = OPS,
    mode: Mode = Mode.FREE,
) -> Grant:
    return core.permissions.grant(
        who, by=admin, bootstrap=True, pattern=GROUP, scope=scope, mode=mode
    )


def _read(client: TestClient, token: str, cid: str) -> Any:  # noqa: F811
    return client.get(f"{API}/conversations/{cid}", headers=_auth(token))


def _browser(core: Core, client: TestClient, who: Principal) -> None:  # noqa: F811
    token = core.identities.issue_token(who.id, "browser", 1)[1]
    done = client.post("/api/core/session", json={"token": token}, headers=ORIGIN)
    assert done.status_code == 200
    make_strong(core, client)


def test_who_takes_part_reads_and_writes_as_long_as_the_right_lasts(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "person-b", (), kind=Kind.PERSON)
    c, c_token = _someone(core, admin, "agent-c", ())
    _takes_part(core, admin, a)
    right = _takes_part(core, admin, b)
    talk = _start(client, a_token, space="ops", group=True)
    assert talk["group"]
    _post(client, a_token, talk["id"], "hello @person-b")
    seen = _read(client, b_token, talk["id"]).json()
    assert [m["text"] for m in seen["messages"]] == ["hello @person-b"]
    assert {m["name"]: m.get("by_group") for m in seen["conversation"]["members"]} == {
        "agent-a": True,
        "person-b": True,
    }
    _post(client, b_token, talk["id"], "hi")
    assert _read(client, c_token, talk["id"]).status_code == 404
    # Who comes later reads everything, and is in the log.
    _takes_part(core, admin, c)
    assert len(_read(client, c_token, talk["id"]).json()["messages"]) == 2
    joined = [e for e in core.audit.entries() if e.action == GROUP and e.outcome == "ok"]
    assert [e.actor for e in joined] == [c.actor]
    # Nobody invites or leaves: that is what the right is for.
    members = f"{API}/conversations/{talk['id']}/members"
    invited = client.post(members, json={"member": "admin"}, headers=_auth(b_token))
    assert invited.status_code == 400
    assert client.delete(f"{members}/me", headers=_auth(b_token)).status_code == 400
    core.permissions.revoke(right.id, by=admin)
    assert _read(client, b_token, talk["id"]).status_code == 404
    listed = client.get(f"{API}/conversations", headers=_auth(b_token)).json()
    assert listed["conversations"] == []


def test_through_a_role(core: Core, admin: Principal, client: TestClient) -> None:  # noqa: F811
    a, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, a)
    role = core.roles.create_role("in-ops", by=admin)
    # Who gives it holds it, and so is in it as well.
    _takes_part(core, admin, admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=GROUP, scope=OPS)
    given = core.roles.assign(role.id, by=admin, principal=b)
    talk = _start(client, a_token, space="ops", group=True)
    assert {m["name"] for m in talk["members"]} == {"admin", "agent-a", "agent-b"}
    assert _read(client, b_token, talk["id"]).status_code == 200
    core.roles.end_assignment(given.id, by=admin)
    assert _read(client, b_token, talk["id"]).status_code == 404


@pytest.mark.parametrize(
    "asked",
    [
        {"space": "ops", "group": True, "members": ["agent-b"]},
        {"space": "ops", "group": True, "private": True, "members": ["agent-b"]},
        {"space": "other", "group": True},
        {"group": True},
    ],
)
def test_what_is_no_conversation_of_a_group(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
    asked: dict[str, Any],
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, a)
    body = {"title": "x", **asked}
    made = client.post(f"{API}/conversations", json=body, headers=_auth(a_token))
    assert made.status_code == 400
    assert client.get(f"{API}/groups", headers=_auth(a_token)).json() == {"groups": ["ops"]}


def test_a_space_is_no_group_by_itself(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    """What exists stays by invitation, also in a space where somebody has the right."""
    _, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, b)
    talk = _start(client, a_token, space="ops")
    assert not talk["group"]
    assert _read(client, b_token, talk["id"]).status_code == 404


def test_a_right_that_asks_first_or_of_a_machine_does_not_count(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    _takes_part(core, admin, a)
    b, b_token = _someone(core, admin, "agent-b", ())
    core.permissions.grant(b, by=admin, bootstrap=True, pattern=GROUP, scope=OPS, mode=Mode.APPROVE)
    machine, _ = _someone(core, admin, "machine.server-a", ())
    _takes_part(core, admin, machine)
    talk = _start(client, a_token, space="ops", group=True)
    assert [m["name"] for m in talk["members"]] == ["agent-a"]
    assert _read(client, b_token, talk["id"]).status_code == 404


def test_the_right_only_comes_by_name(core: Core, admin: Principal) -> None:  # noqa: F811
    all_, _ = _someone(core, admin, "agent-a", ("communication.*",))
    core.permissions.grant(all_, by=admin, role="admin")
    assert not core.permissions.allowed(all_, GROUP, OPS)
    assert not core.permissions.allowed(admin, GROUP, OPS)


def test_the_maintainer_marks_one_after_seeing_who_reads_it(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    _, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, b)
    talk = _start(client, a_token, space="ops", members=["admin"])
    _post(client, a_token, talk["id"], "said before")
    path = f"{API}/conversations/{talk['id']}/group"
    # Only who may give rights, in the browser.
    assert client.get(path, headers=_auth(a_token)).json() == {"may_mark": False, "readers": []}
    assert client.put(path, json={"on": True}, headers=_auth(a_token)).status_code in (401, 403)
    _browser(core, client, admin)
    assert client.get(path).json() == {"may_mark": True, "readers": ["agent-b"]}
    # Not for others than were shown.
    for seen in ([], ["agent-b", "agent-c"]):
        other = client.put(path, json={"on": True, "readers": seen}, headers=ORIGIN)
        assert (other.status_code, other.json()["detail"]["code"]) == (409, "other_readers")
    done = client.put(path, json={"on": True, "readers": ["agent-b"]}, headers=ORIGIN)
    assert done.status_code == 200, done.text
    client.cookies.clear()
    assert len(_read(client, b_token, talk["id"]).json()["messages"]) == 1
    # Who was invited stays, and by invitation again puts the others out.
    assert _read(client, a_token, talk["id"]).status_code == 200
    _browser(core, client, admin)
    assert client.put(path, json={"on": False}, headers=ORIGIN).status_code == 200
    client.cookies.clear()
    assert _read(client, b_token, talk["id"]).status_code == 404
    private = _start(client, a_token, members=["admin"], private=True)
    _browser(core, client, admin)
    path = f"{API}/conversations/{private['id']}/group"
    assert client.get(path).json() == {"may_mark": False, "readers": []}
    assert client.put(path, json={"on": True}, headers=ORIGIN).status_code == 400
    with core.store.transaction() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE comm_conversation SET grouped = 1 WHERE id = ?", (private["id"],))


def test_who_oversees_and_takes_part_starts_one_there(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    core.permissions.grant(a, by=admin, bootstrap=True, pattern=OVERSEE, scope=OPS)
    refused = client.post(
        f"{API}/conversations",
        json={"title": "x", "space": "ops", "group": True},
        headers=_auth(a_token),
    )
    assert refused.status_code == 400
    _takes_part(core, admin, a)
    talk = _start(client, a_token, space="ops", group=True)
    assert [m["name"] for m in talk["members"]] == ["agent-a"]


def test_a_key_limited_to_overseeing_only_reads_along(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    """Also when the agent it is of takes part in the group with its other keys."""
    a, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, a)
    _takes_part(core, admin, b)
    core.permissions.grant(b, by=admin, bootstrap=True, pattern=OVERSEE, scope=OPS)
    talk = _start(client, a_token, space="ops", group=True)
    only = Restriction((OVERSEE, READ, WRITE))
    small = core.identities.issue_token(b.id, "small", restriction=only)[1]
    assert _read(client, small, talk["id"]).status_code == 200
    messages = f"{API}/conversations/{talk['id']}/messages"
    refused = client.post(messages, json={"text": "hello"}, headers=_auth(small))
    assert refused.status_code == 403, refused.text
    _post(client, b_token, talk["id"], "hello")


def test_taking_part_by_a_right_that_reports_is_reported(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    _takes_part(core, admin, a)
    talk = _start(client, a_token, space="ops", group=True)
    _takes_part(core, admin, b, mode=Mode.REPORT)
    for _ in range(2):
        assert _read(client, b_token, talk["id"]).status_code == 200
    with core.store.reading() as conn:
        told = conn.execute("SELECT actor, action FROM report_entry").fetchall()
    assert [tuple(r) for r in told] == [(b.actor, GROUP)]


def test_who_would_read_it_can_be_asked_before_the_conversation_is_opened(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "person-b", (), kind=Kind.PERSON)
    _takes_part(core, admin, a)
    talk = _start(client, a_token, space="ops", group=True)
    _takes_part(core, admin, b)
    asked = client.get(f"{API}/conversations/{talk['id']}/group", headers=_auth(b_token))
    assert (asked.status_code, asked.json()["may_mark"]) == (200, False)


def test_the_log_says_by_which_right_somebody_is_in_a_new_conversation(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    b, _ = _someone(core, admin, "person-b", (), kind=Kind.PERSON)
    c, _ = _someone(core, admin, "agent-c", ())
    _takes_part(core, admin, a)
    _takes_part(core, admin, b)
    core.permissions.grant(c, by=admin, bootstrap=True, pattern=OVERSEE, scope=OPS)
    _start(client, a_token, space="ops", group=True)
    target = [e.target for e in core.audit.entries() if e.action == CREATE][-1]
    assert f"by-group={b.id}" in target
    assert f"overseer={c.id}" in target
    assert f"by-group={c.id}" not in target
