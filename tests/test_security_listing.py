"""The list that the Vault page opens on (ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_security_places import API, LIST, READ, agent, client, core, person, settings, vault

from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.security import listing
from mvd.security.actions import item_scope
from mvd.security.places import Places
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures


def listed(client: TestClient, auth: dict[str, str]) -> dict[str, dict[str, Any]]:
    answer = client.get(f"{API}/items", headers=auth)
    assert answer.status_code == 200, answer.text
    return {f"{one['folder']}/{one['name']}": one for one in answer.json()["items"]}


def test_every_item_with_its_details_and_never_a_value(
    core: Core, client: TestClient, vault: Vault
) -> None:
    auth = person(core, client, LIST)
    vault.put("demo", "mail", "the-value")
    facts = {"kind": "login", "user": "person-a", "about": "Invoices", "expires": "2030-01-31"}
    vault.describe("demo", "mail", facts, "kept apart")
    found = listed(client, auth)
    assert found["demo/mail"] == {
        **{"folder": "demo", "name": "mail", "address": "", "read": False},
        **facts,
    }
    assert {f for f in vault.folders() if vault.names(f)} >= {o["folder"] for o in found.values()}
    said = client.get(f"{API}/items", headers=auth).text
    assert "the-value" not in said
    assert "kept apart" not in said


def test_only_what_somebody_may_see_and_copy_only_where_they_may_read(
    core: Core, client: TestClient, vault: Vault
) -> None:
    for name in ("open", "seen", "hidden"):
        vault.put("demo", name, "x")
    marks = {name: vault.item_mark("demo", name) for name in ("open", "seen")}
    auth = person(core, client)
    boss = core.identities.by_name("boss")
    assert boss is not None
    for pattern, name in ((LIST, "open"), (LIST, "seen"), (READ, "open")):
        core.permissions.grant(
            boss, by=boss, bootstrap=True, pattern=pattern, scope=item_scope("demo", marks[name])
        )
    found = listed(client, auth)
    assert {name: one["read"] for name, one in found.items()} == {
        "demo/open": True,
        "demo/seen": False,
    }


def test_the_folder_of_mvd_itself_is_left_out(core: Core, client: TestClient, vault: Vault) -> None:
    auth = person(core, client, LIST)
    vault.ensure_folder("mvd")
    vault.put("mvd", "smtp", "x")
    assert not [name for name in listed(client, auth) if name.startswith("mvd/")]


def test_it_is_for_a_person_in_the_browser(core: Core, client: TestClient, vault: Vault) -> None:
    answer = client.get(f"{API}/items", headers=agent(core, "agent-a", (LIST, None)))
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "person_only"


def test_details_never_land_on_another_item(
    core: Core, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move between reading the names and the details: it looks again."""
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=LIST)
    places = Places(core, vault)
    counts = iter([1, 2, 2, 2])
    monkeypatch.setattr(places, "moves", lambda: (next(counts), set()))
    assert listing.items(core, boss, places)
    assert next(counts, None) is None
