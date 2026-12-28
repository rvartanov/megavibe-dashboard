"""Who has the new value of a vault item (ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_security_places import (
    API,
    ITEM,
    LIST,
    NEW,
    READ,
    WRITE,
    agent,
    client,
    core,
    move,
    mover,
    person,
    read,
    settings,
    vault,
)

from mvd.core.context import Core
from mvd.security.places import Places
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures

SEES = "core.principal.read"


def uses(client: TestClient, auth: dict[str, str], **ref: str) -> Any:
    body = {"items": [{**ITEM, **ref}], "replaced": True}
    answer = client.post(f"{API}/secrets/uses", json=body, headers=auth)
    assert answer.status_code == 200
    return answer.json()["items"][0]


def has_new(found: Any) -> dict[str, bool]:
    return {u["name"]: u["new"] for u in found["used"]}


def write(client: TestClient, auth: dict[str, str], value: str) -> None:
    body = {**ITEM, "secret": value}
    assert client.put(f"{API}/secrets", json=body, headers=auth).status_code == 200


@pytest.fixture
def two(core: Core, client: TestClient, vault: Vault) -> list[dict[str, str]]:
    found = [agent(core, n, (READ, None)) for n in ("agent-a", "agent-ab")]
    for one in found:
        assert read(client, one).status_code == 200
    return found


def test_who_has_read_the_new_value(
    core: Core, client: TestClient, two: list[dict[str, str]]
) -> None:
    writer = agent(core, "writer", (WRITE, None), (LIST, None), (SEES, None))
    before = uses(client, writer)
    assert before["replaced"] is None
    assert all("new" not in u for u in before["used"])
    write(client, writer, "fresh")
    after = uses(client, writer)
    assert after["replaced"]
    assert has_new(after) == {"agent-a": False, "agent-ab": False}
    # Within the same hour, and by the whole name.
    assert read(client, two[1]).json()["value"] == "fresh"
    assert has_new(uses(client, writer)) == {"agent-a": False, "agent-ab": True}
    write(client, writer, "again")
    assert has_new(uses(client, writer)) == {"agent-a": False, "agent-ab": False}


def test_since_when_the_value_is_there(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch, two: list[dict[str, str]]
) -> None:
    writer = agent(core, "writer", (WRITE, None), (LIST, None))
    before = uses(client, writer)
    assert (before["exact"], before["old"]) == (False, False)
    write(client, writer, "fresh")
    after = uses(client, writer)
    assert after["since"] == after["replaced"]
    assert (after["exact"], after["old"]) == (True, False)
    monkeypatch.setattr("mvd.security.removing.OLD_DAYS", 0)
    assert uses(client, writer)["old"] is True
    body = {"items": [ITEM]}
    plain = client.post(f"{API}/secrets/uses", json=body, headers=writer).json()["items"][0]
    assert "since" not in plain


def test_no_age_when_an_item_moved_meanwhile(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch, two: list[dict[str, str]]
) -> None:
    writer = agent(core, "writer", (WRITE, None), (LIST, None))
    counts = iter(range(100))
    monkeypatch.setattr(Places, "moves", lambda _self: (next(counts), set()))
    assert "since" not in uses(client, writer)


def test_the_notes_are_not_the_value(
    core: Core, client: TestClient, vault: Vault, two: list[dict[str, str]]
) -> None:
    vault.describe(ITEM["folder"], ITEM["name"], {}, "a note")
    writer = agent(core, "writer", (WRITE, None), (LIST, None), (SEES, None))
    write(client, writer, "fresh")
    assert client.post(f"{API}/secrets/notes", json=ITEM, headers=two[0]).status_code == 200
    assert has_new(uses(client, writer))["agent-a"] is False


def test_an_item_that_moves_keeps_who_has_it(
    core: Core, client: TestClient, two: list[dict[str, str]]
) -> None:
    writer = agent(core, "writer", (WRITE, None), (LIST, None), (SEES, None))
    write(client, writer, "fresh")
    read(client, two[0])
    assert move(client, mover(core)).status_code == 200
    assert has_new(uses(client, writer, **NEW)) == {"agent-a": True, "agent-ab": False}
    read(client, two[1])  # at its old address
    assert has_new(uses(client, writer, **NEW)) == {"agent-a": True, "agent-ab": True}


def test_a_restored_value_is_a_new_one_to_read(
    core: Core, client: TestClient, vault: Vault, two: list[dict[str, str]]
) -> None:
    auth = person(core, client, READ, WRITE, LIST, SEES)
    write(client, auth, "fresh")
    read(client, two[0])
    assert has_new(uses(client, auth))["agent-a"] is True
    one = vault.versions(ITEM["folder"], ITEM["name"])[0].id
    answer = client.post(f"{API}/secrets/versions/restore", json={**ITEM, "id": one}, headers=auth)
    assert answer.status_code == 200
    assert has_new(uses(client, auth))["agent-a"] is False


def test_it_tells_no_more_than_the_list_did(
    core: Core, client: TestClient, two: list[dict[str, str]]
) -> None:
    writer = agent(core, "writer", (WRITE, None), (LIST, None))
    write(client, writer, "fresh")
    assert [u["name"] for u in uses(client, writer)["used"]] == [None, None]
    blind = agent(core, "blind")
    body = {"items": [ITEM], "replaced": True}
    assert client.post(f"{API}/secrets/uses", json=body, headers=blind).json()["items"] == []
