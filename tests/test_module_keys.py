"""A module that reads one key from the vault with a role of its own, from the yes to the end of
the right (ADR 0030). A made-up module and the synthetic vault fixture only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_agent_tokens import _admin, _service
from test_modules import Module, add, module
from test_security_places import API, ITEM, LIST, READ, read, settings, vault

from mvd import security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.modules.service import MANAGE
from mvd.security.actions import item_scope
from mvd.security.service import Settings
from mvd.security.vault import Vault

__all__ = ["module", "settings", "vault"]  # fixtures

MVD = "https://mvd.example.test"
ROLE = "sample-itself"
OTHER = {"folder": ITEM["folder"], "name": "other"}


@pytest.fixture
def core(tmp_path: Path, settings: Settings) -> Iterator[Core]:
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains, origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core, vault: Vault) -> Iterator[TestClient]:
    vault.put(ITEM["folder"], ITEM["name"], "made-up-1")
    vault.put(OTHER["folder"], OTHER["name"], "made-up-other")
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def boss(core: Core, client: TestClient, module: Module) -> dict[str, str]:
    """The maintainer, with the module approved and its role named."""
    admin = _admin(core)
    for pattern in (MANAGE, READ, "core.role.manage"):
        if not core.permissions.allowed(admin, pattern):
            core.permissions.grant(admin, by=admin, bootstrap=True, pattern=pattern)
    _service(core, client, "sample")
    core.roles.create_role(ROLE, by=admin)
    headers = strong_headers(core, core.identities.issue_token(admin.id, "t")[1])
    assert add(client, headers, role=ROLE).status_code == 201
    return headers


@pytest.fixture
def key(core: Core) -> tuple[str, dict[str, str]]:
    """The id of the token in the file of the module, and the headers the module sends."""
    role = core.roles.role_by_name(ROLE) or core.roles.create_role(ROLE, by=_admin(core))
    who = core.identities.add("sample-program", Kind.AGENT)
    filled = core.roles.assign(role.id, by=_admin(core), principal=who)
    made = core.identities.issue_token(who.id, "role", assignment=filled.id)
    return made[0], {"Authorization": f"Bearer {made[1]}"}


def give(core: Core, client: TestClient, boss: dict[str, str], scope: str) -> str:
    """What "Let a role reach this" on the page of the item gives; the id of the read right."""
    role = core.roles.role_by_name(ROLE)
    assert role is not None
    for pattern in (LIST, READ):
        body = {"pattern": pattern, "scope": scope}
        made = client.post(f"/api/core/estate/roles/{role.id}/grants", json=body, headers=boss)
        assert made.status_code == 201, made.text
    return str(made.json()["id"])


def status(client: TestClient, auth: dict[str, str], ref: dict[str, str] = ITEM) -> int:
    return int(read(client, auth, ref).status_code)


def test_one_key_from_the_yes_to_the_end_of_the_right(
    core: Core,
    client: TestClient,
    vault: Vault,
    boss: dict[str, str],
    key: tuple[str, dict[str, str]],
) -> None:
    _, auth = key
    scope = item_scope(ITEM["folder"], vault.item_mark(ITEM["folder"], ITEM["name"]))
    # Approved, with a role of its own: that alone opens nothing.
    assert status(client, auth) == 403
    grant = give(core, client, boss, scope)
    answer = read(client, auth)
    assert (answer.status_code, answer.json()) == (200, {"value": "made-up-1"})
    # Only this one: not the next item, its name, or whether an item is there.
    assert status(client, auth, OTHER) == 403
    assert status(client, auth, {"folder": ITEM["folder"], "name": "not-there"}) == 403
    listed = client.get(f"{API}/folders/{ITEM['folder']}/items", headers=auth)
    assert ITEM["name"] in listed.text
    assert OTHER["name"] not in listed.text
    # Another value is there at the next read.
    vault.put(ITEM["folder"], ITEM["name"], "made-up-2")
    assert read(client, auth).json() == {"value": "made-up-2"}
    core.permissions.revoke(grant)
    assert status(client, auth) == 403


def test_the_log_has_who_and_the_mark_and_never_the_name_or_the_value(
    core: Core,
    client: TestClient,
    vault: Vault,
    boss: dict[str, str],
    key: tuple[str, dict[str, str]],
) -> None:
    _, auth = key
    scope = item_scope(ITEM["folder"], vault.item_mark(ITEM["folder"], ITEM["name"]))
    other = item_scope(OTHER["folder"], vault.item_mark(OTHER["folder"], OTHER["name"]))
    give(core, client, boss, scope)
    assert status(client, auth) == 200
    assert status(client, auth, OTHER) == 403
    found: list[Any] = [e for e in core.audit.entries() if e.action == READ]
    assert {e.target for e in found} == {f"{scope} read", f"{other} read"}
    assert all(f"role:{ROLE}" in e.actor and "sample-program" in e.actor for e in found)
    assert {e.outcome for e in found if e.target == f"{scope} read"} == {"ok"}
    assert "ok" not in {e.outcome for e in found if e.target == f"{other} read"}
    whole = str(found)
    for secret in ("made-up", ITEM["name"], OTHER["name"]):
        assert secret not in whole


def test_turned_off_looks_like_a_token_that_ended(
    core: Core,
    client: TestClient,
    vault: Vault,
    boss: dict[str, str],
    key: tuple[str, dict[str, str]],
) -> None:
    """Why a module keeps what it has for a while after a 401, and does not forget at once."""
    token, auth = key
    give(
        core,
        client,
        boss,
        item_scope(ITEM["folder"], vault.item_mark(ITEM["folder"], ITEM["name"])),
    )
    assert client.post("/api/modules/sample/disable", headers=boss).status_code == 200
    off = read(client, auth)
    assert off.status_code == 401
    assert client.post("/api/modules/sample/enable", headers=boss).status_code == 200
    assert status(client, auth) == 200
    core.identities.revoke_token(token)
    ended = read(client, auth)
    assert (ended.status_code, ended.json()) == (off.status_code, off.json())
