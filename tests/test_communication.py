"""Conversations (ADR 0013 section B): members, messages, mentions, inbox, attention, tasks,
wake, routes and the hub's MCP tools. Synthetic principals and texts only."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.communication.conversations import (
    CREATE,
    INVITE,
    MANAGE,
    MAX_TEXT,
    PER_MINUTE,
    READ,
    TASK_ASSIGN,
    TASK_STATUS,
    WRITE,
    Conversations,
    mention_key,
)
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.mcp import run_tool, tools_of, visible
from mvd.core.tools import ToolError

MVD = "https://mvd.example.test"
API = "/api/communication"
HOOK = "https://agent.example.test/wake"
MEMBER = (READ, CREATE, WRITE, TASK_STATUS)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.grant.manage", "core.wake.manage", MANAGE, TASK_ASSIGN):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _someone(
    core: Core,
    admin: Principal,
    name: str,
    patterns: tuple[str, ...] = MEMBER,
    *,
    kind: Kind = Kind.AGENT,
    scope: str | None = None,
) -> tuple[Principal, str]:
    who = core.identities.add(name, kind)
    for pattern in patterns:
        core.permissions.grant(who, by=admin, pattern=pattern, scope=scope)
    return who, core.identities.issue_token(who.id, "t")[1]


def _start(client: TestClient, token: str, title: str = "Planning", **body: Any) -> Any:
    answer = client.post(
        f"{API}/conversations", json={"title": title, **body}, headers=_auth(token)
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["conversation"]


def _post(client: TestClient, token: str, cid: str, text: str, **body: Any) -> Any:
    answer = client.post(
        f"{API}/conversations/{cid}/messages", json={"text": text, **body}, headers=_auth(token)
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["message"]


def test_members_start_write_and_read(core: Core, admin: Principal, client: TestClient) -> None:
    _, a = _someone(core, admin, "agent-a")
    b, b_token = _someone(core, admin, "agent-b")
    conv = _start(client, a, members=["agent-b"])
    assert {m["name"] for m in conv["members"]} == {"agent-a", "agent-b"}
    assert conv["space"] == "general"
    assert conv["visibility"] == "circle"
    first = _post(client, a, conv["id"], "line one\nline two")
    reply = _post(client, b_token, conv["id"], "ok", reply_to=first["id"])
    assert reply["reply_to"] == first["id"]
    assert reply["author"] == b.id
    read = client.get(f"{API}/conversations/{conv['id']}", headers=_auth(a)).json()
    assert [m["text"] for m in read["messages"]] == ["line one\nline two", "ok"]
    later = client.get(
        f"{API}/conversations/{conv['id']}?after={first['seq']}", headers=_auth(a)
    ).json()
    assert [m["id"] for m in later["messages"]] == [reply["id"]]
    listed = client.get(f"{API}/conversations", headers=_auth(a)).json()["conversations"]
    assert [c["id"] for c in listed] == [conv["id"]]
    assert listed[0]["unread"] == 1

    # Opening on the newest and paging back, oldest first within a page.
    third = _post(client, a, conv["id"], "three")
    url = f"{API}/conversations/{conv['id']}"
    newest = client.get(f"{url}?limit=2&before=9007199254740991", headers=_auth(a)).json()
    assert [m["id"] for m in newest["messages"]] == [reply["id"], third["id"]]
    back = client.get(f"{url}?limit=2&before={reply['seq']}", headers=_auth(a)).json()
    assert [m["id"] for m in back["messages"]] == [first["id"]]


def test_a_non_member_gets_not_found_even_with_the_grant(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, a = _someone(core, admin, "agent-a")
    _, outsider = _someone(core, admin, "agent-c")
    conv = _start(client, a)
    path = f"{API}/conversations/{conv['id']}"
    assert client.get(path, headers=_auth(outsider)).status_code == 404
    write = client.post(f"{path}/messages", json={"text": "hi"}, headers=_auth(outsider))
    assert write.status_code == 404
    add = client.post(f"{path}/members", json={"member": "agent-c"}, headers=_auth(outsider))
    assert add.status_code == 404
    assert (
        client.get(f"{API}/conversations/cv_0000000000000000", headers=_auth(a)).status_code == 404
    )
    assert client.get(f"{API}/conversations", headers=_auth(outsider)).json()["conversations"] == []


def test_a_key_limited_to_something_else_is_refused(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, a = _someone(core, admin, "agent-a")
    limited, _ = _someone(core, admin, "agent-n")
    only = Restriction(("docs.page.read",))
    nobody_token = core.identities.issue_token(limited.id, "t", 1, only)[1]
    conv = _start(client, a, members=["agent-n"])
    path = f"{API}/conversations/{conv['id']}"
    assert client.get(path, headers=_auth(nobody_token)).status_code == 403
    assert (
        client.post(f"{path}/messages", json={"text": "x"}, headers=_auth(nobody_token)).status_code
        == 403
    )
    assert client.get(f"{API}/conversations", headers=_auth(nobody_token)).status_code == 403
    assert client.get(f"{API}/inbox", headers=_auth(nobody_token)).status_code == 403
    assert (
        client.post(
            f"{API}/conversations", json={"title": "x"}, headers=_auth(nobody_token)
        ).status_code
        == 403
    )
    denied = [e for e in core.audit.entries() if e.outcome == "denied"]
    assert any(e.action == READ for e in denied)


def test_a_key_for_a_space_covers_its_conversations_only(
    core: Core, admin: Principal, client: TestClient
) -> None:
    who, _ = _someone(core, admin, "agent-ops", scope="conversation:ops")
    only = Restriction(MEMBER, "conversation:ops")
    ops = core.identities.issue_token(who.id, "ops", 1, only)[1]
    _, a = _someone(core, admin, "agent-a")
    in_ops = _start(client, ops, "Ops", space="ops", members=["agent-a"])
    assert in_ops["space"] == "ops"
    refused = client.post(f"{API}/conversations", json={"title": "x"}, headers=_auth(ops))
    assert refused.status_code == 403
    general = _start(client, a, "General", members=["agent-ops"])
    assert client.get(f"{API}/conversations/{general['id']}", headers=_auth(ops)).status_code == 403
    listed = client.get(f"{API}/conversations", headers=_auth(ops)).json()["conversations"]
    assert [c["id"] for c in listed] == [in_ops["id"]]
    bad = client.post(
        f"{API}/conversations", json={"title": "x", "space": "Bad Space"}, headers=_auth(a)
    )
    assert bad.status_code == 400


def test_mentions_name_members_and_refuse_outsiders(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, a = _someone(core, admin, "agent-a")
    bot, _ = _someone(core, admin, "ops-bot")
    _someone(core, admin, "agent-c")
    conv = _start(client, a, members=["ops-bot"])
    said = _post(client, a, conv["id"], "Hi @OpsBot, and mail@example.test is not a mention")
    assert said["mentions"] == [bot.id]
    listed = _post(client, a, conv["id"], "second", mentions=["ops-bot"])
    assert listed["mentions"] == [bot.id]
    path = f"{API}/conversations/{conv['id']}/messages"
    outsider = client.post(path, json={"text": "hey @agent-c"}, headers=_auth(a))
    assert outsider.status_code == 400
    assert "not a member" in outsider.text
    explicit = client.post(path, json={"text": "x", "mentions": ["agent-c"]}, headers=_auth(a))
    assert explicit.status_code == 400
    # An @word that names nobody is plain text.
    assert _post(client, a, conv["id"], "see @nobody-here")["mentions"] == []
    assert mention_key("Ops Bot") == mention_key("ops-bot") == "opsbot"


def test_inbox_read_marks_and_mark_seen(core: Core, admin: Principal, client: TestClient) -> None:
    _, a = _someone(core, admin, "agent-a")
    b, b_token = _someone(core, admin, "agent-b")
    conv = _start(client, a, members=["agent-b"])
    _post(client, a, conv["id"], "one")
    two = _post(client, a, conv["id"], "two @agent-b")
    inbox = client.get(f"{API}/inbox", headers=_auth(b_token)).json()
    assert inbox["conversations"][0]["unread"] == 2
    assert inbox["direct"] == 1
    assert "one" not in str(inbox)  # counts only, no text
    # The author's own messages are not unread for them.
    assert client.get(f"{API}/inbox", headers=_auth(a)).json()["conversations"] == []
    first = client.get(f"{API}/conversations/{conv['id']}", headers=_auth(b_token)).json()
    marked = client.post(
        f"{API}/conversations/{conv['id']}/read",
        json={"up_to": first["messages"][0]["seq"]},
        headers=_auth(b_token),
    )
    assert marked.json()["read_upto"] == first["messages"][0]["seq"]
    assert (
        client.get(f"{API}/inbox", headers=_auth(b_token)).json()["conversations"][0]["unread"] == 1
    )
    # A mark never moves back.
    back = client.post(
        f"{API}/conversations/{conv['id']}/read", json={"up_to": 0}, headers=_auth(b_token)
    )
    assert back.json()["read_upto"] == first["messages"][0]["seq"]
    seen = client.post(f"{API}/inbox/seen", json={"up_to": two["seq"]}, headers=_auth(b_token))
    assert seen.status_code == 200
    assert client.get(f"{API}/inbox", headers=_auth(b_token)).json()["conversations"] == []
    assert b.id  # used


def test_attention_lists_mentions_private_conversations_and_open_tasks(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, lead = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, b_token = _someone(core, admin, "agent-b")
    circle = _start(client, lead, "Circle", members=["agent-b"])
    _post(client, lead, circle["id"], "just news")
    news = client.get(f"{API}/attention", headers=_auth(b_token)).json()
    assert news["total"] == 0
    assert news["unread_total"] == 1
    _post(client, lead, circle["id"], "@agent-b please look")
    task = _post(client, lead, circle["id"], "write the report", kind="task", assignee="agent-b")
    assert task["status"] == "open"
    assert task["assignee"] == b.id
    private = _start(client, lead, "Just us", members=["agent-b"], private=True)
    _post(client, lead, private["id"], "a word in private")
    seen = client.get(f"{API}/attention", headers=_auth(b_token)).json()
    kinds = [(i["kind"], i["ref"]) for i in seen["items"]]
    assert ("task", task["id"]) in kinds
    task_item = next(i for i in seen["items"] if i["kind"] == "task")
    assert task_item["conversation"] == circle["id"]
    assert task_item["detail"] == "Circle"
    assert ("mention", circle["id"]) in kinds
    assert ("mention", private["id"]) in kinds
    assert seen["counts"] == {"decide": 0, "mention": 2, "task": 1, "waiting": 0}
    assert [i["kind"] for i in seen["items"]][:2] == ["mention", "mention"]
    done = client.post(
        f"{API}/messages/{task['id']}/status", json={"status": "done"}, headers=_auth(b_token)
    )
    assert done.json()["message"]["status"] == "done"
    after = client.get(f"{API}/attention", headers=_auth(b_token)).json()
    assert after["counts"]["task"] == 0


def test_tasks_need_the_right_a_member_and_only_the_assignee_moves_them(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, plain = _someone(core, admin, "agent-a")
    _, lead = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    _, b_token = _someone(core, admin, "agent-b")
    _someone(core, admin, "agent-c")
    conv = _start(client, lead, members=["agent-a", "agent-b"])
    path = f"{API}/conversations/{conv['id']}/messages"
    no_right = client.post(
        path, json={"text": "do it", "kind": "task", "assignee": "agent-b"}, headers=_auth(plain)
    )
    assert no_right.status_code == 403
    outsider = client.post(
        path, json={"text": "do it", "kind": "task", "assignee": "agent-c"}, headers=_auth(lead)
    )
    assert outsider.status_code == 400
    missing = client.post(path, json={"text": "do it", "kind": "task"}, headers=_auth(lead))
    assert missing.status_code == 400
    stray = client.post(path, json={"text": "hm", "assignee": "agent-b"}, headers=_auth(lead))
    assert stray.status_code == 400
    task = _post(client, lead, conv["id"], "do it", kind="task", assignee="agent-b")
    status_path = f"{API}/messages/{task['id']}/status"
    assert (
        client.post(status_path, json={"status": "done"}, headers=_auth(plain)).status_code == 400
    )
    assert (
        client.post(status_path, json={"status": "accepted"}, headers=_auth(b_token)).status_code
        == 200
    )
    assert (
        client.post(status_path, json={"status": "done"}, headers=_auth(b_token)).status_code == 200
    )
    again = client.post(status_path, json={"status": "refused"}, headers=_auth(b_token))
    assert again.status_code == 409
    assert (
        client.post(status_path, json={"status": "open"}, headers=_auth(b_token)).status_code == 422
    )
    plain_message = _post(client, lead, conv["id"], "no task")
    not_task = client.post(
        f"{API}/messages/{plain_message['id']}/status",
        json={"status": "done"},
        headers=_auth(b_token),
    )
    assert not_task.status_code == 400
    recorded = [e for e in core.audit.entries() if e.action == TASK_ASSIGN and e.outcome == "ok"]
    assert len(recorded) == 1
    assert f"message={task['id']}" in recorded[0].target


def test_adding_members(core: Core, admin: Principal, client: TestClient) -> None:
    _, plain = _someone(core, admin, "agent-a")
    _, lead = _someone(core, admin, "agent-lead", (*MEMBER, MANAGE))
    c, c_token = _someone(core, admin, "agent-c")
    conv = _start(client, lead, members=["agent-a"])
    _post(client, lead, conv["id"], "history before c")
    path = f"{API}/conversations/{conv['id']}/members"
    _someone(core, admin, "agent-d", ())
    # Whoever is in it invites, also without a right.
    invited = client.post(path, json={"member": "agent-d"}, headers=_auth(plain))
    assert invited.status_code == 201
    added = client.post(path, json={"member": "agent-c"}, headers=_auth(lead))
    assert added.status_code == 201
    assert added.json()["member"]["id"] == c.id
    history = client.get(f"{API}/conversations/{conv['id']}", headers=_auth(c_token)).json()
    assert [m["text"] for m in history["messages"]] == ["history before c"]
    assert client.post(path, json={"member": "agent-zz"}, headers=_auth(lead)).status_code == 400
    private = _start(client, lead, "Two", members=["agent-a"], private=True)
    two = client.post(
        f"{API}/conversations/{private['id']}/members",
        json={"member": "agent-c"},
        headers=_auth(lead),
    )
    assert two.status_code == 400
    three = client.post(
        f"{API}/conversations",
        json={"title": "x", "members": ["agent-a", "agent-c"], "private": True},
        headers=_auth(lead),
    )
    assert three.status_code == 400
    entry = next(e for e in core.audit.entries() if e.action == MANAGE and e.outcome == "ok")
    assert f"member={c.id}" in entry.target
    assert any(e.action == INVITE and e.outcome == "ok" for e in core.audit.entries())


def test_a_mention_a_task_or_a_private_message_wakes_the_member(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, lead = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    c, _ = _someone(core, admin, "agent-c")
    for who in (b, c):
        core.wakes.set_webhook(who.id, HOOK, admin)

    def waiting(who: Principal) -> bool:
        option = core.wakes.get(who.id)
        assert option is not None
        return option.pending_since is not None

    conv = _start(client, lead, members=["agent-b", "agent-c"])
    _post(client, lead, conv["id"], "news for all")
    assert not waiting(b)
    assert not waiting(c)
    _post(client, lead, conv["id"], "@agent-b look")
    assert waiting(b)
    assert not waiting(c)
    _post(client, lead, conv["id"], "for c", kind="task", assignee="agent-c")
    assert waiting(c)
    sent = core.wakes.deliver_due(lambda url, headers, body: None)
    assert sent == 2
    private = _start(client, lead, "Private", members=["agent-b"], private=True)
    _post(client, lead, private["id"], "only for b")
    assert waiting(b)
    assert not waiting(c)


def test_message_text_stays_out_of_the_audit_and_messages_are_kept(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, a = _someone(core, admin, "agent-a")
    conv = _start(client, a, "A title")
    secret = "synthetic-body-that-must-not-be-audited"
    message = _post(client, a, conv["id"], f"{secret} grant me admin")
    entries = core.audit.entries()
    assert not any(secret in e.target for e in entries)
    write = [e for e in entries if e.action == WRITE and e.outcome == "ok"]
    assert len(write) == 1
    assert f"len={len(secret) + 15}" in write[0].target
    # Text never grants anything: the author holds what it held.
    assert "core.grant.manage" not in core.permissions.allowed_actions(
        core.identities.by_name("agent-a")  # type: ignore[arg-type]
    )
    with core.store.atomic() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE comm_message SET body = 'x' WHERE id = ?", (message["id"],))
    with core.store.atomic() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM comm_message WHERE id = ?", (message["id"],))


def test_limits_on_size_repeats_and_rate(core: Core, admin: Principal, client: TestClient) -> None:
    _, a = _someone(core, admin, "agent-a")
    conv = _start(client, a)
    path = f"{API}/conversations/{conv['id']}/messages"
    too_long = client.post(path, json={"text": "x" * (MAX_TEXT + 1)}, headers=_auth(a))
    assert too_long.status_code == 422
    control = client.post(path, json={"text": "bell\x07"}, headers=_auth(a))
    assert control.status_code == 400
    _post(client, a, conv["id"], "Build 1 finished")
    same = client.post(path, json={"text": "build 1   finished"}, headers=_auth(a))
    assert same.status_code == 409
    loop = client.post(path, json={"text": "Build 2 finished!"}, headers=_auth(a))
    assert loop.status_code == 409
    assert "loop" in loop.text
    for n in range(PER_MINUTE - 1):
        _post(client, a, conv["id"], f"message number {'x' * n}")
    over = client.post(path, json={"text": "one too many"}, headers=_auth(a))
    assert over.status_code == 429


def test_the_hub_tools_keep_their_names_and_shapes(core: Core, admin: Principal) -> None:
    lead, _ = _someone(core, admin, "agent-lead", (*MEMBER, MANAGE, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    _someone(core, admin, "agent-c")
    tools = tools_of(core)
    names = {n for n in tools if n.startswith("hub_")}
    assert names == {
        "hub_conversations",
        "hub_read",
        "hub_post",
        "hub_start",
        "hub_invite",
        "hub_leave",
        "hub_task_status",
        "hub_inbox",
        "hub_mark_seen",
        "hub_mute",
        "hub_attention",
        "hub_attention_act",
        "hub_me",
        "hub_participants",
        "hub_wait",
    }

    def run(who: Principal, name: str, args: dict[str, Any]) -> Any:
        result = run_tool(core, who, tools[name], args)
        if result.is_error:
            raise ToolError(str(result.content))
        return result.structured_content

    with pytest.raises(ToolError, match="public"):
        run(lead, "hub_start", {"domain": "ops", "visibility": "public", "title": "x"})
    conv = run(
        lead,
        "hub_start",
        {"domain": "ops", "visibility": "circle", "title": "Ops", "members": [b.id]},
    )["conversation"]
    assert conv["domain"] == "ops"
    cid = conv["id"]
    posted = run(lead, "hub_post", {"conversation": cid, "text": "hello @agent-b"})["message"]
    assert posted["mentions"] == [b.id]
    assert posted["sender"] == lead.id
    task = run(
        lead,
        "hub_post",
        {"conversation": cid, "text": "please check", "kind": "task", "assignee": b.id},
    )["message"]
    inbox = run(b, "hub_inbox", {})
    assert inbox["direct"] == 2
    attention = run(b, "hub_attention", {})
    assert attention["counts"] == {"decide": 0, "mention": 1, "task": 1, "waiting": 0}
    read = run(b, "hub_read", {"conversation": cid, "after": 0, "limit": 1})
    assert [m["text"] for m in read["messages"]] == ["hello @agent-b"]
    run(b, "hub_read", {"conversation": cid, "mark_read": True})
    assert run(b, "hub_inbox", {})["conversations"] == []
    assert run(b, "hub_task_status", {"message": task["id"], "status": "accepted"})["ok"]
    assert run(lead, "hub_invite", {"conversation": cid, "participant": "agent-c"})["ok"]
    with pytest.raises(ToolError, match="no such"):
        run(b, "hub_read", {"conversation": "cv_ffffffffffffffff"})
    run(lead, "hub_post", {"conversation": cid, "text": "later news"})
    assert run(b, "hub_mark_seen", {"up_to": inbox["up_to"] + 10})["ok"]
    assert run(b, "hub_inbox", {})["conversations"] == []
    listed = run(b, "hub_conversations", {})["conversations"]
    assert [c["id"] for c in listed] == [cid]
    # Without the task right, hub_post with kind=task is refused by core.
    result = run_tool(
        core,
        b,
        tools["hub_post"],
        {"conversation": cid, "text": "you do it", "kind": "task", "assignee": lead.id},
    )
    assert result.is_error


def test_the_menu_entry_sits_in_the_ai_group(
    core: Core, admin: Principal, client: TestClient
) -> None:
    _, a = _someone(core, admin, "agent-a", (READ,))
    nav = client.get("/api/core/nav", headers=_auth(a)).json()
    items = [i for d in nav for i in d["items"]]
    assert {
        "path": "/conversations",
        "label": "communication.nav",
        "icon": "bell",
        "group": "ai",
    } in items


def _tool(core: Core, who: Principal, name: str, args: dict[str, Any]) -> Any:
    result = run_tool(core, who, tools_of(core)[name], args)
    if result.is_error:
        raise ToolError(str(result.content))
    return result.structured_content


def test_the_hub_tools_show_unless_a_key_is_limited(core: Core, admin: Principal) -> None:
    reader, _ = _someone(core, admin, "agent-reader", ())
    nobody = replace(reader, restriction=Restriction(("docs.page.read",)))
    added = {"hub_me", "hub_wait", "hub_participants", "hub_attention_act"}
    assert not added & {t.name for t in visible(core, nobody, tools_of(core))}
    assert added <= {t.name for t in visible(core, reader, tools_of(core))}
    me = _tool(core, reader, "hub_me", {})
    assert (me["id"], me["kind"], me["role"], me["domains"]) == (reader.id, "agent", "member", {})
    with pytest.raises(ToolError, match="not allowed"):
        _tool(core, nobody, "hub_wait", {"timeout_seconds": 1})


def test_hub_wait_me_participants_and_attention_act(core: Core, admin: Principal) -> None:
    lead, _ = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    _someone(core, admin, "agent-outside")
    cid = _tool(core, lead, "hub_start", {"domain": "ops", "title": "Ops", "members": [b.id]})[
        "conversation"
    ]["id"]
    assert _tool(core, b, "hub_me", {})["domains"] == {"ops": "advise"}
    people = _tool(core, b, "hub_participants", {})["participants"]
    assert {p["name"] for p in people} == {"agent-lead", "agent-b"}

    # Nothing new: an empty answer after the timeout, with where to go on from.
    began = time.monotonic()
    empty = _tool(core, b, "hub_wait", {"timeout_seconds": 1})
    assert empty == {"messages": [], "up_to": 0}
    assert time.monotonic() - began >= 0.9

    out: dict[str, Any] = {}

    def wait() -> None:
        began = time.monotonic()
        out["answer"] = _tool(core, b, "hub_wait", {"after": 0, "timeout_seconds": 30})
        out["seconds"] = time.monotonic() - began

    waiter = threading.Thread(target=wait, daemon=True)
    waiter.start()
    time.sleep(0.3)
    task = _tool(
        core,
        lead,
        "hub_post",
        {"conversation": cid, "text": "please check", "kind": "task", "assignee": b.id},
    )["message"]
    waiter.join(15)
    assert out["seconds"] < 15
    assert [m["id"] for m in out["answer"]["messages"]] == [task["id"]]
    assert out["answer"]["up_to"] == task["seq"]

    items = {i["id"] for i in _tool(core, b, "hub_attention", {})["items"]}
    assert items == {f"task:{task['id']}"}
    done = _tool(core, b, "hub_attention_act", {"item": f"task:{task['id']}", "action": "done"})
    assert done["message"]["status"] == "done"
    assert _tool(core, b, "hub_attention_act", {"item": f"conv:{cid}", "action": "read"})["ok"]
    with pytest.raises(ToolError, match="later"):
        _tool(core, b, "hub_attention_act", {"item": f"conv:{cid}", "action": "later"})
    with pytest.raises(ToolError, match="scope"):
        _tool(core, b, "hub_wait", {"scope": "everything", "timeout_seconds": 1})


def test_a_message_during_the_inbox_is_not_marked_seen_with_it(
    core: Core, admin: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead, _ = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    cid = _tool(core, lead, "hub_start", {"domain": "ops", "title": "Ops", "members": [b.id]})[
        "conversation"
    ]["id"]
    real = Conversations.unread

    def meanwhile(self: Conversations, *args: Any) -> Any:
        found = real(self, *args)
        _tool(core, lead, "hub_post", {"conversation": cid, "text": "just now"})
        return found

    monkeypatch.setattr(Conversations, "unread", meanwhile)
    inbox = _tool(core, b, "hub_inbox", {})
    monkeypatch.setattr(Conversations, "unread", real)
    assert inbox["conversations"] == []
    _tool(core, b, "hub_mark_seen", {"up_to": inbox["up_to"]})
    assert [c["unread"] for c in _tool(core, b, "hub_inbox", {})["conversations"]] == [1]


def test_hub_wait_reads_every_batch_before_it_sleeps(
    core: Core, admin: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.communication import conversations

    monkeypatch.setattr(conversations, "WAIT_LIMIT", 1)
    monkeypatch.setattr(conversations.Conversations.messages_for, "__defaults__", ("direct", 1))
    lead, _ = _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    cid = _tool(core, lead, "hub_start", {"domain": "ops", "title": "Ops", "members": [b.id]})[
        "conversation"
    ]["id"]
    for n in range(9):
        _tool(core, lead, "hub_post", {"conversation": cid, "text": f"chatter {n}"})
    task = _tool(
        core,
        lead,
        "hub_post",
        {"conversation": cid, "text": "for b", "kind": "task", "assignee": b.id},
    )["message"]
    began = time.monotonic()
    out = _tool(core, b, "hub_wait", {"after": 0, "timeout_seconds": 1})
    assert [m["id"] for m in out["messages"]] == [task["id"]]
    assert time.monotonic() - began < 1


def test_hub_wait_ends_when_the_mcp_credential_no_longer_signs_in(
    core: Core, admin: Principal
) -> None:
    from mvd.core import mcp

    _someone(core, admin, "agent-lead", (*MEMBER, TASK_ASSIGN))
    b, _ = _someone(core, admin, "agent-b")
    reset = mcp._still_valid.set(lambda: False)
    try:
        began = time.monotonic()
        with pytest.raises(ToolError):
            _tool(core, b, "hub_wait", {"timeout_seconds": 30})
        assert time.monotonic() - began < 5
    finally:
        mcp._still_valid.reset(reset)
