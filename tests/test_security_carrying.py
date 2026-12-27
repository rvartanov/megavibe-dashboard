"""The vault as an encrypted file (ADR 0026), opened by a reader that MVD did not write.
Synthetic vault fixture only."""

from __future__ import annotations

import base64
import io
import json
import secrets
import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pykeepass import PyKeePass  # type: ignore[import-untyped]
from pykeepass.exceptions import (  # type: ignore[import-untyped]
    CredentialsError,
    HeaderChecksumError,
)
from test_security_places import (
    API,
    LIST,
    READ,
    agent,
    client,
    core,
    person,
    settings,
    vault,
)

from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.security import kdbx
from mvd.security.details import Facts
from mvd.security.service import Settings
from mvd.security.vault import Vault, VaultNotFound

__all__ = ["client", "core", "settings", "vault"]  # fixtures

EXPORT = "security.vault.export"
PHRASE = "a made-up passphrase é"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def opened(raw: bytes, phrase: str = PHRASE) -> Any:
    return PyKeePass(io.BytesIO(raw), password=phrase)


def ask(client: TestClient, auth: dict[str, str], phrase: str = PHRASE) -> Any:
    return client.post(f"{API}/export", json={"passphrase": phrase}, headers=auth)


def test_another_program_opens_the_file() -> None:
    odd = "line one\r\nline two\t<&> é \U0001f511"
    facts = Facts("login", "person-a", "https://a.example.test", "what <it> is for", "2026-05-06")
    entries = [
        kdbx.Entry("a/b", "deep & low", odd, facts, "note\n1"),
        kdbx.Entry("a", "plain", "x" * 65536, Facts()),
        kdbx.Entry("b", "plain", "other", Facts(), "note 2"),
    ]
    found = opened(kdbx.seal(entries, PHRASE, "MVD", NOW))
    assert found.version == (4, 0)
    assert found.encryption_algorithm == "aes256"
    assert found.kdf_algorithm == "argon2id"
    deep = found.find_entries(title="deep & low", first=True)
    assert deep.path == ["a", "b", "deep & low"]
    assert (deep.password, deep.username, deep.url) == (odd, "person-a", "https://a.example.test")
    assert (deep.notes, deep.custom_properties["About"]) == ("note\n1", "what <it> is for")
    assert deep.expires
    assert deep.expiry_time.date().isoformat() == "2026-05-06"
    assert deep.ctime == NOW
    plain = found.find_entries(title="plain")
    assert [(e.path[0], len(e.password), e.expires) for e in plain] == [
        ("a", 65536, False),
        ("b", 5, False),
    ]


def test_larger_than_one_block_and_with_nothing_in_it() -> None:
    noise = base64.b64encode(secrets.token_bytes(48 * 1024)).decode()
    many = [kdbx.Entry("a", str(i), noise[i:], Facts()) for i in range(40)]
    raw = kdbx.seal(many, PHRASE, "MVD", NOW)
    assert len(raw) > 2 * 1024 * 1024
    assert opened(raw).find_entries(title="39", first=True).password == noise[39:]
    assert opened(kdbx.seal([], PHRASE, "MVD", NOW)).entries == []


def test_another_passphrase_or_a_changed_file_does_not_open() -> None:
    entry = kdbx.Entry("a", "name-in-it", "value-in-it", Facts())
    raw = kdbx.seal([entry], PHRASE, "MVD", NOW)
    assert b"name-in-it" not in raw
    assert "value-in-it" not in repr(entry)
    with pytest.raises(CredentialsError):
        opened(raw, PHRASE + "x")
    with pytest.raises(HeaderChecksumError):
        opened(raw[:50] + bytes([raw[50] ^ 1]) + raw[51:])
    assert raw != kdbx.seal([entry], PHRASE, "MVD", NOW)


def test_a_person_takes_along_what_they_may_read(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.ensure_folder("mvd")
    vault.put("mvd", "smtp", "x")
    auth = person(core, client, LIST)
    who = core.identities.by_name("boss")
    assert who is not None
    for pattern in (EXPORT, READ):
        core.permissions.grant(who, by=who, pattern=pattern, scope="vault:demo", bootstrap=True)
    answer = ask(client, auth)
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert answer.headers["cache-control"] == "no-store"
    entries = opened(base64.b64decode(found["file"])).entries
    assert len(entries) == found["items"] > 0
    assert {e.path[0] for e in entries} == {"demo"}
    for entry in entries:
        folder = "/".join(entry.path[:-1])
        assert entry.password == vault.get(folder, entry.title)
    seen = sum(len(vault.names(f)) for f in vault.folders() if f != "mvd")
    assert found["left_out"] == seen - found["items"] > 0

    rows = [e for e in AuditChain(core.store).entries() if e.action == EXPORT]
    assert len(rows) == found["items"]
    assert all(e.target.endswith(" export") and "example" not in e.target for e in rows)
    assert not any(PHRASE in str(e) for e in AuditChain(core.store).entries())


def test_a_damaged_item_does_not_hold_up_the_others(
    core: Core, client: TestClient, vault: Vault, settings: Settings
) -> None:
    auth = person(core, client, LIST, READ, EXPORT)
    before = ask(client, auth).json()
    vault.put("demo", "damaged", "x")
    assert settings.directory is not None
    with sqlite3.connect(settings.directory / "store.sqlite3") as conn:
        conn.execute(
            "UPDATE entries SET value = x'00' WHERE rowid = (SELECT max(rowid) FROM entries)"
        )
    found = ask(client, auth).json()
    assert found["unreadable"] == [{"folder": "demo", "name": "damaged"}]
    assert found["items"] == before["items"]


def test_an_item_that_left_meanwhile_does_not_either(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = person(core, client, LIST, READ, EXPORT)
    get = Vault.get

    def gone(self: Vault, folder: str, name: str) -> str:
        if name == "example-service":
            raise VaultNotFound("item")
        return get(self, folder, name)

    monkeypatch.setattr(Vault, "get", gone)
    answer = ask(client, auth)
    assert answer.status_code == 200
    assert [one["name"] for one in answer.json()["unreadable"]] == ["example-service"]


@pytest.mark.parametrize("missing", [READ, EXPORT])
def test_it_takes_both_rights(core: Core, client: TestClient, vault: Vault, missing: str) -> None:
    answer = ask(client, person(core, client, *({LIST, READ, EXPORT} - {missing})))
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "nothing_to_export"


def test_every_right_by_a_wildcard_is_not_this_right(
    core: Core, client: TestClient, vault: Vault
) -> None:
    assert ask(client, person(core, client, "*", READ)).status_code == 403


def test_not_where_a_read_asks_first(core: Core, client: TestClient, vault: Vault) -> None:
    auth = person(core, client, LIST, EXPORT)
    who = core.identities.by_name("boss")
    assert who is not None
    core.permissions.grant(who, by=who, pattern=READ, bootstrap=True, mode="approve")
    assert ask(client, auth).status_code == 403


def test_it_is_for_a_person_with_a_fresh_passkey(
    core: Core, client: TestClient, vault: Vault
) -> None:
    bearer = agent(core, "agent-a", (LIST, None), (READ, None), (EXPORT, None))
    answer = ask(client, bearer)
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "person_only"
    auth = person(core, client, LIST, READ, EXPORT)
    for sent in ("too short", "\ud800" * 20, 12345678901234567, {"a": "secret-in-it"}, None):
        answer = client.post(
            f"{API}/export",
            content=json.dumps({"passphrase": sent}),
            headers={**auth, "Content-Type": "application/json"},
        )
        assert answer.status_code == 400
        assert set(answer.json()["detail"]) == {"code", "message"}
        assert "too short" not in answer.text
        assert "in-it" not in answer.text
    for kind in ("application/json", "text/plain"):
        for raw in ('"secret-in-it"', '["secret-in-it"]', '{"passphrase": "secret-in"'):
            headers = {**auth, "Content-Type": kind}
            answer = client.post(f"{API}/export", content=raw, headers=headers)
            assert answer.status_code in (400, 422)
            assert "secret" not in answer.text
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = '2020-01-01T00:00:00+00:00'")
    answer = ask(client, auth)
    assert answer.status_code == 403
    assert "passkey" in str(answer.json()["detail"])
