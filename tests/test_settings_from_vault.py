"""Settings, "Choose from the vault": a secret setting becomes a copy of an item in the vault."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_security_api import agent, client, core, vault_dir

from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.security.service import Service, Settings
from mvd.security.vault import Vault

__all__ = ["client", "core", "vault_dir"]
URL = "/api/security/secrets/use"
KEY = "concierge.ai.anthropic_key"
PLAIN = "synthetic-plain-value-7f3a"
READ, MANAGE = "security.secret.read", "core.settings.manage"


@pytest.fixture
def vault(vault_dir: object) -> Vault:
    found = Service(Settings(directory=vault_dir, key=bytes(range(32)))).vault()  # type: ignore[arg-type]
    found.create_folder("keys")
    found.put("keys", "provider", PLAIN)
    return found


def _person(core: Core, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add("person-a", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def _body(**other: str) -> dict[str, str]:
    return {"folder": "keys", "name": "provider", "setting": KEY, **other}


def test_a_setting_becomes_a_copy(core: Core, client: TestClient, vault: Vault) -> None:
    who = _person(core, {"pattern": READ, "scope": "vault:keys"}, {"pattern": MANAGE})
    answer = client.post(URL, json=_body(), headers=who)
    assert answer.status_code == 200, answer.text
    assert (answer.json()["key"], answer.json()["present"]) == (KEY, True)
    assert PLAIN not in answer.text
    assert core.settings.secret(KEY) == PLAIN
    said = [(e.action, e.outcome) for e in core.audit.entries() if e.actor == "person:person-a"]
    assert (READ, "ok") in said
    assert (MANAGE, "ok") in said
    assert all(PLAIN not in e.target for e in core.audit.entries())


@pytest.mark.parametrize(
    "grants",
    [
        ({"pattern": MANAGE},),
        ({"pattern": READ, "scope": "vault:keys"},),
        ({"pattern": READ, "scope": "vault:demo"}, {"pattern": MANAGE}),
    ],
)
def test_both_rights_are_needed(
    core: Core, client: TestClient, vault: Vault, grants: tuple[dict[str, str], ...]
) -> None:
    refused = client.post(URL, json=_body(), headers=_person(core, *grants))
    assert refused.status_code in (403, 404)
    assert not core.settings.resolved(KEY).present
    if grants[0]["pattern"] == READ and len(grants) == 1:  # not read for nothing
        assert READ not in [e.action for e in core.audit.entries() if e.outcome == "ok"]


def test_a_sign_in_as_recent_as_for_showing_it(
    core: Core, client: TestClient, vault: Vault
) -> None:
    who = _person(core, {"pattern": READ}, {"pattern": MANAGE})
    started = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = ?", (started,))
    assert client.post(URL, json=_body(), headers=who).status_code == 403
    assert not core.settings.resolved(KEY).present


def test_not_with_a_token(core: Core, client: TestClient, vault: Vault) -> None:
    who = agent(core, "agent-a", {"pattern": READ}, {"pattern": MANAGE})
    assert client.post(URL, json=_body(), headers=who).status_code == 403
    assert not core.settings.resolved(KEY).present


@pytest.mark.parametrize(
    ("other", "status"),
    [
        ({"setting": "concierge.ai.model"}, 400),
        ({"setting": "nothing.here.at_all"}, 404),
        ({"folder": "mvd"}, 409),
        ({"name": "nothing"}, 404),
    ],
)
def test_what_does_not_fit(
    core: Core, client: TestClient, vault: Vault, other: dict[str, str], status: int
) -> None:
    who = _person(core, {"pattern": READ}, {"pattern": MANAGE})
    assert client.post(URL, json=_body(**other), headers=who).status_code == status
    assert not core.settings.resolved(KEY).present
