"""A place for each vault item by role (ADR 0012, ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_security_places import (
    API,
    LIST,
    READ,
    agent,
    client,
    core,
    person,
    read,
    settings,
    vault,
)

from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.security.arranging import arrange
from mvd.security.places import Places
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures

MOVE = "security.secret.move"
ROLES, PEOPLE = "core.role.read", "core.principal.read"


@pytest.fixture
def boss(core: Core, client: TestClient, vault: Vault) -> dict[str, str]:
    vault.ensure_folder("tools/web")
    for item in ("one", "two", "three"):
        vault.put("tools/web", item, "x")
    return person(core, client, "*", READ, MOVE, "core.grant.manage")


def reader(core: Core, name: str, *roles: str) -> dict[str, str]:
    """An agent that fills these roles; each may read everything in ``tools``."""
    by = core.identities.by_name("boss")
    assert by is not None
    agent(core, name)
    token = ""
    who = core.identities.by_name(name)
    assert who is not None
    for one in roles:
        role = core.roles.role_by_name(one)
        if role is None:
            role = core.roles.create_role(one, by=by)
            core.permissions.grant_holder(role.holder, by=by, pattern=READ, scope="vault:tools")
        filled = core.roles.assign(role.id, by=by, principal=who)
        token = core.identities.issue_token(who.id, one, assignment=filled.id)[1]
    return {"Authorization": f"Bearer {token}"}


def reads(client: TestClient, auth: dict[str, str], *items: str) -> None:
    cookies = dict(client.cookies)
    client.cookies.clear()
    for item in items:
        assert read(client, auth, {"folder": "tools/web", "name": item}).status_code == 200
    client.cookies.update(cookies)


def groups(client: TestClient, auth: dict[str, str]) -> dict[Any, list[str]]:
    answer = client.get(f"{API}/arrange", headers=auth)
    assert answer.status_code == 200, answer.text
    return {
        g["to"] or tuple(g["readers"]): [
            i["name"] for i in g["items"] if i["folder"] == "tools/web"
        ]
        for g in answer.json()["groups"]
    }


def test_the_place_follows_the_roles_that_read_it(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    reads(client, reader(core, "agent-a", "web-team"), "one", "two")
    reads(client, reader(core, "agent-b", "mail"), "two")
    found = groups(client, boss)
    assert found["roles/web-team"] == ["one"]
    assert found["shared/tools/web"] == ["two"]
    assert found[()] == ["three"]


def test_a_reader_without_a_role_that_reaches_it_leaves_it_open(
    core: Core, client: TestClient, boss: dict[str, str]
) -> None:
    by = core.identities.by_name("boss")
    assert by is not None
    loose = agent(core, "agent-c", (READ, None))
    who = core.identities.by_name("agent-c")
    assert who is not None
    other = core.roles.create_role("elsewhere", by=by)
    core.roles.assign(other.id, by=by, principal=who)
    reads(client, loose, "one", "two")
    reads(client, reader(core, "agent-a", "web"), "two")
    found = groups(client, boss)
    assert found[("agent-c",)] == ["one"]
    assert found.get(("agent-a", "agent-c"), found.get(("agent-c", "agent-a"))) == ["two"]
    assert "roles/web" not in found


def test_what_was_read_long_ago_does_not_count(
    core: Core, client: TestClient, vault: Vault, boss: dict[str, str]
) -> None:
    reads(client, reader(core, "agent-a", "web"), "one")
    who = core.identities.by_name("boss")
    assert who is not None
    later = datetime.now(UTC) + timedelta(days=31)
    found = arrange(core, who, Places(core, vault), later)
    assert [g["to"] for g in found["groups"]] == [None]


def test_what_has_its_place_is_left_alone(
    core: Core, client: TestClient, vault: Vault, boss: dict[str, str]
) -> None:
    for folder in ("roles/web", "people/person-a"):
        vault.ensure_folder(folder)
    vault.put("roles/web", "one", "x")
    vault.put("people/person-a", "two", "x")
    vault.ensure_folder("mvd")
    vault.put("mvd", "three", "x")
    reads(client, reader(core, "agent-a", "web"), "one")
    answer = client.get(f"{API}/arrange", headers=boss).json()
    assert answer["arranged"] == 2
    (group,) = [g for g in answer["groups"] if g["to"]]
    # One of that name is there already.
    assert group["items"] == [
        {"folder": "tools/web", "name": "one", "to_name": "web-one", "roles": ["web"]}
    ]
    assert all(i["folder"] != "mvd" for g in answer["groups"] for i in g["items"])


def test_a_proposal_can_be_carried_out_and_is_gone(
    core: Core, client: TestClient, vault: Vault, boss: dict[str, str]
) -> None:
    auth = reader(core, "agent-a", "web")
    reads(client, auth, "one")
    assert (
        client.post(f"{API}/folders", json={"name": "roles/web"}, headers=boss).status_code == 201
    )
    body = {"folder": "tools/web", "name": "one", "to_folder": "roles/web", "to_name": "one"}
    done = client.post(f"{API}/secrets/move", json={**body, "keep_out": True}, headers=boss)
    assert done.json()["done"] is True
    assert "roles/web" not in groups(client, boss)
    reads(client, auth, "one")  # at its old address


def test_every_proposed_name_is_free(
    core: Core, client: TestClient, vault: Vault, boss: dict[str, str]
) -> None:
    auth = reader(core, "agent-a", "web")
    folders = [f"tools/{one}/api" for one in ("a", "b", "c")]
    for folder in folders:
        vault.ensure_folder(folder)
        vault.put(folder, "token", "x")
    cookies = dict(client.cookies)
    client.cookies.clear()
    for folder in folders:
        assert read(client, auth, {"folder": folder, "name": "token"}).status_code == 200
    client.cookies.update(cookies)

    def proposed() -> list[str]:
        found = client.get(f"{API}/arrange", headers=boss).json()["groups"]
        return [i["to_name"] for g in found if g["to"] == "roles/web" for i in g["items"]]

    assert proposed() == ["token", "api-token", "c-api-token"]
    # An old address is taken too.
    for folder in ("roles/web", "elsewhere"):
        vault.ensure_folder(folder)
    vault.put("roles/web", "token", "x")
    away = {"folder": "roles/web", "name": "token", "to_folder": "elsewhere"}
    assert client.post(f"{API}/secrets/move", json=away, headers=boss).json()["done"]
    assert proposed() == ["api-token", "b-api-token", "c-api-token"]


def test_an_item_that_was_moved_already_stays(
    core: Core, client: TestClient, vault: Vault, boss: dict[str, str]
) -> None:
    for folder in ("roles/web", "roles/mail"):
        vault.ensure_folder(folder)
    body = {"folder": "tools/web", "name": "one", "to_folder": "roles/web", "still_here": True}
    assert client.post(f"{API}/secrets/move", json=body, headers=boss).json()["done"]
    again = client.post(
        f"{API}/secrets/move", json={**body, "to_folder": "roles/mail"}, headers=boss
    )
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "moved_meanwhile"
    assert vault.names("roles/web") == ["one"]


def test_only_what_one_may_see_and_move(core: Core, client: TestClient, vault: Vault) -> None:
    vault.ensure_folder("tools/web")
    vault.put("tools/web", "one", "x")
    boss = core.identities.add("boss", Kind.PERSON)
    for pattern, scope in ((LIST, None), (MOVE, "vault:demo"), (ROLES, None)):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=pattern, scope=scope)
    auth = person(core, client)
    bearer = agent(core, "agent-a", (READ, None))
    reads(client, bearer, "one")
    cookies = dict(client.cookies)
    client.cookies.clear()
    read(client, bearer)
    client.cookies.update(cookies)
    found = client.get(f"{API}/arrange", headers=auth).json()["groups"]
    assert {i["folder"].split("/")[0] for g in found for i in g["items"]} == {"demo"}
    # Without the right to see who there is.
    assert found[0]["readers"] == [None]


def test_it_is_for_a_person_who_may_see_roles(core: Core, client: TestClient, vault: Vault) -> None:
    assert client.get(f"{API}/arrange", headers=person(core, client, LIST, MOVE)).status_code == 403
    client.cookies.clear()
    bearer = agent(core, "a", (LIST, None), (MOVE, None), (ROLES, None))
    answer = client.get(f"{API}/arrange", headers=bearer)
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "person_only"
    assert AuditChain(core.store).entries()[-1].outcome == "denied"
