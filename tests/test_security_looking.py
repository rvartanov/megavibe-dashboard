"""What to look at in the vault (ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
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

from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.security import web
from mvd.security.looking import OLD_DAYS, Ages, look
from mvd.security.places import Places
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures


def later(core: Core, vault: Vault, days: int, now: datetime | None = None) -> dict[str, list[str]]:
    """What a person who may see everything finds after so many days."""
    boss = core.identities.by_name("boss")
    assert boss is not None
    found = look(core, boss, Places(core, vault), (now or datetime.now(UTC)) + timedelta(days=days))
    return {f"{i['folder']}/{i['name']}": i["why"] for i in found["items"]}


def write(client: TestClient, auth: dict[str, str], value: str, **more: str) -> None:
    body = {**ITEM, **more, "secret": value}
    assert client.put(f"{API}/secrets", json=body, headers=auth).status_code == 200


def test_a_young_log_calls_nothing_old_or_unused(
    core: Core, client: TestClient, vault: Vault
) -> None:
    auth = person(core, client, LIST)
    answer = client.get(f"{API}/look", headers=auth).json()
    assert answer["items"] == []
    assert answer["days"] == 30
    assert answer["since"]


def test_old_and_unused_come_with_time(core: Core, client: TestClient, vault: Vault) -> None:
    auth = person(core, client, LIST, WRITE)
    write(client, auth, "x", name="mine")
    assert "demo/mine" not in later(core, vault, 29)
    assert later(core, vault, 31)["demo/mine"] == ["unused"]
    assert later(core, vault, OLD_DAYS + 1)["demo/mine"] == ["old", "unused"]


def test_what_people_use_is_never_unused(core: Core, client: TestClient, vault: Vault) -> None:
    person(core, client, LIST)
    for kind, why in (("login", ["old"]), ("key", ["old", "unused"]), ("note", None)):
        vault.describe("demo", "example-service", {"kind": kind})
        found = later(core, vault, OLD_DAYS + 1)
        assert found.get("demo/example-service") == why, kind


def test_a_read_by_a_program_counts_and_one_on_the_page_does_not(
    core: Core, client: TestClient, vault: Vault
) -> None:
    program = agent(core, "a", (READ, None))
    vault.put("demo", "other", "x")
    assert read(client, program).status_code == 200
    with core.store.transaction() as conn:
        conn.execute("UPDATE vault_read_hour SET hour = hour + 20 * 24")
    auth = person(core, client, LIST, READ)
    assert read(client, auth, {"folder": "demo", "name": "other"}).status_code == 200
    found = later(core, vault, 31)
    assert "demo/example-service" not in found
    assert found["demo/other"] == ["unused"]


@pytest.mark.parametrize(
    ("days", "why"), [(-1, ["expired"]), (0, ["soon"]), (30, ["soon"]), (31, None)]
)
def test_the_end_date(
    core: Core, client: TestClient, vault: Vault, days: int, why: list[str] | None
) -> None:
    person(core, client, LIST)
    now = datetime.now(UTC)  # one and the same, also when it is midnight in between
    vault.describe(**ITEM, changes={"expires": (now + timedelta(days=days)).date().isoformat()})
    assert later(core, vault, 0, now).get("demo/example-service") == why


def test_the_age_follows_writes_and_moves_and_not_details(
    core: Core, client: TestClient, vault: Vault
) -> None:
    core.audit.append("agent:a", READ, "vault:demo read", "ok")
    start = Ages(core).start
    mark = vault.item_mark(**ITEM)
    assert Ages(core).of("demo", mark) == (start, False)
    auth = person(core, client, LIST, WRITE)
    details = {**ITEM, "about": "x"}
    assert client.put(f"{API}/secrets/details", json=details, headers=auth).is_success
    assert Ages(core).of("demo", mark) == (start, False)
    write(client, auth, "one")
    when, exact = Ages(core).of("demo", mark)
    assert exact
    client.cookies.clear()
    assert move(client, mover(core)).status_code == 200
    new = vault.item_mark(**NEW)
    assert Ages(core).of(NEW["folder"], new) == (when, True)
    # What comes at the old place later is another item.
    assert Ages(core).of("demo", mark) == (start, False)


def test_a_write_recorded_for_the_folder_makes_no_item_older(core: Core, vault: Vault) -> None:
    mark = vault.item_mark(**ITEM)
    core.audit.append("agent:a", WRITE, "vault:demo write", "ok")
    entry = AuditChain(core.store).entries()[-1]
    assert Ages(core).of("demo", mark) == (entry.time, False)
    before = Ages(core).of("roles/concierge", mark)
    core.audit.append("agent:a", WRITE, "vault:roles/concierge write", "denied")
    assert Ages(core).of("roles/concierge", mark) == before


def test_nothing_is_known_from_before_the_vault_was_here(core: Core, vault: Vault) -> None:
    mark = vault.item_mark(**ITEM)
    core.audit.append("system:mvd", "made.up", "long before the vault", "ok")
    core.audit.append("agent:a", READ, "vault:demo read", "ok")
    used = AuditChain(core.store).entries()[-1].time
    assert Ages(core).of("demo", mark) == (used, False)
    core.audit.append("system:mvd", "security.token.manage", "vault import tokens=2", "ok")
    brought = AuditChain(core.store).entries()[-1].time
    assert Ages(core).of("demo", mark) == (brought, False)


def test_a_new_folder_changes_no_age(core: Core, client: TestClient, vault: Vault) -> None:
    write(client, person(core, client, WRITE), "one")
    mark = vault.item_mark(**ITEM)
    before = Ages(core).of("demo", mark)
    core.audit.append("agent:a", WRITE, "vault:demo folder create vault:demo/new", "ok")
    assert Ages(core).of("demo", mark) == before


def test_a_restored_value_is_older_than_the_one_it_replaced(
    core: Core, client: TestClient, vault: Vault
) -> None:
    auth = person(core, client, LIST, READ, WRITE)
    for value in ("one", "two"):
        write(client, auth, value)
    mark = vault.item_mark(**ITEM)
    when, _ = Ages(core).of("demo", mark)
    one = vault.versions(ITEM["folder"], ITEM["name"])[0].id
    answer = client.post(f"{API}/secrets/versions/restore", json={**ITEM, "id": one}, headers=auth)
    assert answer.status_code == 200
    assert Ages(core).of("demo", mark) == (when, False)


def test_an_item_that_moves_meanwhile_is_looked_at_again(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(client, person(core, client, LIST, WRITE), "one")
    client.cookies.clear()
    bearer, real, rounds = mover(core), Places.items, []

    def items(self: Places, who: Any, folder: str) -> list[str]:
        found = real(self, who, folder)
        if folder == "demo":
            rounds.append(found)
            if len(rounds) == 1:
                assert move(client, bearer).status_code == 200
        return found

    monkeypatch.setattr(Places, "items", items)
    found = later(core, vault, OLD_DAYS + 1)
    assert "demo/example-service" not in found
    assert found["roles/concierge/service"] == ["old", "unused"]
    assert len(rounds) > 1


def test_only_what_one_may_see_and_never_the_folder_of_mvd(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.ensure_folder("mvd")
    for folder in ("mvd", "roles/concierge"):
        vault.put(folder, "x", "same")
        vault.describe(folder, "x", {"expires": "2020-01-01"})
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=LIST, scope="vault:demo")
    auth = person(core, client)
    assert client.get(f"{API}/look", headers=auth).json()["items"] == []
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=LIST)
    (one,) = client.get(f"{API}/look", headers=auth).json()["items"]
    assert one["folder"] == "roles/concierge"


def test_damaged_details_leave_the_rest(core: Core, client: TestClient, vault: Vault) -> None:
    vault.put("demo", "other", "x")
    for name in ("other", ITEM["name"]):
        vault.describe("demo", name, {"expires": "2020-01-01"})
    conn = sqlite3.connect(vault.path)
    with conn:
        conn.execute("UPDATE details SET facts = x'00' WHERE rowid = 1")
    conn.close()
    person(core, client, LIST)
    assert list(later(core, vault, 0)) == ["demo/example-service"]


# -- the same value -------------------------------------------------------------------------------


def same(client: TestClient, auth: dict[str, str]) -> Any:
    return client.post(f"{API}/look/same", headers=auth)


def test_the_same_value_only_of_what_one_may_read(
    core: Core, client: TestClient, vault: Vault
) -> None:
    for folder, name in (("demo", "one"), ("demo", "two"), ("roles/concierge", "three")):
        vault.put(folder, name, "made-up-value")
    for name in ("empty", "empty-too"):
        vault.put("demo", name, "")
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=LIST)
    auth = person(core, client)
    assert same(client, auth).json() == {"groups": [], "compared": 0}
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=READ, scope="vault:demo")
    answer = same(client, auth)
    assert [[i["name"] for i in group] for group in answer.json()["groups"]] == [["one", "two"]]
    assert "made-up-value" not in answer.text
    last = AuditChain(core.store).entries()[-1]
    assert (last.action, last.outcome) == (READ, "ok")
    assert last.target == f"compared {answer.json()['compared']} values with each other"


@pytest.mark.parametrize("mode", [Mode.APPROVE, Mode.REPORT])
def test_only_a_free_right_compares(
    core: Core, client: TestClient, vault: Vault, mode: Mode
) -> None:
    for name in ("one", "two"):
        vault.put("demo", name, "x")
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=LIST)
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern=READ, mode=mode)
    assert same(client, person(core, client)).json() == {"groups": [], "compared": 0}


def test_comparing_takes_a_fresh_passkey(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = person(core, client, READ, LIST)
    monkeypatch.setattr(web, "CONFIRM_MINUTES", 0)
    assert same(client, auth).status_code == 403
    assert client.get(f"{API}/look", headers=auth).status_code == 200


def test_it_is_for_a_person_in_the_browser(core: Core, client: TestClient, vault: Vault) -> None:
    auth = agent(core, "a", (READ, None), (LIST, None))
    for answer in (client.get(f"{API}/look", headers=auth), same(client, auth)):
        assert answer.status_code == 403
        assert answer.json()["detail"]["code"] == "person_only"


def test_a_damaged_value_is_left_out(vault: Vault) -> None:
    items = [("demo", n) for n in ("one", "two", "three")]
    for item in items:
        vault.put(*item, "x")
    conn = sqlite3.connect(vault.path)
    with conn:
        conn.execute(
            "UPDATE entries SET value = x'00' WHERE rowid = (SELECT MAX(rowid) FROM entries)"
        )
    conn.close()
    assert vault.alike([*items, ("demo", "gone")]) == [items[:2]]
