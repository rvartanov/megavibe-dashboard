"""Overseeing conversations (ADR 0021). Synthetic principals and texts only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from older import as_before

from mvd.app import build_core, create_app
from mvd.communication.conversations import CREATE, MANAGE, OVERSEE, READ, WRITE
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal

MVD = "https://mvd.example.test"
API = "/api/communication"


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
    for action in ("core.grant.manage", "core.role.manage", MANAGE, OVERSEE):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def add(core: Core, by: Principal, name: str, *rights: str, **more: Any) -> tuple[Principal, Any]:
    who = core.identities.add(name, more.pop("kind", Kind.AGENT))
    for right in rights:
        core.permissions.grant(who, by=by, pattern=right, **more)
    token = core.identities.issue_token(who.id, "t")[1]
    return who, {"Authorization": f"Bearer {token}"}


def start(client: TestClient, headers: Any, title: str, **more: Any) -> dict[str, Any]:
    made = client.post(f"{API}/conversations", json={"title": title, **more}, headers=headers)
    assert made.status_code == 201, made.text
    found: dict[str, Any] = made.json()["conversation"]
    return found


def titles(client: TestClient, headers: Any) -> set[str]:
    answer = client.get(f"{API}/conversations", headers=headers).json()
    rows = answer["conversations"] if isinstance(answer, dict) else answer
    return {c["title"] for c in rows}


def overseers(conversation: dict[str, Any]) -> list[str]:
    return [m["name"] for m in conversation["members"] if m.get("oversees")]


def test_a_new_conversation_has_its_overseer_from_the_start(
    core: Core, client: TestClient, admin: Principal
) -> None:
    keeper, keeps = add(core, admin, "keeper", READ, WRITE, OVERSEE)
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    made = start(client, asks, "exports")
    assert overseers(made) == ["keeper"]
    path = f"{API}/conversations/{made['id']}/messages"
    said = client.post(path, json={"text": "@keeper where are they?"}, headers=asks)
    assert said.json()["message"]["mentions"] == [keeper.id]
    assert titles(client, keeps) == {"exports"}
    assert client.post(path, json={"text": "there"}, headers=keeps).status_code == 201


def test_an_older_conversation_shows_the_overseer_before_it_is_read(
    core: Core, client: TestClient, admin: Principal
) -> None:
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    made = start(client, asks, "older")
    keeper, keeps = add(core, admin, "keeper", READ, OVERSEE)
    # Also straight by its id, without looking at the list first.
    read = client.get(f"{API}/conversations/{made['id']}", headers=keeps)
    assert read.status_code == 200, read.text
    assert overseers(read.json()["conversation"]) == ["keeper"]
    joins = [e for e in core.audit.entries() if e.action == OVERSEE]
    assert [(e.actor, e.outcome) for e in joins] == [(keeper.actor, "ok")]
    client.get(f"{API}/conversations", headers=keeps)
    assert len([e for e in core.audit.entries() if e.action == OVERSEE]) == 1


def test_a_private_conversation_stays_between_two(
    core: Core, client: TestClient, admin: Principal
) -> None:
    _, keeps = add(core, admin, "keeper", READ, OVERSEE)
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    add(core, admin, "agent-b", READ)
    made = start(client, asks, "between us", members=["agent-b"], private=True)
    assert overseers(made) == []
    assert titles(client, keeps) == set()
    path = f"{API}/conversations/{made['id']}"
    assert client.get(path, headers=keeps).status_code == 404


def test_only_the_spaces_of_the_grant(core: Core, client: TestClient, admin: Principal) -> None:
    keeper, keeps = add(core, admin, "keeper", READ)
    core.permissions.grant(keeper, by=admin, pattern=OVERSEE, scope="conversation:work")
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    assert overseers(start(client, asks, "in", space="work")) == ["keeper"]
    out = start(client, asks, "out", space="home")
    assert overseers(out) == []
    assert titles(client, keeps) == {"in"}
    assert client.get(f"{API}/conversations/{out['id']}", headers=keeps).status_code == 404


def test_the_membership_ends_with_the_right(
    core: Core, client: TestClient, admin: Principal
) -> None:
    keeper, keeps = add(core, admin, "keeper", READ, WRITE)
    right = core.permissions.grant(keeper, by=admin, pattern=OVERSEE)
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE, MANAGE)
    path = f"{API}/conversations/{start(client, asks, 'work')['id']}"
    assert client.get(path, headers=keeps).status_code == 200
    assert core.permissions.revoke(right.id, by=admin)
    assert titles(client, keeps) == set()
    assert client.get(path, headers=keeps).status_code == 404
    said = client.post(f"{path}/messages", json={"text": "still here"}, headers=keeps)
    assert said.status_code == 404
    # Nothing for it waits unseen: it is refused as for anyone who is not a member.
    lost = client.post(f"{path}/messages", json={"text": "@keeper hello?"}, headers=asks)
    assert lost.status_code >= 400
    assert "keeper" in lost.text
    task = {"text": "do this", "kind": "task", "assignee": "keeper"}
    assert client.post(f"{path}/messages", json=task, headers=asks).status_code >= 400
    # Added by a member it is one like the others, also without the right.
    added = client.post(f"{path}/members", json={"member": "keeper"}, headers=asks)
    assert added.status_code in (200, 201), added.text
    read = client.get(path, headers=keeps)
    assert read.status_code == 200
    assert overseers(read.json()["conversation"]) == []


def test_who_only_oversees_adds_nobody(core: Core, client: TestClient, admin: Principal) -> None:
    _, keeps = add(core, admin, "keeper", READ, MANAGE, OVERSEE)
    add(core, admin, "friend", READ)
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    path = f"{API}/conversations/{start(client, asks, 'work')['id']}"
    for name in ("keeper", "friend"):
        answer = client.post(f"{path}/members", json={"member": name}, headers=keeps)
        assert answer.status_code >= 400
    assert overseers(client.get(path, headers=asks).json()["conversation"]) == ["keeper"]


def test_the_right_of_a_role_counts_and_ends_with_it(
    core: Core, client: TestClient, admin: Principal
) -> None:
    keeper, own = add(core, admin, "keeper", READ)
    role = core.roles.create_role("director", by=admin)
    for right in (READ, OVERSEE):
        core.permissions.grant_holder(role.holder, by=admin, pattern=right)
    given = core.roles.assign(role.id, by=admin, principal=keeper)
    token = core.identities.issue_token(keeper.id, "r", assignment=given.id)[1]
    as_role = {"Authorization": f"Bearer {token}"}
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    assert overseers(start(client, asks, "work")) == ["keeper"]
    assert titles(client, as_role) == {"work"}
    # The role adds up with what it is itself, so its own key counts it as well.
    assert titles(client, own) == {"work"}
    # A role from before that counts only for the key of that role.
    as_before(core.store)
    assert titles(client, as_role) == {"work"}
    assert titles(client, own) == set()


def test_the_strictest_of_two_roles_counts(
    core: Core, client: TestClient, admin: Principal
) -> None:
    keeper, _ = add(core, admin, "keeper")
    for name, mode in (("fast", "free"), ("slow", "approve")):
        role = core.roles.create_role(name, by=admin)
        core.permissions.grant_holder(role.holder, by=admin, pattern=OVERSEE, mode=mode)
        core.roles.assign(role.id, by=admin, principal=keeper)
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    assert overseers(start(client, asks, "work")) == []


def test_a_wildcard_or_a_person_or_a_waiting_right_does_not_oversee(
    core: Core, client: TestClient, admin: Principal
) -> None:
    add(core, admin, "wide", "communication.*")
    core.permissions.grant(
        core.identities.add("waits", Kind.AGENT), by=admin, pattern=OVERSEE, mode="approve"
    )
    role = core.roles.create_role("slow", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=OVERSEE, mode="approve")
    core.roles.assign(role.id, by=admin, principal=core.identities.add("slow-a", Kind.AGENT))
    _, asks = add(core, admin, "agent-a", READ, WRITE, CREATE)
    # The administrator holds the right as well, and is a person.
    assert overseers(start(client, asks, "work")) == []
