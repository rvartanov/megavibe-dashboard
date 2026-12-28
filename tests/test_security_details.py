"""What people note with a vault item (ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

import sqlite3
from pathlib import Path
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

from mvd.core.approvals import MASK
from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.core.tools import ToolError
from mvd.security import web
from mvd.security.backup import verify_vault
from mvd.security.compat import compat_app
from mvd.security.details import Facts
from mvd.security.places import Places
from mvd.security.service import Settings
from mvd.security.vault import DETAILED, VERSION, Vault, VaultError, VaultNotFound

__all__ = ["client", "core", "settings", "vault"]  # fixtures

NOTED = {
    "kind": "login",
    "user": "person-a",
    "address": "https://mail.example.test",
    "about": "Sends the invoices",
    "expires": "2030-01-31",
}
CODES = "recovery code 1234\nand 5678"


def describe(client: TestClient, auth: dict[str, str], **more: Any) -> Any:
    return client.put(f"{API}/secrets/details", json={**ITEM, **more}, headers=auth)


def details(client: TestClient, auth: dict[str, str], ref: dict[str, str] = ITEM) -> Any:
    return client.post(f"{API}/secrets/details", json=ref, headers=auth)


def notes(client: TestClient, auth: dict[str, str], ref: dict[str, str] = ITEM) -> Any:
    return client.post(f"{API}/secrets/notes", json=ref, headers=auth)


def schema(vault: Vault) -> int:
    with sqlite3.connect(vault.path) as conn:
        found = int(conn.execute("PRAGMA user_version").fetchone()[0])
    conn.close()
    return found


# -- in the vault file -----------------------------------------------------------------------


def test_the_file_changes_with_the_first_details_and_not_before(vault: Vault) -> None:
    value = vault.get(**ITEM)
    assert vault.details(**ITEM) == (Facts(), False)
    assert vault.notes(**ITEM) == ""
    vault.search("example", details=True)
    with pytest.raises(ValueError, match="kind"):
        vault.describe(**ITEM, changes={"kind": "other"})
    with pytest.raises(VaultNotFound):
        vault.describe("demo", "not-there", {"about": "x"})
    assert schema(vault) == VERSION
    vault.describe(**ITEM, changes=NOTED, notes=CODES)
    assert schema(vault) == DETAILED
    assert vault.details(**ITEM) == (Facts(**NOTED), True)
    assert vault.notes(**ITEM) == CODES
    assert vault.get(**ITEM) == value


def test_nothing_of_it_is_readable_in_the_file(vault: Vault) -> None:
    vault.describe(**ITEM, changes=NOTED, notes=CODES)
    raw = vault.path.read_bytes()
    for text in (*NOTED.values(), CODES):
        if len(text) > 5:
            assert text.encode() not in raw


def test_a_new_value_keeps_them_and_a_removed_item_takes_them_along(vault: Vault) -> None:
    vault.describe(**ITEM, changes=NOTED, notes=CODES)
    vault.put(ITEM["folder"], ITEM["name"], "another")
    assert vault.details(**ITEM) == (Facts(**NOTED), True)
    vault.remove(**ITEM)
    vault.put(ITEM["folder"], ITEM["name"], "afresh")
    assert vault.details(**ITEM) == (Facts(), False)


def test_details_of_another_item_do_not_pass_for_its_own(vault: Vault) -> None:
    vault.put("demo", "other", "x")
    vault.describe(**ITEM, changes=NOTED)
    vault.describe("demo", "other", {"about": "something else"})
    with sqlite3.connect(vault.path) as conn:
        conn.execute("UPDATE details SET facts = (SELECT facts FROM details LIMIT 1)")
    conn.close()
    wrong = 0
    for name in (ITEM["name"], "other"):
        try:
            vault.details("demo", name)
        except VaultError:
            wrong += 1
    assert wrong == 1  # one of them has its own


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "Login"},
        {"kind": "key", "user": "person-a"},
        {"user": "person-a"},  # only with its kind, so a refusal tells nothing
        {"address": "person-a:hunter2@example.test"},
        {"address": "//person-a:hunter2@example.test"},
        {"address": "https:/person-a:hunter2@example.test"},
        {"address": "https://example.test/?token=abc"},
        {"address": "https://person-a:hunter2@example.test"},
        {"address": "https://["},
        {"expires": "31-01-2030"},
        {"expires": "2030-02-30"},
        {"expires": "20300131"},
        {"about": "two\nlines"},
        {"about": "turned \u202e around"},
        {"about": "x" * 501},
        {"value": "x"},
    ],
)
def test_what_is_not_usable_is_refused_whole(vault: Vault, changes: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        vault.describe(**ITEM, changes={"expires": "2030-01-31", **changes})
    assert vault.details(**ITEM) == (Facts(), False)


def spoil(vault: Vault, what: str) -> None:
    with sqlite3.connect(vault.path) as conn:
        conn.execute(f"UPDATE details SET {what} = x'00'")
    conn.close()


@pytest.mark.parametrize("what", ["facts", "notes"])
def test_damaged_details_never_shut_off_a_value(
    core: Core, client: TestClient, vault: Vault, what: str
) -> None:
    auth = agent(core, "a", *((p, None) for p in (LIST, READ, WRITE, "security.secret.remove")))
    value = read(client, auth).json()["value"]
    describe(client, auth, **NOTED, secret_notes=CODES)
    spoil(vault, what)
    # Everybody still finds everything by name, and the other half is still there.
    found = client.get(f"{API}/search", params={"q": ITEM["name"]}, headers=auth)
    assert ITEM in found.json()["items"]
    good, bad = (notes, details) if what == "facts" else (details, notes)
    assert (good(client, auth).status_code, bad(client, auth).status_code) == (200, 503)
    # To the bin and back, and to another place: the value arrives, the damage does not.
    item = client.post(f"{API}/secrets/remove", json=ITEM, headers=auth).json()["id"]
    assert client.post(f"{API}/bin/{item}/restore", headers=auth).json()["restored"] is True
    assert read(client, auth).json()["value"] == value
    assert bad(client, auth).status_code == 200
    spoil(vault, what)
    assert move(client, mover(core)).json()["done"] is True
    assert read(client, auth, NEW).json()["value"] == value


def test_damaged_details_can_be_replaced(core: Core, client: TestClient, vault: Vault) -> None:
    auth = agent(core, "a", (LIST, None), (READ, None), (WRITE, None))
    describe(client, auth, **NOTED, secret_notes=CODES)
    spoil(vault, "facts")
    assert describe(client, auth, **NOTED).status_code == 200
    assert details(client, auth).json() == {**ITEM, **NOTED, "notes": True}
    assert notes(client, auth).json() == {"notes": CODES}
    spoil(vault, "notes")
    assert describe(client, auth, secret_notes="new").status_code == 200
    assert notes(client, auth).json() == {"notes": "new"}


@pytest.mark.parametrize("raw", [b"[]", b"{}", b"x", b'{"kind": 1}', b"\xff"])
def test_details_in_another_form_are_damage_and_no_crash(raw: bytes) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 (whatever json says)
        Facts.unpack(raw)


def test_a_backup_checks_them_too(vault: Vault, tmp_path: Path) -> None:
    key = tmp_path / "key"
    from test_security_places import KEY

    key.write_bytes(KEY)
    key.chmod(0o600)
    vault.describe(**ITEM, changes=NOTED, notes=CODES)
    assert verify_vault(vault.path, key, None).damaged == 0
    with sqlite3.connect(vault.path) as conn:
        conn.execute("UPDATE details SET notes = facts")
    conn.close()
    assert verify_vault(vault.path, key, None).damaged == 1


# -- who may see and change them --------------------------------------------------------------


def test_names_give_the_details_and_only_the_value_gives_the_notes(
    core: Core, client: TestClient, vault: Vault
) -> None:
    scope = Places(core, vault).find(**ITEM).scope
    writer = agent(core, "writer", (WRITE, scope))
    names = agent(core, "names", (LIST, scope))
    reader = agent(core, "reader", (READ, scope))
    nobody = agent(core, "nobody", (LIST, "vault:infra"), (READ, "vault:infra"))
    assert describe(client, names, **NOTED).status_code == 403
    assert describe(client, reader, **NOTED).status_code == 403
    assert describe(client, writer, **NOTED, secret_notes=CODES).json() == {"saved": True}

    assert details(client, names).json() == {**ITEM, **NOTED, "notes": True}
    assert details(client, writer).status_code == 403
    assert details(client, nobody).status_code == 403
    assert CODES not in details(client, names).text

    assert notes(client, reader).json() == {"notes": CODES}
    for auth in (names, writer, nobody):
        assert notes(client, auth).status_code == 403
    # The answer with the value is what it was.
    assert set(read(client, reader).json()) == {"value"}


def test_what_is_not_sent_stays_and_an_empty_text_clears(core: Core, client: TestClient) -> None:
    auth = agent(core, "a", (WRITE, None), (LIST, None), (READ, None))
    describe(client, auth, **NOTED, secret_notes=CODES)
    describe(client, auth, about="Something else")
    assert details(client, auth).json() == {
        **ITEM,
        **NOTED,
        "about": "Something else",
        "notes": True,
    }
    describe(client, auth, secret_notes="", expires="")
    found = details(client, auth).json()
    assert (found["expires"], found["notes"]) == ("", False)
    assert describe(client, auth).status_code == 400
    assert describe(client, auth, secret="x").status_code == 422
    assert describe(client, auth, kind="key").status_code == 200
    assert details(client, auth).json()["user"] == ""  # only a login has one
    assert any(e.target.endswith("details kind,user") for e in AuditChain(core.store).entries())


def test_the_log_says_which_fields_and_not_what_is_in_them(core: Core, client: TestClient) -> None:
    auth = agent(core, "a", (WRITE, None), (READ, None), (LIST, None))
    describe(client, auth, **NOTED, secret_notes=CODES)
    notes(client, auth)
    log = "\n".join(e.target for e in AuditChain(core.store).entries())
    assert "details about,address,expires,kind,secret_notes,user" in log
    assert "read notes" in log
    for text in ("person-a", "mail.example", "invoices", "1234", ITEM["name"]):
        assert text not in log


def test_an_approval_hides_the_notes(core: Core, client: TestClient) -> None:
    auth = agent(core, "a")
    who = core.identities.by_name("a")
    boss = core.identities.by_name("boss")
    assert who is not None
    assert boss is not None
    core.permissions.grant(who, by=boss, bootstrap=True, pattern=WRITE, mode=Mode.APPROVE)
    assert describe(client, auth, about="The mail", secret_notes=CODES).status_code == 202
    [asked] = core.approvals.requested_by(who)
    assert MASK in str(asked)
    assert "1234" not in str(asked)
    # What is refused anyway is never put to a person.
    assert describe(client, auth, about="turned \u202e around").status_code == 400
    assert describe(client, auth, kind="other").status_code == 400
    assert len(core.approvals.requested_by(who)) == 1


def test_a_person_needs_a_fresh_passkey_for_the_notes_and_for_a_change(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = person(core, client, READ, WRITE, LIST)
    assert describe(client, auth, **NOTED, secret_notes=CODES).status_code == 200
    assert notes(client, auth).json() == {"notes": CODES}
    monkeypatch.setattr(web, "CONFIRM_MINUTES", 0)
    assert notes(client, auth).status_code == 403
    assert describe(client, auth, about="x").status_code == 403
    assert details(client, auth).status_code == 200


def test_notes_count_as_a_read(core: Core, client: TestClient) -> None:
    auth = agent(core, "a", (READ, None))
    core.settings.save("security.vault.reads_per_minute", 2, "person:maintainer")
    assert [notes(client, auth).status_code for _ in range(3)] == [200, 200, 429]
    assert read(client, auth).status_code == 429


def test_mvd_keeps_its_own_folder_to_itself(core: Core, client: TestClient, vault: Vault) -> None:
    vault.ensure_folder("mvd")
    vault.put("mvd", "key", "x")
    auth = agent(core, "a", (READ, None), (WRITE, None), (LIST, None))
    own = {"folder": "mvd", "name": "key"}
    assert details(client, auth, own).status_code == 409
    assert notes(client, auth, own).status_code == 409
    answer = client.put(f"{API}/secrets/details", json={**own, "about": "x"}, headers=auth)
    assert answer.status_code == 409


# -- moving, the bin and searching --------------------------------------------------------------


def test_they_move_along_and_the_old_address_leads_to_them(
    core: Core, client: TestClient, vault: Vault
) -> None:
    auth = agent(core, "a", (LIST, None), (WRITE, None), (READ, None))
    describe(client, auth, **NOTED, secret_notes=CODES)
    assert move(client, mover(core)).status_code == 200
    assert details(client, auth).json() == {**NEW, **NOTED, "notes": True}
    assert notes(client, auth).json()["notes"] == CODES
    describe(client, auth, about="Through the old address")
    assert vault.details(**NEW)[0].about == "Through the old address"


def test_they_wait_in_the_bin_and_come_back(core: Core, client: TestClient) -> None:
    auth = agent(
        core, "a", (LIST, None), (WRITE, None), (READ, None), ("security.secret.remove", None)
    )
    describe(client, auth, **NOTED, secret_notes=CODES)
    item = client.post(f"{API}/secrets/remove", json=ITEM, headers=auth).json()["id"]
    assert details(client, auth).status_code == 404
    assert notes(client, auth).status_code == 404
    assert describe(client, auth, about="x").status_code == 409
    found = client.get(f"{API}/search", params={"q": "invoices"}, headers=auth).json()
    assert found["items"] == []
    client.post(f"{API}/bin/{item}/restore", headers=auth)
    assert details(client, auth).json() == {**ITEM, **NOTED, "notes": True}
    assert notes(client, auth).json() == {"notes": CODES}


@pytest.mark.parametrize("query", ["PERSON-A", "mail.example", "invoices"])
def test_search_finds_the_details_of_what_one_may_see(
    core: Core, client: TestClient, vault: Vault, query: str
) -> None:
    auth = agent(core, "a", (LIST, None), (WRITE, None))
    other = agent(core, "b", (LIST, "vault:infra"))
    describe(client, auth, **NOTED, secret_notes=CODES)

    def found(who: dict[str, str], q: str) -> Any:
        return client.get(f"{API}/search", params={"q": q}, headers=who).json()["items"]

    assert found(auth, query) == [ITEM]
    assert found(other, query) == []
    assert found(auth, "recovery") == []
    assert vault.search(query)[1] == []  # as the old API asks


def test_the_old_api_gives_the_same_as_before(
    core: Core, client: TestClient, settings: Settings
) -> None:
    auth = agent(core, "a", (READ, None), (WRITE, None), (LIST, None))
    old = TestClient(
        compat_app(core, "127.0.0.1:8099", settings=settings),
        base_url="http://127.0.0.1:8099",
        client=("127.0.0.1", 5000),
    )

    def answers() -> list[Any]:
        asked = (("get", ITEM), ("search", {"query": "invoices"}), ("search", {"query": "exam"}))
        return [old.post(f"/api/v1/{how}", json=body, headers=auth).json() for how, body in asked]

    before = answers()
    assert "value" in before[0]
    assert describe(client, auth, **NOTED, secret_notes=CODES).status_code == 200
    assert answers() == before


# -- over MCP -------------------------------------------------------------------------------------


def test_over_mcp(core: Core, settings: Settings) -> None:
    agent(core, "a", (LIST, None), (WRITE, None), (READ, None))
    who = core.identities.by_name("a")
    assert who is not None
    assert who.kind is Kind.AGENT
    tools = {t.name: t for t in web.tools(core, settings)}
    tools["vault_describe"].handler(who, {**ITEM, **NOTED, "secret_notes": CODES})
    assert tools["vault_details"].handler(who, dict(ITEM)) == {**ITEM, **NOTED, "notes": True}
    assert tools["vault_read"].handler(who, {**ITEM, "part": "notes"})["notes"] == CODES
    assert "value" in tools["vault_read"].handler(who, dict(ITEM))
    by_name = tools["vault_search"].handler(who, {"query": "invoices"})
    assert by_name["items"] == []
    noted = tools["vault_search"].handler(who, {"query": "invoices", "details": True})
    assert noted["items"] == [ITEM]
    with pytest.raises(ToolError):
        tools["vault_read"].handler(who, {**ITEM, "part": "all"})
    with pytest.raises(ToolError, match="secret"):
        tools["vault_describe"].handler(who, {**ITEM, "secret": "x"})
