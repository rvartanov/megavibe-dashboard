"""Muting a sender for yourself and stopping one for everyone (ADR 0028 decision 14).
Synthetic principals and texts only."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from test_communication import (  # noqa: F401 (fixtures)
    API,
    HOOK,
    MEMBER,
    _auth,
    _post,
    _someone,
    _start,
    _tool,
    admin,
    client,
    core,
)
from test_request_rules import TEXT, approved, give
from test_requests import ORIGIN, Estate, _browser, estate  # noqa: F401 (fixture)

from mvd.communication import muting
from mvd.communication.conversations import MANAGE, READ, TASK_ASSIGN
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Mode


def _put(client: TestClient, token: str, what: str, who: str, on: bool) -> Any:  # noqa: F811
    return client.put(f"{API}/{what}/{who}", json={"on": on}, headers=_auth(token))


def _waits(client: TestClient, token: str) -> dict[str, Any]:  # noqa: F811
    found: dict[str, Any] = client.get(f"{API}/attention", headers=_auth(token)).json()
    return found


def _wakes(core: Core, who: Principal) -> bool:  # noqa: F811
    option = core.wakes.get(who.id)
    return option is not None and option.pending_since is not None


def test_a_muted_sender_gives_no_notice_and_wakes_nobody(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    _, loud = _someone(core, admin, "agent-loud", (*MEMBER, TASK_ASSIGN))
    b, b_token = _someone(core, admin, "agent-b")
    c, c_token = _someone(core, admin, "agent-c")
    for who in (b, c):
        core.wakes.set_webhook(who.id, HOOK, admin)
    talk = _start(client, loud, members=["agent-b", "agent-c"])
    assert _put(client, b_token, "muted", "agent-loud", True).json()["muted"][0]["name"] == (
        "agent-loud"
    )
    _post(client, loud, talk["id"], "@agent-b and @agent-c look")
    assert (_wakes(core, b), _wakes(core, c)) == (False, True)
    seen = _waits(client, b_token)
    assert (seen["items"], seen["unread_total"]) == ([], 1)
    assert [i["kind"] for i in _waits(client, c_token)["items"]] == ["mention"]
    inbox = client.get(f"{API}/inbox", headers=_auth(b_token)).json()
    assert (inbox["direct"], inbox["conversations"][0]["unread"]) == (0, 1)
    # Also not in a conversation of the two of them, and the message is there to read.
    private = _start(client, loud, "Private", members=["agent-b"], private=True)
    _post(client, loud, private["id"], "only for b")
    assert not _wakes(core, b)
    assert _waits(client, b_token)["items"] == []
    read = client.get(f"{API}/conversations/{private['id']}", headers=_auth(b_token)).json()
    assert [m["text"] for m in read["messages"]] == ["only for b"]
    # A task needs a right of its own, so it comes.
    _post(client, loud, talk["id"], "do this", kind="task", assignee="agent-b")
    assert [i["kind"] for i in _waits(client, b_token)["items"]] == ["task"]
    assert _put(client, b_token, "muted", "agent-loud", False).json()["muted"] == []
    _post(client, loud, private["id"], "and now")
    assert _wakes(core, b)


def test_a_muted_sender_ends_no_wait(core: Core, admin: Principal, client: TestClient) -> None:  # noqa: F811
    a, a_token = _someone(core, admin, "agent-a")
    b, _ = _someone(core, admin, "agent-b")
    talk = _start(client, a_token, members=["agent-b"], private=True)
    before = _tool(core, b, "hub_inbox", {})["up_to"]
    assert _tool(core, b, "hub_mute", {"participant": "agent-a"})["muted"] == [
        {"id": a.id, "name": "agent-a"}
    ]
    _post(client, a_token, talk["id"], "hello")
    waited = _tool(core, b, "hub_wait", {"after": before, "timeout_seconds": 1})
    assert waited["messages"] == []
    everything = {"after": before, "scope": "all", "timeout_seconds": 1}
    assert len(_tool(core, b, "hub_wait", everything)["messages"]) == 1
    assert _tool(core, b, "hub_mute", {"participant": "agent-a", "on": False})["muted"] == []


def test_a_person_that_muted_gets_no_push(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
    monkeypatch: Any,
) -> None:
    told: list[str] = []
    monkeypatch.setattr(core.push, "event", lambda person, *_: told.append(person.name))
    _, a = _someone(core, admin, "agent-a")
    _, one = _someone(core, admin, "person-b", kind=Kind.PERSON)
    _someone(core, admin, "person-c", kind=Kind.PERSON)
    talk = _start(client, a, members=["person-b", "person-c"])
    _put(client, one, "muted", "agent-a", True)
    _post(client, a, talk["id"], "@person-b @person-c look")
    assert told == ["person-c"]


def test_stopping_a_sender_is_for_who_may_pause_an_account(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", (*MEMBER, MANAGE))
    b, b_token = _someone(core, admin, "agent-b")
    keeper = core.identities.issue_token(admin.id, "t")[1]
    talk = _start(client, a_token, members=["agent-b"])
    assert _put(client, b_token, "stopped", "agent-a", True).status_code == 403
    assert _put(client, keeper, "stopped", admin.id, True).status_code == 400
    done = _put(client, keeper, "stopped", "agent-a", True)
    assert done.status_code == 200, done.text
    assert [s["id"] for s in done.json()["stopped"]] == [a.id]
    for path, body in (
        (f"conversations/{talk['id']}/messages", {"text": "still here"}),
        ("conversations", {"title": "Another"}),
        (f"conversations/{talk['id']}/members", {"member": "admin"}),
    ):
        refused = client.post(f"{API}/{path}", json=body, headers=_auth(a_token))
        assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "stopped")
    # It still reads, and others do not learn who is stopped.
    here = f"{API}/conversations/{talk['id']}"
    assert client.get(here, headers=_auth(a_token)).status_code == 200
    seen = client.get(f"{API}/muted", headers=_auth(b_token)).json()
    assert seen == {"muted": [], "stopped": [], "may_stop": False}
    lines = [e.target for e in core.audit.entries() if e.action == "core.principal.manage"]
    assert f"principal:{a.id} conversations=stopped" in lines
    # Giving it back asks a person for a strong sign-in, as for a paused account.
    assert _put(client, keeper, "stopped", a.id, False).status_code == 403
    page = _browser(core, admin.id)
    open_again = page.put(f"{API}/stopped/{a.id}", json={"on": False}, headers=ORIGIN)
    assert open_again.json()["stopped"] == []
    _post(client, a_token, talk["id"], "back again")
    assert b.active


def test_stopping_waits_for_a_yes_where_pausing_does(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    _, a = _someone(core, admin, "agent-a")
    helper, token = _someone(core, admin, "agent-b")
    core.permissions.grant(helper, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    assert _put(client, token, "stopped", "agent-a", True).status_code == 202
    _start(client, a)


def test_who_is_wrong_and_who_is_removed(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a")
    assert _put(client, a_token, "muted", "agent-a", True).status_code == 400
    assert _put(client, a_token, "muted", "nobody", True).status_code == 400
    body = client.put(f"{API}/muted/admin", json={"on": "yes"}, headers=_auth(a_token))
    assert body.status_code == 422
    none, _ = _someone(core, admin, "agent-none", ())
    limited = core.identities.issue_token(none.id, "t", 1, Restriction(("docs.page.read",)))[1]
    assert _put(client, limited, "muted", a.id, True).status_code == 403


def test_a_muted_sender_still_brings_work_a_standing_permission_gave(
    core: Core,  # noqa: F811
    estate: Estate,  # noqa: F811
) -> None:
    give(estate)
    core.wakes.set_webhook(estate.worker.id, HOOK, estate.person)
    before = estate.call(estate.worker, "hub_inbox")["up_to"]
    estate.call(estate.worker, "hub_mute", participant=estate.asker.name)
    assert approved(estate)
    assert _wakes(core, estate.worker)
    waited = estate.call(estate.worker, "hub_wait", after=before, timeout_seconds=1)
    assert [TEXT in m["text"] for m in waited["messages"]] == [True]
    # Its other messages stay quiet.
    after = estate.call(estate.worker, "hub_inbox")["up_to"]
    words = f"@{estate.worker.name} look"
    estate.call(estate.asker, "hub_post", conversation=estate.cid, text=words)
    waited = estate.call(estate.worker, "hub_wait", after=after, timeout_seconds=1)
    assert waited["messages"] == []


def test_a_stopped_sender_asks_nothing_under_a_standing_permission(
    core: Core,  # noqa: F811
    estate: Estate,  # noqa: F811
) -> None:
    give(estate)
    muting.stop(core.store, estate.asker.id, True, "test")
    said = estate.refused(
        estate.asker,
        "request_create",
        conversation=estate.cid,
        person="person-a",
        worker="agent-b",
        kind="publish",
        summary="Put the new homepage live",
        action=TEXT,
    )
    assert "stopped" in said


def test_muting_is_in_the_log_and_not_for_a_key_that_only_reads(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a")
    _, reads = core.identities.issue_token(a.id, "reads", restriction=Restriction((READ,), None))
    assert _put(client, reads, "muted", "admin", True).status_code == 403
    for on in (True, False):
        assert _put(client, a_token, "muted", "admin", on).status_code == 200
    told = [e.target for e in core.audit.entries() if e.target.startswith(f"principal:{admin.id} ")]
    assert sorted(told) == [f"principal:{admin.id} heard again", f"principal:{admin.id} muted"]
