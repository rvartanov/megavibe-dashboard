"""A person's instruction to the Concierge (ADR 0004 decision 6, ADR 0009 step 3): MVD marks a
message only when a person writes it in a passkey session in their own thread, and the
Concierge carries it out with that person's rights while it still counts."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.concierge.own import make_role
from mvd.concierge.threads import ASK, THREAD_READ, THREAD_REPLY
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.core.sessions import COOKIE
from mvd.core.tools import Tool

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _person(core: Core) -> Principal:
    who = core.identities.add("maintainer", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage", ASK):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.principal.manage")
    return who


def _passkey_session(core: Core, person_id: str) -> str:
    """A session on a token a passkey owns, as a passkey sign-in starts (synthetic row)."""
    token_id, _ = core.identities.issue_token(person_id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES ('pk_a', ?, 'cred-a', x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (person_id, token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    return sid


def _concierge(core: Core, admin: Principal) -> Principal:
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
    return who


def _make_tool(core: Core) -> Tool:
    def make(who: Principal, args: Any) -> dict[str, str]:
        return core.perform(
            who,
            "core.principal.manage",
            lambda: {"id": core.identities.add(str(args["name"]), Kind.AGENT).id},
        )

    return Tool("make", "test", make, action="core.principal.manage", read_only=False)


def _open_with_passkey(core: Core, client: TestClient, person: Principal, text: str) -> Any:
    client.cookies.set(COOKIE, _passkey_session(core, person.id))
    opened = client.post("/api/concierge/threads", json={"text": text}, headers=ORIGIN)
    assert opened.status_code == 201
    return opened.json()


def _read(core: Core, concierge: Principal, thread_id: str) -> list[dict[str, Any]]:
    tool = tools_of(core)["concierge_read"]
    answer = run_tool(core, concierge, tool, {"thread": thread_id})
    assert not answer.is_error
    messages: list[dict[str, Any]] = answer.structured_content["messages"]
    return messages


def test_a_passkey_message_in_ones_own_thread_is_an_instruction(
    core: Core, client: TestClient
) -> None:
    person = _person(core)
    concierge = _concierge(core, person)
    opened = _open_with_passkey(core, client, person, "make agent-x")
    assert opened["message"]["instruction"] is True
    thread_id = opened["thread"]["id"]
    ref = _read(core, concierge, thread_id)[0]["instruction_ref"]
    assert ref == f"concierge:{thread_id}#1"
    tool = _make_tool(core)
    assert run_tool(core, concierge, tool, {"name": "agent-x"}).is_error  # not its own right
    done = run_tool(core, concierge, tool, {"name": "agent-x", "mvd_instruction": ref})
    assert not done.is_error
    assert core.identities.by_name("agent-x") is not None
    with core.store.reading() as conn:
        actor, _target = conn.execute(
            "SELECT actor, target FROM audit_log WHERE action = 'core.principal.manage'"
            " AND outcome = 'ok' ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    assert actor == f"{concierge.actor} instruction={ref} on behalf of person:maintainer"


def test_a_token_message_is_not_an_instruction(core: Core, client: TestClient) -> None:
    person = _person(core)
    concierge = _concierge(core, person)
    token = core.identities.issue_token(person.id, "api")[1]
    opened = client.post(
        "/api/concierge/threads",
        json={"text": "make agent-x"},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert opened["message"]["instruction"] is False
    thread_id = opened["thread"]["id"]
    assert "instruction_ref" not in _read(core, concierge, thread_id)[0]
    refused = run_tool(
        core,
        concierge,
        _make_tool(core),
        {"name": "agent-x", "mvd_instruction": f"concierge:{thread_id}#1"},
    )
    assert refused.is_error
    assert core.identities.by_name("agent-x") is None


def test_a_session_without_a_passkey_gives_no_instruction(core: Core, client: TestClient) -> None:
    person = _person(core)
    token_id, _ = core.identities.issue_token(person.id, "link")
    sid, _, _ = core.sessions.start(token_id)
    client.cookies.set(COOKIE, sid)
    opened = client.post("/api/concierge/threads", json={"text": "hi"}, headers=ORIGIN).json()
    assert opened["message"]["instruction"] is False


def test_an_instruction_ends_with_a_newer_message_or_a_closed_thread(
    core: Core, client: TestClient
) -> None:
    person = _person(core)
    concierge = _concierge(core, person)
    opened = _open_with_passkey(core, client, person, "make agent-x")
    thread_id = opened["thread"]["id"]
    ref = f"concierge:{thread_id}#1"
    tool = _make_tool(core)
    # The Concierge's own reply leaves it standing.
    replied = run_tool(
        core, concierge, tools_of(core)["concierge_reply"], {"thread": thread_id, "text": "ok"}
    )
    assert not replied.is_error
    assert not run_tool(core, concierge, tool, {"name": "a-1", "mvd_instruction": ref}).is_error
    # A newer message of the person replaces it.
    newer = client.post(
        f"/api/concierge/threads/{thread_id}/messages", json={"text": "stop"}, headers=ORIGIN
    )
    assert newer.json()["message"]["instruction"] is True
    assert run_tool(core, concierge, tool, {"name": "a-2", "mvd_instruction": ref}).is_error
    ref2 = f"concierge:{thread_id}#3"
    assert not run_tool(core, concierge, tool, {"name": "a-3", "mvd_instruction": ref2}).is_error
    client.post(f"/api/concierge/threads/{thread_id}/close", headers=ORIGIN)
    assert run_tool(core, concierge, tool, {"name": "a-4", "mvd_instruction": ref2}).is_error


def test_an_old_instruction_counts_no_more(core: Core, client: TestClient) -> None:
    person = _person(core)
    concierge = _concierge(core, person)
    thread_id = _open_with_passkey(core, client, person, "make agent-x")["thread"]["id"]
    old = (datetime.now(UTC) - timedelta(hours=25)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE concierge_message SET created_at = ? WHERE thread = ?", (old, thread_id)
        )
    refused = run_tool(
        core,
        concierge,
        _make_tool(core),
        {"name": "agent-x", "mvd_instruction": f"concierge:{thread_id}#1"},
    )
    assert refused.is_error


def test_only_the_concierge_role_carries_out_an_instruction(core: Core, client: TestClient) -> None:
    person = _person(core)
    _concierge(core, person)
    thread_id = _open_with_passkey(core, client, person, "make agent-x")["thread"]["id"]
    other = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(other, by=person, pattern=THREAD_READ)
    refused = run_tool(
        core,
        other,
        _make_tool(core),
        {"name": "agent-x", "mvd_instruction": f"concierge:{thread_id}#1"},
    )
    assert refused.is_error
    for ref in ("concierge:th_0#1", f"concierge:{thread_id}#0", f"x:{thread_id}#1"):
        assert run_tool(
            core, other, _make_tool(core), {"name": "agent-x", "mvd_instruction": ref}
        ).is_error
