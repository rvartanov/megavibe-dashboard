"""Earlier values of a vault item (ADR 0026). Synthetic vault fixture only."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_security_places import (
    API,
    ITEM,
    KEY,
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
from mvd.security import web
from mvd.security.backup import verify_vault
from mvd.security.bin import tidy
from mvd.security.service import Settings
from mvd.security.vault import (
    DETAILED,
    KEPT_VERSIONS,
    VERSION,
    VERSION_DAYS,
    VERSIONED,
    Vault,
    VaultError,
    VaultNotFound,
)

__all__ = ["client", "core", "settings", "vault"]  # fixtures

DAY = 86400
WHERE = (ITEM["folder"], ITEM["name"])


def put(vault: Vault, value: str, *, by_person: bool = True) -> None:
    vault.put(*WHERE, value, by_person=by_person)


def values(vault: Vault, where: tuple[str, str] = WHERE) -> list[str]:
    return [vault.version(*where, v.id) for v in vault.versions(*where)]


def sql(vault: Vault, statement: str, *values: object) -> list[Any]:
    conn = sqlite3.connect(vault.path)
    try:
        with conn:
            return conn.execute(statement, values).fetchall()
    finally:
        conn.close()


def schema(vault: Vault) -> int:
    return int(sql(vault, "PRAGMA user_version")[0][0])


def ask(client: TestClient, auth: dict[str, str], what: str = "", **more: str) -> Any:
    path = f"{API}/secrets/versions" + (f"/{what}" if what else "")
    return client.post(path, json={**ITEM, **more}, headers=auth)


# -- in the vault file --------------------------------------------------------------------------


def test_only_a_person_changes_the_file_of_the_secrets_service(vault: Vault) -> None:
    put(vault, "one", by_person=False)
    vault.put("demo", "new", "x", by_person=True)
    assert schema(vault) == VERSION
    assert vault.versions(*WHERE) == []
    put(vault, "two")
    assert schema(vault) == VERSIONED
    assert values(vault) == ["one"]
    # From then on what a program replaces is kept too.
    put(vault, "three", by_person=False)
    assert values(vault) == ["two", "one"]
    Vault(vault.path.parent, KEY)


def test_a_file_with_details_goes_on_from_there(vault: Vault) -> None:
    vault.describe(*WHERE, {"about": "x"})
    assert schema(vault) == DETAILED
    put(vault, "one", by_person=False)
    assert schema(vault) == VERSIONED
    assert len(vault.versions(*WHERE)) == 1
    assert vault.details(*WHERE)[0].about == "x"


def test_the_same_value_again_is_no_new_version(vault: Vault) -> None:
    put(vault, "one")
    before = vault.versions(*WHERE)
    put(vault, "one")
    assert vault.versions(*WHERE) == before


def test_the_last_five_stay(vault: Vault) -> None:
    for n in range(KEPT_VERSIONS + 3):
        put(vault, str(n))
    assert values(vault) == ["6", "5", "4", "3", "2"]


def test_each_goes_ninety_days_after_it_was_replaced(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(vault, "one")
    put(vault, "two")
    kept = vault.versions(*WHERE)[0]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + VERSION_DAYS * DAY - 60)
    assert vault.forget_versions() == 0
    assert vault.version(*WHERE, kept.id) == "one"
    monkeypatch.setattr(time, "time", lambda: now + VERSION_DAYS * DAY + 60)
    # Out of reach at once, also before the round that erases it.
    assert vault.versions(*WHERE) == []
    with pytest.raises(VaultNotFound):
        vault.version(*WHERE, kept.id)
    with pytest.raises(VaultNotFound):
        vault.bring_back(*WHERE, kept.id)
    assert vault.forget_versions() == 2
    assert sql(vault, "SELECT COUNT(*) FROM versions") == [(0,)]


def test_the_round_of_the_server_erases_them(
    core: Core, settings: Settings, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert tidy(core, settings) == 0  # a file without versions stays as it is
    assert schema(vault) == VERSION
    put(vault, "one")
    sql(vault, "UPDATE versions SET replaced_at = 1")
    tidy(core, settings)
    assert sql(vault, "SELECT COUNT(*) FROM versions") == [(0,)]
    assert "1 earlier values past their time" in AuditChain(core.store).entries()[-1].target


def test_one_comes_back_and_the_other_is_kept(vault: Vault) -> None:
    put(vault, "one")
    put(vault, "two")
    first = vault.versions(*WHERE)[0]
    vault.bring_back(*WHERE, first.id)
    assert vault.get(*WHERE) == "one"
    assert values(vault)[0] == "two"
    assert first.id not in [v.id for v in vault.versions(*WHERE)]
    assert len(vault.versions(*WHERE)) == 2


def test_nobody_makes_one_last_longer_or_passes_it_for_another(vault: Vault) -> None:
    put(vault, "one")
    vault.put("demo", "other", "x")
    item = vault.versions(*WHERE)[0].id
    sql(vault, "UPDATE versions SET replaced_at = replaced_at + 1000")
    with pytest.raises(VaultError):
        vault.version(*WHERE, item)
    with pytest.raises(VaultNotFound):
        vault.version("demo", "other", item)
    # The current value never depends on it.
    assert vault.get(*WHERE) == "one"
    assert vault.move(WHERE, ("demo", "elsewhere"))
    assert vault.get("demo", "elsewhere") == "one"
    assert vault.versions("demo", "elsewhere") == []


def test_a_damaged_value_can_still_be_replaced(vault: Vault) -> None:
    put(vault, "one")
    put(vault, "two")
    sql(vault, "UPDATE entries SET value = x'00'")
    put(vault, "three")
    assert vault.get(*WHERE) == "three"
    assert values(vault)[0] == "one"
    sql(vault, "UPDATE entries SET value = x'00'")
    vault.bring_back(*WHERE, vault.versions(*WHERE)[0].id)
    assert vault.get(*WHERE) == "one"


@pytest.mark.parametrize(
    "wrong",
    [
        *(f"replaced_at = {v}" for v in ("'x'", "1.5", "x'00'", "-5", "4611686018427387904")),
        "replaced_at = 1 << 36",
        "id = CAST(x'ff' || substr(CAST(id AS BLOB), 2) AS TEXT)",
        "id = x'00ff'",
        "id = 'x'",
        "value = 'x'",
    ],
)
def test_a_damaged_row_stops_nothing(
    core: Core, settings: Settings, client: TestClient, vault: Vault, tmp_path: Path, wrong: str
) -> None:
    put(vault, "one")
    put(vault, "two")
    sql(vault, f"UPDATE versions SET {wrong} WHERE nr = 1")
    assert "one" in [vault.version(*WHERE, v.id) for v in vault.versions(*WHERE)[:1]]
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    assert verify_vault(vault.path, key, None).damaged == 1
    assert ask(client, person(core, client, LIST)).status_code == 200
    assert vault.move(WHERE, ("demo", "elsewhere"))
    assert vault.get("demo", "elsewhere") == "two"
    assert values(vault, ("demo", "elsewhere")) == ["one"]


def test_the_round_erases_what_has_no_moment(core: Core, settings: Settings, vault: Vault) -> None:
    put(vault, "one")
    sql(vault, "UPDATE versions SET replaced_at = 'x'")
    tidy(core, settings)
    assert sql(vault, "SELECT COUNT(*) FROM versions") == [(0,)]


def test_a_clock_that_was_ahead_changes_neither_five_nor_ninety(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 3 * 365 * DAY)
    for n in range(6):
        put(vault, str(n))
    monkeypatch.setattr(time, "time", lambda: now)
    put(vault, "6")
    assert values(vault) == ["5", "4", "3", "2", "1"]
    assert vault.forget_versions() == 0
    assert {v.replaced_at for v in vault.versions(*WHERE)} == {int(now)}
    assert values(vault) == ["5", "4", "3", "2", "1"]
    monkeypatch.setattr(time, "time", lambda: now + 91 * DAY)
    assert vault.forget_versions() == 5


def test_a_clock_that_is_behind_loses_nothing(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    put(vault, "one")
    monkeypatch.setattr(time, "time", lambda: 1000.0)
    put(vault, "two")
    assert vault.forget_versions() == 0
    monkeypatch.setattr(time, "time", lambda: now)
    assert values(vault)[0] == "one"
    assert len(vault.versions(*WHERE)) == 2


def test_a_failure_there_does_not_stop_the_round_of_the_bin(
    core: Core, settings: Settings, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: Vault) -> int:
        raise sqlite3.OperationalError("made up")

    monkeypatch.setattr(Vault, "forget_versions", fail)
    assert tidy(core, settings) == 0


def test_they_end_with_the_item(vault: Vault) -> None:
    put(vault, "one")
    vault.remove(*WHERE)
    assert sql(vault, "SELECT COUNT(*) FROM versions") == [(0,)]


def test_mvd_keeps_none_of_its_own(vault: Vault) -> None:
    vault.ensure_folder("mvd")
    for value in ("one", "two"):
        vault.put("mvd", "key", value, by_person=True)
    assert schema(vault) == VERSION


def test_a_backup_checks_them_too(vault: Vault, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    put(vault, "one")
    assert verify_vault(vault.path, key, None).damaged == 0
    sql(vault, "UPDATE versions SET value = x'00'")
    assert verify_vault(vault.path, key, None).damaged == 1


# -- who may see and restore them -----------------------------------------------------------------


def test_a_person_sees_and_restores_them(core: Core, client: TestClient, vault: Vault) -> None:
    first = vault.get(*WHERE)
    auth = person(core, client, READ, WRITE, LIST)
    assert ask(client, auth).json() == {"versions": []}
    client.put(f"{API}/secrets", json={**ITEM, "secret": "fresh"}, headers=auth)
    (one,) = ask(client, auth).json()["versions"]
    assert set(one) == {"id", "replaced_at", "until"}
    assert ask(client, auth, "read", id=one["id"]).json() == {"value": first}
    assert ask(client, auth, "restore", id=one["id"]).json() == {"restored": True}
    assert read(client, auth).json()["value"] == first
    assert ask(client, auth, "read", id=one["id"]).status_code == 404
    assert ask(client, auth, "read", id="x").status_code == 422
    log = str([(e.action, e.target) for e in AuditChain(core.store).entries()])
    assert f"read earlier value {one['id']}" in log
    assert f"restore earlier value {one['id']}" in log
    assert first not in log


def test_a_program_gets_the_current_value_and_nothing_else(
    core: Core, client: TestClient, vault: Vault
) -> None:
    put(vault, "one")
    item = vault.versions(*WHERE)[0].id
    auth = agent(core, "a", (READ, None), (WRITE, None), (LIST, None))
    for answer in (
        ask(client, auth),
        ask(client, auth, "read", id=item),
        ask(client, auth, "restore", id=item),
    ):
        assert answer.status_code == 403
        assert answer.json()["detail"]["code"] == "person_only"
    assert read(client, auth).json()["value"] == "one"
    client.put(f"{API}/secrets", json={**ITEM, "secret": "two"}, headers=auth)
    assert values(vault)[0] == "one"


def test_each_step_has_the_right_of_the_value(core: Core, client: TestClient, vault: Vault) -> None:
    put(vault, "one")
    item = vault.versions(*WHERE)[0].id
    auth = person(core, client, LIST)
    assert len(ask(client, auth).json()["versions"]) == 1
    assert ask(client, auth, "read", id=item).status_code == 403
    assert ask(client, auth, "restore", id=item).status_code == 403


def test_a_person_needs_a_fresh_passkey_and_sees_a_few_a_minute(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(vault, "one")
    item = vault.versions(*WHERE)[0].id
    auth = person(core, client, READ, WRITE, LIST)
    monkeypatch.setattr(web, "REVEALS_PER_MINUTE", 2)
    assert read(client, auth).status_code == 200
    answers = [ask(client, auth, "read", id=item).status_code for _ in range(2)]
    assert answers == [200, 429]
    monkeypatch.setattr(web, "CONFIRM_MINUTES", 0)
    assert ask(client, auth, "read", id=item).status_code == 403
    assert ask(client, auth, "restore", id=item).status_code == 403
    assert vault.get(*WHERE) == "one"


def test_they_move_along_and_wait_in_the_bin(core: Core, client: TestClient, vault: Vault) -> None:
    first = vault.get(*WHERE)
    put(vault, "one")
    put(vault, "two")
    old = vault.versions(*WHERE)
    bearer = mover(core)
    client.cookies.clear()
    assert move(client, bearer).status_code == 200
    there = (NEW["folder"], NEW["name"])
    assert vault.versions(*there) == old
    assert values(vault, there) == ["one", first]
    remover = agent(core, "r", ("security.secret.remove", None), (LIST, None))
    item = client.post(f"{API}/secrets/remove", json=NEW, headers=remover).json()["id"]
    auth = person(core, client, READ, WRITE, LIST)
    assert ask(client, auth, **NEW).status_code == 404
    assert ask(client, auth, "read", id=old[0].id, **NEW).status_code == 404
    client.cookies.clear()
    client.post(f"{API}/bin/{item}/restore", headers=remover)
    assert vault.versions(*there) == old
