"""Everybody can always talk with everybody (ADR 0028 decision 14): without a right, by
invitation, and never more than that. Synthetic principals and texts only."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_communication import (  # noqa: F401 (fixtures)
    API,
    _auth,
    _post,
    _someone,
    _start,
    _tool,
    admin,
    client,
    core,
)

from mvd.communication import conversations
from mvd.communication.conversations import (
    CREATE,
    INVITE,
    LEAVE,
    MANAGE,
    READ,
    TASK_ASSIGN,
    TASK_STATUS,
    WRITE,
    ConversationError,
)
from mvd.core import may, rights_list
from mvd.core.actions import Action, Risk
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import GrantError, Mode
from mvd.core.roles import RoleError

TALKS = {READ, CREATE, WRITE, INVITE, LEAVE, TASK_STATUS}


def _get(client: TestClient, token: str, path: str) -> Any:  # noqa: F811
    return client.get(f"{API}/{path}", headers=_auth(token))


def test_two_without_any_right_talk(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    _, b_token = _someone(core, admin, "agent-b", (), kind=Kind.PERSON)
    _, c_token = _someone(core, admin, "agent-c", ())
    assert set(core.permissions.allowed_actions(a)) == TALKS
    talk = _start(client, a_token, members=["agent-b"])
    _post(client, b_token, talk["id"], "hello")
    path = f"conversations/{talk['id']}"
    # Who is not in it does not even learn that it is there.
    assert _get(client, c_token, path).status_code == 404
    assert _get(client, c_token, "conversations").json()["conversations"] == []
    invited = {"member": "agent-c"}
    done = client.post(f"{API}/{path}/members", json=invited, headers=_auth(b_token))
    assert done.status_code == 201, done.text
    assert [m["text"] for m in _get(client, c_token, path).json()["messages"]] == ["hello"]


def test_talking_gives_nothing_else(core: Core, admin: Principal, client: TestClient) -> None:  # noqa: F811
    _, a_token = _someone(core, admin, "agent-a", ())
    b, b_token = _someone(core, admin, "agent-b", ())
    talk = _start(client, a_token, members=["agent-b"])
    path = f"{API}/conversations/{talk['id']}/messages"
    task = {"text": "do this", "kind": "task", "assignee": b.id}
    assert client.post(path, json=task, headers=_auth(a_token)).status_code == 403
    assert _get(client, b_token, "conversations").status_code == 200
    # What everybody may do is nobody's to give: only who really has it hands it on.
    assert core.permissions.answers(b)(READ, None).because == ()


def test_who_is_paused_a_machine_or_limited_does_not_talk(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, a_token = _someone(core, admin, "agent-a", ())
    machine, _ = _someone(core, admin, "machine.server-a", ())
    assert core.permissions.allowed_actions(machine) == []
    refused = client.post(
        f"{API}/conversations",
        json={"title": "x", "members": ["machine.server-a"]},
        headers=_auth(a_token),
    )
    assert (refused.status_code, "machine" in refused.text) == (400, True)
    only = Restriction(("docs.page.read",))
    limited = core.identities.issue_token(a.id, "limited", 1, only)[1]
    assert _get(client, limited, "conversations").status_code == 403
    reads = core.identities.issue_token(a.id, "reads", 1, Restriction((READ,)))[1]
    assert _get(client, reads, "conversations").status_code == 200
    start = client.post(f"{API}/conversations", json={"title": "x"}, headers=_auth(reads))
    assert start.status_code == 403
    core.identities.set_active(a.id, False)
    paused = core.identities.get(a.id)
    assert paused is not None
    assert core.permissions.allowed_actions(paused) == []


def test_a_right_that_asks_first_still_asks_first(core: Core, admin: Principal) -> None:  # noqa: F811
    a, _ = _someone(core, admin, "agent-a", ())
    core.permissions.grant(a, by=admin, pattern=WRITE, scope="conversation:ops", mode=Mode.APPROVE)
    assert core.permissions.mode(a, WRITE, "conversation:ops") is Mode.APPROVE
    assert core.permissions.mode(a, WRITE, "conversation:general") is Mode.FREE


@pytest.mark.parametrize("pattern", [CREATE, WRITE, INVITE, LEAVE, TASK_STATUS])
def test_ending_a_strict_role_does_not_set_talking_free(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    pattern: str,
) -> None:
    a, _ = _someone(core, admin, "agent-a", ())
    machine, _ = _someone(core, admin, "machine.server-a", ())
    manager, _ = _someone(core, admin, "person-b", (), kind=Kind.PERSON)
    core.permissions.grant(manager, by=admin, pattern="core.role.manage", bootstrap=True)
    role = core.roles.create_role("asks-to-talk", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=pattern, mode=Mode.APPROVE)
    given = core.roles.assign(role.id, by=admin, principal=a)
    assert core.permissions.mode(a, pattern) is Mode.APPROVE
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.end_assignment(given.id, by=manager)
    with pytest.raises(RoleError, match="do not hold freely"):
        core.roles.set_role_active(role.id, False, by=manager)
    # A machine does not talk without a right, so nothing is held back there.
    other = core.roles.assign(role.id, by=admin, principal=machine)
    assert core.roles.end_assignment(other.id, by=manager)
    # Nor does it stop by itself: talking would be free from that moment.
    soon = datetime.now(UTC) + timedelta(days=5)
    b, _ = _someone(core, admin, "agent-b", ())
    with pytest.raises(GrantError, match="freer right"):
        core.roles.assign(role.id, by=admin, principal=b, ends_at=soon)
    with pytest.raises(GrantError, match="freer right"):
        core.roles.connect(role.id, "agent-c", by=admin, days=9, role_ends_at=soon)
    with pytest.raises(GrantError, match="freer right"):
        core.roles.connect(role.id, "agent-c", by=admin, days=9, role_unused_days=7)
    assert core.identities.by_name("agent-c") is None
    with pytest.raises(GrantError, match="freer right"):
        core.permissions.grant(
            b, by=admin, pattern=pattern, mode=Mode.APPROVE, ends_at=soon.isoformat()
        )
    assert core.permissions.mode(b, pattern) is Mode.FREE
    # Whoever has it freely decides.
    core.permissions.grant(manager, by=admin, pattern=pattern)
    assert core.roles.end_assignment(given.id, by=manager)
    assert core.permissions.mode(a, pattern) is Mode.FREE


def test_whoever_is_in_it_can_leave(core: Core, admin: Principal, client: TestClient) -> None:  # noqa: F811
    _, a_token = _someone(core, admin, "agent-a", (READ, WRITE, CREATE, TASK_ASSIGN))
    b, b_token = _someone(core, admin, "agent-b", ())
    talk = _start(client, a_token, members=["agent-b"])
    mine = f"{API}/conversations/{talk['id']}/members/me"
    task = _post(client, a_token, talk["id"], "do this", kind="task", assignee=b.id)
    waits = client.delete(mine, headers=_auth(b_token))
    assert (waits.status_code, "waits for you" in waits.text) == (400, True)
    status = f"{API}/messages/{task['id']}/status"
    done = client.post(status, json={"status": "refused"}, headers=_auth(b_token))
    assert done.status_code == 200, done.text
    assert _tool(core, b, "hub_leave", {"conversation": talk["id"]}) == {"ok": True}
    assert _get(client, b_token, f"conversations/{talk['id']}").status_code == 404
    assert client.delete(mine, headers=_auth(b_token)).status_code == 404
    [last] = [e for e in core.audit.entries() if e.action == LEAVE and e.outcome == "ok"]
    assert (last.actor, last.outcome) == (b.actor, "ok")
    again = client.post(
        f"{API}/conversations/{talk['id']}/members",
        json={"member": "agent-b"},
        headers=_auth(a_token),
    )
    assert again.status_code == 201


def test_starting_and_inviting_have_a_limit(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conversations, "PER_MINUTE", 3)
    _, a_token = _someone(core, admin, "agent-a", ())
    for name in ("agent-b", "agent-c"):
        _someone(core, admin, name, ())
    # Two at once is one time.
    talk = _start(client, a_token, members=["agent-b", "agent-c"])
    _start(client, a_token)
    _start(client, a_token)
    more = client.post(f"{API}/conversations", json={"title": "x"}, headers=_auth(a_token))
    assert more.status_code == 429
    invite = client.post(
        f"{API}/conversations/{talk['id']}/members",
        json={"member": "admin"},
        headers=_auth(a_token),
    )
    assert invite.status_code == 429


def test_leaving_what_you_started_does_not_start_the_count_again(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conversations, "PER_MINUTE", 2)
    _, token = _someone(core, admin, "agent-a", ())
    for _ in range(2):
        talk = _start(client, token)
        gone = client.delete(f"{API}/conversations/{talk['id']}/members/me", headers=_auth(token))
        assert gone.status_code == 204
    more = client.post(f"{API}/conversations", json={"title": "x"}, headers=_auth(token))
    assert more.status_code == 429


def test_who_is_invited_and_leaves_again_still_counts(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conversations, "PER_MINUTE", 3)
    _, a_token = _someone(core, admin, "agent-a", ())
    _, b_token = _someone(core, admin, "agent-b", ())
    where = f"{API}/conversations/{_start(client, a_token)['id']}/members"
    for status in (201, 201, 429):
        invited = client.post(where, json={"member": "agent-b"}, headers=_auth(a_token))
        assert invited.status_code == status, invited.text
        if status == 201:
            assert client.delete(f"{where}/me", headers=_auth(b_token)).status_code == 204
    # Leaving counts for who invited, not for who left.
    _start(client, b_token)


def test_sending_files_takes_a_right(core: Core, admin: Principal, client: TestClient) -> None:  # noqa: F811
    """Also for who may store files for something else, such as tasks."""
    a, token = _someone(core, admin, "agent-a", ("tasks.task.create",))
    talk = _start(client, token)
    assert core.files.may_start(a)
    where = f"{API}/conversations/{talk['id']}/messages"
    sent = client.post(where, json={"text": "x", "files": ["f_" + "0" * 24]}, headers=_auth(token))
    assert (sent.status_code, sent.json()["detail"]["code"]) == (403, "needs_right")
    _post(client, token, talk["id"], "without one")


def test_a_key_that_only_reads_leaves_nothing(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    a, token = _someone(core, admin, "agent-a", ())
    talk = _start(client, token)
    reads = core.identities.issue_token(a.id, "reads", 1, Restriction((READ,)))[1]
    where = f"{API}/conversations/{talk['id']}/members/me"
    assert client.delete(where, headers=_auth(reads)).status_code == 403
    assert client.delete(where, headers=_auth(token)).status_code == 204


def test_removing_a_file_of_another_is_not_for_everybody(core: Core, admin: Principal) -> None:  # noqa: F811
    a, _ = _someone(core, admin, "agent-a", ())
    assert not core.permissions.allowed(a, MANAGE)
    assert core.permissions.allowed(a, INVITE)


def test_an_action_for_everybody_is_never_a_risk() -> None:
    with pytest.raises(ValueError, match="not everybody"):
        Action("x.y.z", Risk.RISKY, "l", everyone=True)
    with pytest.raises(ValueError, match="not everybody"):
        Action("x.y.z", Risk.WRITE, "l", person_decides=True, everyone=True)


def test_the_pages_say_that_everybody_may(core: Core, admin: Principal) -> None:  # noqa: F811
    a, _ = _someone(core, admin, "agent-a", ())
    [way] = may.overview(core, a)["may"]
    [line] = way["lines"]
    assert (line["part"], line["level"], line["everyone"], line["through"]) == (
        "conversations",
        "look",
        True,
        [],
    )
    # A role does not give it, and there is no package of only this.
    role = core.roles.create_role("does-nothing", by=admin)
    assert may.of_role(core, role)["lines"] == []
    offered = core.permissions.packages()
    assert "package:conversations.look" not in offered
    assert not TALKS & set(offered["package:conversations.work"].actions)


def test_the_list_knows_a_key_for_one_space(core: Core, admin: Principal) -> None:  # noqa: F811
    who = core.identities.add("agent-a", Kind.AGENT)
    only = replace(who, restriction=Restriction(("communication.*",), "conversation:ops"))
    found = rights_list.of(core.permissions, core.actions, only)
    assert found[READ] == {"conversation:ops": "free"}
    assert rights_list.of(core.permissions, core.actions, who)[READ] == {"": "free"}


def test_the_page_of_a_role_says_only_what_the_role_gives(core: Core, admin: Principal) -> None:  # noqa: F811
    role = core.roles.create_role("leads", by=admin)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="conversation-lead")
    core.permissions.grant_holder(role.holder, by=admin, role="conversation-lead")
    [line] = may.of_role(core, role)["lines"]
    # Inviting is for everybody now: that takes the level from no role that had it.
    assert (line["part"], line["level"], line["everyone"]) == ("conversations", "work", False)
    assert "communication.member.invite" not in {a["name"] for a in line["actions"]}
    empty = core.roles.create_role("empty", by=admin)
    assert may.of_role(core, empty)["lines"] == []


def test_the_comparison_knows_that_this_was_chosen() -> None:
    def said(rights: dict[str, Any], everyone: list[str]) -> dict[str, Any]:
        way = {"name": "agent-a", "way": "key", "rights": rights}
        return {
            "format": rights_list.FORMAT,
            "migrated": False,
            "rules": "r",
            "actions": [WRITE, "docs.page.write"],
            "everyone": everyone,
            "ways": {"token:t": way},
            "asleep": {rights_list.PEOPLE: {}},
        }

    free = {"": "free"}
    before = said({}, [])
    after = said({WRITE: free, "docs.page.write": free}, [WRITE])
    found = {d.action: d.everyone for d in rights_list.differences(before, after)}
    assert found == {WRITE: True, "docs.page.write": False}
    # Not what somebody chose to hold back, nor the account of a machine.
    loosened = rights_list.differences(said({WRITE: {"": "approve"}}, []), after)
    assert not any(d.everyone for d in loosened)
    for said_ in (before, after):
        said_["ways"]["token:t"]["name"] = "machine.server-a"
    assert not any(d.everyone for d in rights_list.differences(before, after))
    # The next time it is no news any more, and somebody who gets more is.
    assert [d.everyone for d in rights_list.differences(said({}, [WRITE]), after)] == [False] * 2


def test_who_only_reads_along_does_not_leave(core: Core, admin: Principal) -> None:  # noqa: F811
    from mvd.communication import Service, through_right
    from mvd.communication.conversations import OVERSEE

    a, _ = _someone(core, admin, "agent-a", ())
    reader, _ = _someone(core, admin, "agent-r", ())
    core.permissions.grant(reader, by=admin, bootstrap=True, pattern=OVERSEE)
    assert through_right(core)(reader, "conversation:general", False) == OVERSEE
    service = Service(core, core.perform)
    talk = service.start(a, "Planning")
    with pytest.raises(ConversationError, match="with that right"):
        service.leave(reader, talk.id)
    service.add_member(a, talk.id, "agent-r")
    with pytest.raises(ConversationError, match="with that right"):
        service.leave(reader, talk.id)
    with pytest.raises(Forbidden):
        core.perform(reader, MANAGE, lambda: None)


def test_who_only_reads_along_writes_with_a_right_of_its_own(core: Core, admin: Principal) -> None:  # noqa: F811
    from mvd.communication import Service
    from mvd.communication.conversations import OVERSEE, NeedsRight
    from mvd.communication.requests import ASK

    a, _ = _someone(core, admin, "agent-a", ())
    reader, _ = _someone(core, admin, "agent-r", ())
    core.permissions.grant(reader, by=admin, bootstrap=True, pattern=OVERSEE)
    service = Service(core, core.perform)
    talk = service.start(a, "Planning")
    with pytest.raises(NeedsRight):
        service.post(reader, talk.id, "me too")
    # Asking a person for a yes is a message as well.
    core.permissions.grant(reader, by=admin, bootstrap=True, pattern=ASK)
    with pytest.raises(NeedsRight):
        service.ask(reader, talk.id, {"person": "admin"})
    core.permissions.grant(reader, by=admin, bootstrap=True, pattern=WRITE)
    assert service.post(reader, talk.id, "me too").text == "me too"


def test_a_key_for_managing_members_still_finds_inviting(core: Core, admin: Principal) -> None:  # noqa: F811
    from mvd.core.mcp import tools_of, visible

    a, _ = _someone(core, admin, "agent-a", (MANAGE,))

    def finds(*only: str) -> bool:
        who = replace(a, restriction=Restriction(only))
        return "hub_invite" in {t.name for t in visible(core, who, tools_of(core))}

    assert finds(MANAGE)
    assert finds(INVITE)
    assert not finds(READ)
