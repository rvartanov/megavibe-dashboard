"""What one agent reads and can read in the vault (#344). Synthetic vault fixture only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from test_security_places import (
    API,
    ITEM,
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

from mvd.core.context import Core
from mvd.security.places import Places
from mvd.security.readers import reader
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures

PEOPLE, ROLES = "core.principal.read", "core.role.read"
REMOVE, ERASE = "security.secret.remove", "security.secret.erase"


def who(core: Core, name: str) -> Any:
    found = core.identities.by_name(name)
    assert found is not None
    return found


def items(answer: Any) -> dict[str, tuple[bool, int]]:
    return {f"{i['folder']}/{i['name']}": (i["may"], i["reads"]) for i in answer["items"]}


def test_what_was_read_and_what_can_be(core: Core, client: TestClient, vault: Vault) -> None:
    vault.put(ITEM["folder"], "other", "x")
    vault.ensure_folder("closed")
    vault.put("closed", "far", "x")
    boss = person(core, client, LIST, PEOPLE, ROLES)
    program = agent(core, "agent-a", (READ, f"vault:{ITEM['folder']}"))
    url = f"{API}/readers/{who(core, 'agent-a').id}"
    before = items(client.get(url, headers=boss).json())
    assert before[f"{ITEM['folder']}/{ITEM['name']}"] == (True, 0)
    for _ in range(2):
        assert read(client, program).status_code == 200
    answer = client.get(url, headers=boss).json()
    found = items(answer)
    assert found[f"{ITEM['folder']}/{ITEM['name']}"] == (True, 2)
    assert found[f"{ITEM['folder']}/other"] == (True, 0)
    assert "closed/far" not in found
    assert answer["hidden"] == 0
    assert "secret" not in str(answer)


def test_a_right_that_ended_still_shows_what_was_read(
    core: Core, client: TestClient, vault: Vault
) -> None:
    boss = person(core, client, LIST, PEOPLE, ROLES)
    program = agent(core, "agent-a", (READ, None))
    assert read(client, program).status_code == 200
    target = who(core, "agent-a")
    for grant in core.permissions.grants(target):
        core.permissions.revoke(grant.id)
    found = items(client.get(f"{API}/readers/{target.id}", headers=boss).json())
    assert found == {f"{ITEM['folder']}/{ITEM['name']}": (False, 1)}
    # After thirty days it is no longer said.
    late = datetime.now(UTC) + timedelta(days=31)
    assert reader(core, who(core, "boss"), Places(core, vault), target, late)["items"] == []


def test_only_for_who_may_see_people_roles_and_the_item(
    core: Core, client: TestClient, vault: Vault
) -> None:
    program = agent(core, "agent-a", (READ, None))
    assert read(client, program).status_code == 200
    url = f"{API}/readers/{who(core, 'agent-a').id}"
    for name, rights in (("x-a", [(PEOPLE, None)]), ("x-b", [(ROLES, None)]), ("x-c", [])):
        assert client.get(url, headers=agent(core, name, *rights)).status_code == 403
    # May see the agent, but no name in the vault: a number, and nothing else.
    blind = agent(core, "x-d", (PEOPLE, None), (ROLES, None))
    assert client.get(url, headers=blind).json() == {"items": [], "hidden": 1, "days": 30}
    assert client.get(f"{API}/readers/p_none", headers=blind).status_code == 404


def test_a_new_item_at_the_address_of_an_erased_one_was_not_read(
    core: Core, client: TestClient, vault: Vault
) -> None:
    program = agent(core, "agent-a", (READ, None))
    assert read(client, program).status_code == 200
    boss = person(core, client, LIST, PEOPLE, ROLES, REMOVE, ERASE)
    item = client.post(f"{API}/secrets/remove", json=ITEM, headers=boss).json()["id"]
    assert client.delete(f"{API}/bin/{item}", headers=boss).json() == {"erased": True}
    vault.put(ITEM["folder"], ITEM["name"], "synthetic")
    answer = client.get(f"{API}/readers/{who(core, 'agent-a').id}", headers=boss).json()
    assert items(answer)[f"{ITEM['folder']}/{ITEM['name']}"] == (True, 0)
    assert answer["hidden"] == 1
