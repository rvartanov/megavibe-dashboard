"""Removing vault items: the bin, restoring, erasing and empty folders (#328). Synthetic vault
fixture only; the fixtures come from the tests of moving."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_security_places import (
    API,
    ITEM,
    LIST,
    NEW,
    ORIGIN,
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
from mvd.security.bin import tidy
from mvd.security.compat import compat_app
from mvd.security.places import Moved, Places
from mvd.security.service import Settings
from mvd.security.vault import BIN_FOLDER, Vault, VaultError, VaultNotFound

__all__ = ["client", "core", "settings", "vault"]  # fixtures

REMOVE, ERASE = "security.secret.remove", "security.secret.erase"


def remove(client: TestClient, auth: dict[str, str], ref: dict[str, str] = ITEM) -> Any:
    return client.post(f"{API}/secrets/remove", json=ref, headers=auth)


def restore(client: TestClient, auth: dict[str, str], item: str) -> Any:
    return client.post(f"{API}/bin/{item}/restore", headers=auth)


def cleaner(core: Core) -> dict[str, str]:
    return agent(core, "cleaner", (REMOVE, None), (LIST, None))


def log_of(core: Core) -> str:
    entries = AuditChain(core.store).entries()
    return "\n".join(f"{e.action} {e.target} {e.outcome}" for e in entries)


# -- to the bin and back ---------------------------------------------------------------------


def test_a_removed_item_is_out_of_reach_and_comes_back_with_its_access(
    core: Core, client: TestClient, vault: Vault
) -> None:
    scope = Places(core, vault).find(**ITEM).scope
    reader = agent(core, "reader", (READ, scope), (LIST, scope))
    boss = cleaner(core)
    value = read(client, reader).json()["value"]

    done = remove(client, boss)
    assert done.status_code == 200, done.text
    item = done.json()["id"]

    gone = read(client, reader)
    assert gone.status_code == 404
    assert gone.json()["detail"]["code"] == "in_bin"
    assert ITEM["name"] not in vault.names("demo")
    with pytest.raises(VaultNotFound):
        vault.get(**ITEM)
    found = client.get(f"{API}/search", params={"q": "example"}, headers=boss).json()
    assert ITEM not in found["items"]
    listed = client.get(f"{API}/bin", headers=reader).json()["items"]
    assert [(i["folder"], i["name"]) for i in listed] == [("demo", "example-service")]
    assert not listed[0]["may_restore"]
    assert not listed[0]["may_erase"]

    assert restore(client, reader, item).status_code == 403
    assert restore(client, boss, item).json() == {"restored": True, **ITEM}
    assert read(client, reader).json()["value"] == value
    assert client.get(f"{API}/bin", headers=boss).json()["items"] == []


def test_the_hidden_folder_is_on_no_list_and_refuses_everything(
    core: Core, client: TestClient, vault: Vault
) -> None:
    all_of_it = agent(core, "all", (READ, None), (WRITE, None), (LIST, None), (REMOVE, None))
    item = remove(client, all_of_it).json()["id"]
    assert BIN_FOLDER not in vault.folders()
    assert BIN_FOLDER not in client.get(f"{API}/folders", headers=all_of_it).text
    hidden = {"folder": BIN_FOLDER, "name": item}
    assert read(client, all_of_it, hidden).status_code == 409
    assert remove(client, all_of_it, hidden).status_code == 409
    listed = client.get(f"{API}/folders/{BIN_FOLDER}/items", headers=all_of_it)
    assert (listed.status_code, item in listed.text) == (404, False)
    assert vault.search(item) == ([], [], False)
    assert vault.search(".bin") == ([], [], False)


def test_who_may_not_see_the_item_does_not_see_it_in_the_bin(
    core: Core, client: TestClient
) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    other = agent(core, "other", (LIST, "vault:roles"), (REMOVE, "vault:roles"))
    assert client.get(f"{API}/bin", headers=other).json()["items"] == []
    assert restore(client, other, item).status_code == 404


def test_removing_needs_its_own_right_on_that_place(core: Core, client: TestClient) -> None:
    writer = agent(core, "writer", (READ, None), (WRITE, None), (LIST, None))
    elsewhere = agent(core, "elsewhere", (REMOVE, "vault:roles"))
    for auth in (writer, elsewhere):
        assert remove(client, auth).status_code == 403
    # Whoever has no right learns nothing about what is there.
    assert remove(client, elsewhere, {**ITEM, "name": "nothing"}).status_code == 403
    assert remove(client, cleaner(core), {**ITEM, "name": "nothing"}).status_code == 404


def test_nothing_else_comes_at_the_address_of_a_removed_item(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.put("roles/concierge", "other", "synthetic")
    writer = agent(core, "writer", (WRITE, None))
    boss = cleaner(core)
    remove(client, boss)
    for create in (True, False):
        body = {**ITEM, "secret": "new", "create_only": create}
        told = client.put(f"{API}/secrets", json=body, headers=writer)
        assert told.status_code == 409
        assert told.json()["detail"]["code"] == "in_bin"
    body = {"folder": "roles/concierge", "name": "other", "to_folder": "demo"}
    body["to_name"] = ITEM["name"]
    told = client.post(f"{API}/secrets/move", json=body, headers=mover(core))
    assert told.status_code == 409
    assert told.json()["detail"]["code"] == "in_bin"
    assert remove(client, boss).json()["detail"]["code"] == "in_bin"


def test_an_approval_is_asked_for_and_covers_one_removal(core: Core, client: TestClient) -> None:
    auth = agent(core, "asker")
    who, boss = core.identities.by_name("asker"), core.identities.by_name("boss")
    assert who
    assert boss
    core.permissions.grant(who, by=boss, bootstrap=True, pattern=REMOVE, mode=Mode.APPROVE)
    assert remove(client, auth).status_code == 202
    assert client.get(f"{API}/bin", headers=cleaner(core)).json()["items"] == []


# -- old addresses -----------------------------------------------------------------------------


def test_old_addresses_are_shown_and_end_only_with_the_item(
    core: Core, client: TestClient, vault: Vault
) -> None:
    assert move(client, mover(core), keep_out=True).status_code == 200
    boss = agent(core, "cleaner", (REMOVE, None), (LIST, None), (READ, None))
    before = client.post(f"{API}/secrets/uses", json={"items": [NEW]}, headers=boss).json()
    assert before["items"][0]["old_addresses"] == [ITEM]
    # Not by its old address: that would remove something else than the page names.
    told = remove(client, boss, ITEM)
    assert told.status_code == 409
    assert told.json()["detail"]["code"] == "by_old_address"

    item = remove(client, boss, NEW).json()["id"]
    assert client.get(f"{API}/bin", headers=boss).json()["items"][0]["old_addresses"] == [ITEM]
    assert read(client, boss, ITEM).status_code == 404
    restore(client, boss, item)
    assert read(client, boss, ITEM).status_code == 200

    item = remove(client, boss, NEW).json()["id"]
    him = person(core, client, ERASE, LIST)
    assert client.delete(f"{API}/bin/{item}", headers=him).status_code == 200
    assert client.get(f"{API}/aliases", headers=boss).json()["aliases"] == []


# -- erasing -------------------------------------------------------------------------------------


def test_erasing_is_a_persons_step_and_ends_every_right_on_the_item(
    core: Core, client: TestClient, vault: Vault
) -> None:
    places = Places(core, vault)
    scope = places.find(ITEM["folder"], ITEM["name"]).scope
    reader = agent(core, "reader", (READ, scope))
    boss = agent(core, "cleaner", (REMOVE, None), (LIST, None), (ERASE, None))
    raw = vault.path.read_bytes()
    item = remove(client, boss).json()["id"]
    assert client.delete(f"{API}/bin/{item}", headers=boss).status_code in (403, 202)
    assert places.bin.get(item).name == ITEM["name"]

    him = person(core, client, ERASE, LIST)
    assert client.delete(f"{API}/bin/{item}", headers=him).json() == {"erased": True}
    assert restore(client, boss, item).status_code == 404
    assert raw != vault.path.read_bytes()
    # A new item with that name is a new one: the old right is gone.
    vault.put(ITEM["folder"], ITEM["name"], "synthetic")
    assert read(client, reader).status_code == 403


def test_erasing_needs_its_own_right(core: Core, client: TestClient) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    him = person(core, client, REMOVE, LIST)
    assert client.delete(f"{API}/bin/{item}", headers=him).status_code == 403
    assert restore(client, him, item).status_code == 200


def test_a_person_confirms_with_a_fresh_passkey(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    him = person(core, client, REMOVE, ERASE, LIST)
    monkeypatch.setattr("mvd.security.web.CONFIRM_MINUTES", -1)  # signed in longer ago
    assert remove(client, him, NEW).status_code == 403
    assert restore(client, him, item).status_code == 403
    assert client.delete(f"{API}/bin/{item}", headers=him).status_code == 403
    assert client.delete(f"{API}/folders/roles/concierge", headers=him).status_code == 403


def test_it_goes_by_itself_after_the_set_number_of_days(
    core: Core, client: TestClient, settings: Settings, vault: Vault
) -> None:
    boss = cleaner(core)
    item = remove(client, boss).json()["id"]
    assert tidy(core, settings) == 0

    def age(days: int) -> None:
        at = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        with core.store.transaction() as conn:
            conn.execute("UPDATE vault_bin SET removed_at = ?", (at,))

    age(29)
    assert tidy(core, settings) == 0
    age(31)
    assert tidy(core, settings) == 1
    assert tidy(core, settings) == 0
    assert restore(client, boss, item).status_code == 404
    with pytest.raises(VaultNotFound):
        vault.get(BIN_FOLDER, item)
    assert f"bin={item} after 30 days" in log_of(core)


# -- a mistake shows ------------------------------------------------------------------------------


def cases(core: Core) -> list[tuple[str, str, str]]:
    with core.store.reading() as conn:
        return [
            (str(k), str(s), "closed" if closed else "open")
            for k, s, closed in conn.execute("SELECT kind, subject, closed_at FROM concierge_case")
        ]


def test_a_program_that_still_asks_opens_one_case_and_a_restore_closes_it(
    core: Core, client: TestClient
) -> None:
    program = agent(core, "program", (READ, "vault:demo"))
    boss = cleaner(core)
    item = remove(client, boss).json()["id"]
    assert cases(core) == []
    for _ in range(3):
        assert read(client, program).status_code == 404
    assert cases(core) == [("security.vault_removed", "agent:program", "open")]
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM concierge_case_entry").fetchone()[0] == 1
        kept = conn.execute("SELECT body FROM concierge_case_entry").fetchone()[0]
    assert ITEM["name"] not in kept
    asked = client.get(f"{API}/bin", headers=boss).json()["items"][0]["asked"]
    assert [(a["asks"], a["name"]) for a in asked] == [(3, None)]  # may not see agents
    restore(client, boss, item)
    assert cases(core) == [("security.vault_removed", "agent:program", "closed")]


@pytest.mark.parametrize("by_itself", [True, False])
def test_erasing_closes_the_case_too(
    core: Core, client: TestClient, settings: Settings, by_itself: bool
) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    read(client, agent(core, "program", (READ, "vault:demo")))
    if by_itself:
        with core.store.transaction() as conn:
            conn.execute("UPDATE vault_bin SET removed_at = '2026-01-01T00:00:00+00:00'")
        assert tidy(core, settings) == 1
    else:
        client.delete(f"{API}/bin/{item}", headers=person(core, client, ERASE, LIST))
    assert cases(core) == [("security.vault_removed", "agent:program", "closed")]


def test_only_an_agent_that_wants_the_value_opens_a_case(core: Core, client: TestClient) -> None:
    remove(client, cleaner(core))
    writer = agent(core, "writer", (WRITE, None))
    assert client.put(f"{API}/secrets", json={**ITEM, "secret": "x"}, headers=writer).status_code
    assert read(client, person(core, client, READ, LIST)).status_code == 404
    assert cases(core) == []


def test_somebody_without_the_right_opens_no_case(core: Core, client: TestClient) -> None:
    remove(client, cleaner(core))
    assert read(client, agent(core, "stranger")).status_code == 403
    assert cases(core) == []


def test_the_page_says_who_used_it_before_it_goes(core: Core, client: TestClient) -> None:
    read(client, agent(core, "program", (READ, "vault:demo")))
    boss = agent(core, "cleaner", (LIST, None), ("core.principal.read", None))
    ask = {"items": [ITEM, {**ITEM, "name": "nothing"}]}
    answer = client.post(f"{API}/secrets/uses", json=ask, headers=boss).json()
    assert [i["name"] for i in answer["items"]] == [ITEM["name"]]
    assert [u["name"] for u in answer["items"][0]["used"]] == ["program"]
    blind = agent(core, "blind", (LIST, "vault:roles"))
    assert client.post(f"{API}/secrets/uses", json=ask, headers=blind).json()["items"] == []


# -- cut off halfway ------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["remove", "restore", "erase"])
def test_a_step_cut_off_halfway_is_finished_by_whoever_comes_next(
    core: Core,
    client: TestClient,
    vault: Vault,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    boss = agent(core, "cleaner", (REMOVE, None), (LIST, None), (READ, None))
    value = read(client, boss).json()["value"]
    item = "" if step == "remove" else remove(client, boss).json()["id"]
    him = person(core, client, ERASE, LIST)

    def broken(*_: Any) -> None:
        raise VaultError("cut off")

    with monkeypatch.context() as patched:
        patched.setattr(Vault, "move", broken)
        patched.setattr(Vault, "remove", broken)
        if step == "remove":
            item = remove(client, boss).json()["id"]
        elif step == "restore":
            assert restore(client, boss, item).json()["restored"] is False
        else:
            client.delete(f"{API}/bin/{item}", headers=him)
        # Whatever is where: nobody gets the value meanwhile.
        assert read(client, boss).status_code in (404, 503)
    answer = read(client, boss)
    if step == "restore":
        assert answer.json()["value"] == value
    else:
        assert answer.status_code == 404
    held = Places(core, vault).bin.all()
    assert [one.id for one in held] == ([item] if step == "remove" else [])


def test_a_right_checked_before_the_removal_does_not_count_after_it(
    core: Core, client: TestClient, vault: Vault
) -> None:
    who = core.identities.add("late", Kind.AGENT)
    places = Places(core, vault)
    before = places.find(ITEM["folder"], ITEM["name"])
    remove(client, cleaner(core))
    with pytest.raises(Moved):  # looks again, and then finds it in the bin
        places.arrive(who, before)


# -- the vault file and the database from different moments (a backup) ----------------------------


def test_erasing_reaches_a_value_that_is_back_at_its_address(
    core: Core, client: TestClient, vault: Vault
) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    vault.move((BIN_FOLDER, item), ("demo", ITEM["name"]))  # the file from before the removal
    him = person(core, client, ERASE, LIST)
    assert client.delete(f"{API}/bin/{item}", headers=him).status_code == 200
    assert ITEM["name"] not in vault.names("demo")


def test_only_a_person_erases_a_value_that_is_back_at_its_address(
    core: Core, client: TestClient, settings: Settings, vault: Vault
) -> None:
    item = remove(client, cleaner(core)).json()["id"]
    vault.move((BIN_FOLDER, item), ("demo", ITEM["name"]))
    with core.store.transaction() as conn:
        conn.execute("UPDATE vault_bin SET removed_at = '2026-01-01T00:00:00+00:00'")
    assert tidy(core, settings) == 0
    assert ITEM["name"] in vault.names("demo")


def test_a_value_that_is_gone_blocks_nothing(core: Core, client: TestClient, vault: Vault) -> None:
    boss = cleaner(core)
    item = remove(client, boss).json()["id"]
    vault.remove(BIN_FOLDER, item)  # the file from after an erase
    told = restore(client, boss, item)
    assert (told.status_code, told.json()["detail"]["code"]) == (404, "value_gone")
    assert "value is gone" in log_of(core)
    writer = agent(core, "writer", (WRITE, None), (READ, None))
    body = {**ITEM, "secret": "new", "create_only": True}
    assert client.put(f"{API}/secrets", json=body, headers=writer).status_code == 200
    assert read(client, writer).json()["value"] == "new"


def test_a_value_that_nobody_knows_is_told(
    core: Core, client: TestClient, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    remove(client, cleaner(core))
    tidy(core, settings)
    assert "not known" not in caplog.text
    with core.store.transaction() as conn:  # the database from before the removal
        conn.execute("DELETE FROM vault_bin")
    tidy(core, settings)
    assert "1 removed vault items are not known" in caplog.text


# -- folders ---------------------------------------------------------------------------------------


def test_only_an_empty_folder_goes(core: Core, client: TestClient, vault: Vault) -> None:
    boss = cleaner(core)
    vault.create_folder("old")
    vault.create_folder("old/deeper")
    vault.put("old/deeper", "last", "synthetic")

    def drop(folder: str) -> Any:
        return client.delete(f"{API}/folders/{folder}", headers=boss)

    for folder in ("old", "old/deeper"):
        assert drop(folder).json()["detail"]["code"] == "folder_not_empty"
    item = remove(client, boss, {"folder": "old/deeper", "name": "last"}).json()["id"]
    assert drop("old/deeper").json() == {"removed": True}
    assert drop("old").json() == {"removed": True}
    assert "old" not in vault.folders()
    assert drop("old").status_code == 404
    assert drop("mvd").status_code == 409
    # Its place comes back with the item.
    assert restore(client, boss, item).status_code == 200
    assert vault.get("old/deeper", "last") == "synthetic"
    writer = agent(core, "writer", (WRITE, None), ("security.folder.create", None))
    assert client.delete(f"{API}/folders/old/deeper", headers=writer).status_code == 403


# -- the other entrances, and what stays out of sight ---------------------------------------------


def test_over_the_old_api_a_removed_item_is_gone(
    core: Core, client: TestClient, settings: Settings
) -> None:
    auth = agent(core, "program", (READ, "vault:demo"), (WRITE, "vault:demo"), (LIST, "vault:demo"))
    remove(client, cleaner(core))
    old = TestClient(
        compat_app(core, "127.0.0.1:8099", settings=settings),
        base_url="http://127.0.0.1:8099",
        client=("127.0.0.1", 5000),
    )
    assert old.post("/api/v1/get", json=ITEM, headers=auth).status_code == 404
    told = old.post("/api/v1/put", json={**ITEM, "value": "x"}, headers=auth)
    assert (told.status_code, told.json()["error"]) == (409, "in_bin")
    assert cases(core) == [("security.vault_removed", "agent:program", "open")]


def test_no_value_reaches_the_log_an_answer_or_an_error(
    core: Core, client: TestClient, vault: Vault, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "synthetic-value-never-shown"
    ref = {"folder": "demo", "name": "watched-item"}
    vault.put(ref["folder"], ref["name"], secret)
    boss = cleaner(core)
    said = []
    said.append(client.post(f"{API}/secrets/uses", json={"items": [ref]}, headers=boss).text)
    said.append(remove(client, boss, ref).text)
    said.append(remove(client, boss, ref).text)
    said.append(read(client, agent(core, "program", (READ, None)), ref).text)
    listed = client.get(f"{API}/bin", headers=boss)
    item = listed.json()["items"][0]["id"]
    said.append(listed.text)
    him = person(core, client, ERASE, LIST)
    said.append(client.delete(f"{API}/bin/{item}", headers=him).text)
    log = log_of(core)
    assert REMOVE in log
    assert ERASE in log
    assert "vault:demo/%2F" in log
    assert f"bin={item}" in log
    assert "watched-item" not in log
    assert secret not in log + "".join(said) + caplog.text
    assert secret.encode() not in core.store.path.read_bytes()
    assert ORIGIN not in log
