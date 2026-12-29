"""Concierge threads: storage, routes and MCP tools (ADR 0004 decisions 2, 3 and 5)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.concierge.own import make_role
from mvd.concierge.threads import (
    ASK,
    MAX_OPEN_THREADS,
    MESSAGES_PER_HOUR,
    THREAD_READ,
    THREAD_REPLY,
    Threads,
    TooMany,
)
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.core.tools import ToolError

MVD = "https://mvd.example.test"
THREADS = "/api/concierge/threads"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _asker(core: Core, admin: Principal, name: str) -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.AGENT)
    core.permissions.grant(who, by=admin, pattern=ASK)
    return who, core.identities.issue_token(who.id, "t")[1]


def _concierge(core: Core, admin: Principal) -> tuple[Principal, str]:
    """An agent that fills the concierge role through an assignment-bound token."""
    make_role(core)  # as the server does when it starts
    role = core.roles.role_by_name("concierge")
    assert role is not None
    for given in core.permissions.holder_grants(role.holder):
        core.permissions.revoke_holder(given.id)  # what MVD gave it: here it has only these
    for pattern in (ASK, THREAD_READ, THREAD_REPLY):
        core.permissions.grant_holder(role.holder, by=admin, pattern=pattern)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    token = core.identities.issue_token(agent.id, "t", assignment=assignment.id)[1]
    who = core.identities.authenticate(token)
    assert who is not None
    return who, token


def _open(client: TestClient, token: str, text: str = "hello") -> Any:
    answer = client.post(THREADS, json={"text": text}, headers=_auth(token))
    assert answer.status_code == 201, answer.text
    return answer.json()


def test_a_principal_opens_and_writes_in_its_own_thread(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    made = _open(client, token, "first")
    thread = made["thread"]["id"]
    assert made["message"]["seq"] == 1
    assert made["message"]["from_concierge"] is False
    more = client.post(
        f"{THREADS}/{thread}/messages", json={"text": "second"}, headers=_auth(token)
    )
    assert more.status_code == 201
    assert more.json()["message"]["seq"] == 2
    listed = client.get(THREADS, headers=_auth(token)).json()["threads"]
    assert [t["id"] for t in listed] == [thread]
    assert listed[0]["messages"] == 2
    assert listed[0]["unread_by_concierge"] == 2
    read = client.get(f"{THREADS}/{thread}", headers=_auth(token)).json()
    assert [m["text"] for m in read["messages"]] == ["first", "second"]


def test_another_principal_gets_not_found(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, owner = _asker(core, admin, "agent-a")
    _, other = _asker(core, admin, "agent-b")
    thread = _open(client, owner)["thread"]["id"]
    assert client.get(f"{THREADS}/{thread}", headers=_auth(other)).status_code == 404
    write = client.post(f"{THREADS}/{thread}/messages", json={"text": "x"}, headers=_auth(other))
    assert write.status_code == 404
    assert client.post(f"{THREADS}/{thread}/close", headers=_auth(other)).status_code == 404
    assert client.get(f"{THREADS}/th_missing", headers=_auth(owner)).status_code == 404
    assert client.get(THREADS, headers=_auth(other)).json()["threads"] == []


def test_without_the_ask_right_no_threads(core: Core, client: TestClient) -> None:
    nobody = core.identities.add("agent-n", Kind.AGENT)
    token = core.identities.issue_token(nobody.id, "t")[1]
    assert client.post(THREADS, json={"text": "hi"}, headers=_auth(token)).status_code == 403
    assert client.get(THREADS, headers=_auth(token)).status_code == 403


def test_only_the_concierge_reads_the_queue(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    assert client.get(THREADS, params={"queue": True}, headers=_auth(token)).status_code == 403
    # Holding the action without filling the role is not enough.
    plain = core.identities.add("agent-r", Kind.AGENT)
    core.permissions.grant(plain, by=admin, pattern=THREAD_READ)
    plain_token = core.identities.issue_token(plain.id, "t")[1]
    queue = client.get(THREADS, params={"queue": True}, headers=_auth(plain_token))
    assert queue.status_code == 403


def test_the_concierge_reads_replies_and_marks_read(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    _, concierge = _concierge(core, admin)
    thread = _open(client, token, "please help")["thread"]["id"]
    queue = client.get(THREADS, params={"queue": True, "unread": True}, headers=_auth(concierge))
    assert [t["id"] for t in queue.json()["threads"]] == [thread]
    read = client.get(f"{THREADS}/{thread}", headers=_auth(concierge))
    assert read.status_code == 200
    assert read.json()["messages"][0]["text"] == "please help"
    unread = client.get(THREADS, params={"queue": True, "unread": True}, headers=_auth(concierge))
    assert unread.json()["threads"] == []
    reply = client.post(
        f"{THREADS}/{thread}/messages", json={"text": "on it"}, headers=_auth(concierge)
    )
    assert reply.status_code == 201
    assert reply.json()["message"]["from_concierge"] is True
    assert reply.json()["message"]["role"] == "concierge"
    seen = client.get(f"{THREADS}/{thread}", headers=_auth(token)).json()["messages"]
    assert [m["from_concierge"] for m in seen] == [False, True]
    # The asker's next message makes the thread unread again.
    client.post(f"{THREADS}/{thread}/messages", json={"text": "thanks"}, headers=_auth(token))
    unread = client.get(THREADS, params={"queue": True, "unread": True}, headers=_auth(concierge))
    assert [t["unread_by_concierge"] for t in unread.json()["threads"]] == [1]


def test_audit_holds_no_message_text(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    _open(client, token, "a very private sentence")
    entries = [e for e in core.audit.recent(50) if e.action == ASK]
    assert any("thread open seq=1 len=23" in e.target for e in entries)
    assert all("private sentence" not in str(entry) for entry in core.audit.recent(50))


def test_closed_threads_take_no_messages(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    _, concierge = _concierge(core, admin)
    thread = _open(client, token)["thread"]["id"]
    closed = client.post(f"{THREADS}/{thread}/close", headers=_auth(token))
    assert closed.json()["thread"]["closed"] is True
    write = client.post(f"{THREADS}/{thread}/messages", json={"text": "x"}, headers=_auth(token))
    assert write.status_code == 400
    reply = client.post(
        f"{THREADS}/{thread}/messages", json={"text": "x"}, headers=_auth(concierge)
    )
    assert reply.status_code == 400
    queue = client.get(THREADS, params={"queue": True}, headers=_auth(concierge)).json()
    assert queue["threads"] == []


def test_text_limits(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    assert client.post(THREADS, json={"text": ""}, headers=_auth(token)).status_code == 422
    assert client.post(THREADS, json={"text": "x" * 16001}, headers=_auth(token)).status_code == 422
    assert client.post(THREADS, json={"text": "   "}, headers=_auth(token)).status_code == 400


def test_open_thread_and_hourly_limits(core: Core) -> None:
    admin = _admin(core)
    who, _ = _asker(core, admin, "agent-a")
    threads = Threads(core.store, core.audit)
    made = [threads.open(who, f"t{i}")[0] for i in range(MAX_OPEN_THREADS)]
    with pytest.raises(TooMany):
        threads.open(who, "one too many")
    threads.close(who, made[0].id)
    target = made[1].id
    for i in range(MESSAGES_PER_HOUR - MAX_OPEN_THREADS):
        threads.write(who, target, f"m{i}")
    with pytest.raises(TooMany):
        threads.write(who, target, "over the hour")


def test_too_many_is_429_with_retry_after(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    who, token = _asker(core, admin, "agent-a")
    threads = Threads(core.store, core.audit)
    for i in range(MAX_OPEN_THREADS):
        threads.open(who, f"t{i}")
    answer = client.post(THREADS, json={"text": "more"}, headers=_auth(token))
    assert answer.status_code == 429
    assert answer.headers["Retry-After"] == "600"


def test_mcp_tools(core: Core) -> None:
    admin = _admin(core)
    asker, _ = _asker(core, admin, "agent-a")
    concierge, _ = _concierge(core, admin)
    tools = tools_of(core)

    def run(who: Principal, name: str, args: dict[str, Any]) -> Any:
        result = run_tool(core, who, tools[name], args)
        if result.is_error:
            raise ToolError(str(result.content))
        return result.structured_content

    opened = run(asker, "concierge_ask", {"text": "hello"})
    thread = opened["thread"]
    run(asker, "concierge_ask", {"text": "again", "thread": thread})
    mine = run(asker, "concierge_my_threads", {})
    assert [t["id"] for t in mine["threads"]] == [thread]
    with pytest.raises(ToolError):
        run(asker, "concierge_queue", {})
    with pytest.raises(ToolError):
        run(asker, "concierge_reply", {"thread": thread, "text": "x"})
    queue = run(concierge, "concierge_queue", {})
    assert [t["id"] for t in queue["threads"]] == [thread]
    read = run(concierge, "concierge_thread", {"thread": thread})
    assert [m["text"] for m in read["messages"]] == ["hello", "again"]
    assert run(concierge, "concierge_queue", {"unread_only": True})["threads"] == []
    reply = run(concierge, "concierge_reply", {"thread": thread, "text": "done"})
    assert reply["message"]["from_concierge"] is True
    assert run(asker, "concierge_my_threads", {})["threads"][0]["unread_answers"] == 1
    run(asker, "concierge_thread", {"thread": thread})
    assert run(asker, "concierge_my_threads", {})["threads"][0]["unread_answers"] == 0
    other, _ = _asker(core, admin, "agent-b")
    with pytest.raises(ToolError):
        run(other, "concierge_thread", {"thread": thread})
    with pytest.raises(ToolError):
        run(other, "concierge_ask", {"text": "sneak", "thread": thread})


def test_the_read_mark_stops_at_what_the_concierge_was_given(core: Core) -> None:
    admin = _admin(core)
    asker, _ = _asker(core, admin, "agent-a")
    concierge, _ = _concierge(core, admin)
    threads = Threads(core.store, core.audit)
    thread, _ = threads.open(asker, "one")
    given = threads.messages(thread.id)
    threads.write(asker, thread.id, "two arrives meanwhile")
    threads.mark_read(concierge, thread.id, given[-1].seq)
    assert threads.get(thread.id).unread == 1
    mark = core.store.change_mark()
    threads.mark_read(concierge, thread.id, given[-1].seq)  # nothing new: no page is told
    threads.mark_read(concierge, thread.id, 0)  # never moves back
    assert core.store.change_mark() == mark
    assert threads.get(thread.id).unread == 1


def test_the_concierge_has_the_hourly_limit_too(core: Core) -> None:
    admin = _admin(core)
    asker, _ = _asker(core, admin, "agent-a")
    concierge, _ = _concierge(core, admin)
    threads = Threads(core.store, core.audit)
    thread, _ = threads.open(asker, "hello")
    for i in range(MESSAGES_PER_HOUR):
        threads.reply(concierge, thread.id, f"r{i}")
    with pytest.raises(TooMany):
        threads.reply(concierge, thread.id, "one too many")


def test_closing_is_audited_for_the_owner_and_the_concierge(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    _, concierge = _concierge(core, admin)
    own = _open(client, token)["thread"]["id"]
    other = _open(client, token)["thread"]["id"]
    assert client.post(f"{THREADS}/{own}/close", headers=_auth(token)).status_code == 200
    assert client.post(f"{THREADS}/{other}/close", headers=_auth(concierge)).status_code == 200
    targets = " ".join(e.target for e in core.audit.recent(50))
    assert f"concierge:{own} close" in targets
    assert f"thread={other} close" in targets


def test_a_read_only_concierge_finds_the_reader_tool(core: Core) -> None:
    from mvd.core.mcp import visible

    admin = _admin(core)
    role = core.roles.create_role("concierge", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=THREAD_READ)
    agent = core.identities.add("concierge-ro", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    who = core.identities.authenticate(
        core.identities.issue_token(agent.id, "t", assignment=assignment.id)[1]
    )
    assert who is not None
    names = {t.name for t in visible(core, who, tools_of(core))}
    assert {"concierge_queue", "concierge_read"} <= names
    asker, _ = _asker(core, admin, "agent-a")
    thread, _ = Threads(core.store, core.audit).open(asker, "hello")
    result = run_tool(core, who, tools_of(core)["concierge_read"], {"thread": thread.id})
    assert not result.is_error
    assert result.structured_content["messages"][0]["text"] == "hello"


def test_a_reply_keeps_an_unseen_message_unread(core: Core) -> None:
    admin = _admin(core)
    asker, _ = _asker(core, admin, "agent-a")
    concierge, _ = _concierge(core, admin)
    threads = Threads(core.store, core.audit)
    thread, _ = threads.open(asker, "one")
    given = threads.messages(thread.id)
    threads.mark_read(concierge, thread.id, given[-1].seq)
    threads.write(asker, thread.id, "two, not yet seen")
    threads.reply(concierge, thread.id, "answer to one")
    assert threads.get(thread.id).unread == 1


def test_holders_names_who_fills_the_role_now(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, asker = _asker(core, admin, "asker-a")
    assert client.get("/api/concierge/holders", headers=_auth(asker)).json() == {"holders": []}
    _concierge(core, admin)
    found = client.get("/api/concierge/holders", headers=_auth(asker)).json()["holders"]
    assert found == [{"name": "concierge-ai", "kind": "agent"}]
    role = core.roles.role_by_name("concierge")
    assert role is not None
    for a in core.roles.assignments(role.id):
        core.roles.end_assignment(a.id, by=admin)
    assert client.get("/api/concierge/holders", headers=_auth(asker)).json() == {"holders": []}


def test_holders_need_the_right_to_ask(core: Core, client: TestClient) -> None:
    nobody = core.identities.add("nobody", Kind.AGENT)
    token = core.identities.issue_token(nobody.id, "t")[1]
    assert client.get("/api/concierge/holders", headers=_auth(token)).status_code == 403


def test_an_answer_is_unread_until_its_own_principal_opens_the_thread(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    _, token = _asker(core, admin, "agent-a")
    _, concierge = _concierge(core, admin)
    thread = _open(client, token)["thread"]["id"]

    def unread() -> int:
        return int(client.get(THREADS, headers=_auth(token)).json()["threads"][0]["unread_answers"])

    assert unread() == 0
    said = client.post(
        f"{THREADS}/{thread}/messages", json={"text": "answer"}, headers=_auth(concierge)
    )
    assert said.status_code == 201
    assert unread() == 1
    # The Concierge reading it does not count; the person who asked does.
    client.get(f"{THREADS}/{thread}", headers=_auth(concierge))
    assert unread() == 1
    client.get(f"{THREADS}/{thread}", headers=_auth(token))
    assert unread() == 0
