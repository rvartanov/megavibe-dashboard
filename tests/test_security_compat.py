"""The Secrets Service ``/api/v1`` on its old address: same bodies, same answers."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import security
from mvd.app import DOMAINS, build_core
from mvd.core.context import Core
from mvd.security import compat
from mvd.security.importer import run_import
from mvd.security.service import Settings
from mvd.security.vault import Vault

FIXTURES = Path(__file__).parent / "fixtures" / "security"
KEY = bytes(range(32))
TOKENS = json.loads((FIXTURES / "ss-vault-v3.json").read_text())["tokens"]
LISTEN = "127.0.0.1:18471"


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURES / "ss-vault-v3.sqlite3", directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return directory


@pytest.fixture
def core(tmp_path: Path, vault_dir: Path) -> Iterator[Core]:
    settings = Settings(directory=vault_dir, key=KEY)
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains)
    run_import(built, Vault(vault_dir, KEY), apply=True)
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core, vault_dir: Path) -> TestClient:
    app = compat.compat_app(core, LISTEN, Settings(directory=vault_dir, key=KEY))
    return TestClient(app, base_url=f"http://{LISTEN}", client=("127.0.0.1", 50000))


def call(client: TestClient, path: str, body: Any, token: str | None = None, **headers: str) -> Any:
    if token is not None:
        headers["Authorization"] = f"Bearer {TOKENS[token]['token']}"
    return client.post(f"/api/v1/{path}", json=body, headers=headers)


def test_a_token_reads_where_it_did(client: TestClient) -> None:
    ok = call(client, "get", {"folder": "demo", "name": "example-service"}, "read_demo")
    assert (ok.status_code, ok.json()) == (200, {"value": "synthetic-value-1"})
    sub = call(client, "get", {"folder": "demo/child", "name": "nested"}, "read_demo")
    assert sub.json() == {"value": "synthetic-value-2"}
    other = call(client, "get", {"folder": "infra", "name": "backup/password"}, "read_demo")
    assert (other.status_code, other.json()) == (403, {"error": "denied"})
    missing = call(client, "get", {"folder": "demo", "name": "nothing-here"}, "read_demo")
    assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})
    unknown = call(client, "get", {"folder": "nowhere", "name": "x"}, "read_demo")
    assert unknown.json() == {"error": "denied"}


def test_writing_and_its_audit(core: Core, client: TestClient, vault_dir: Path) -> None:
    put = call(client, "put", {"folder": "demo", "name": "new", "value": "v1"}, "policy")
    assert put.status_code == 403  # the policy reads demo, it does not write there
    put = call(client, "put", {"folder": "infra", "name": "new", "value": "v1"}, "policy")
    assert (put.status_code, put.json()) == (200, {"saved": True})
    assert Vault(vault_dir, KEY).get("infra", "new") == "v1"
    targets = [e.target for e in core.audit.entries() if e.action == "security.secret.write"]
    assert any(t.startswith("vault:infra") for t in targets)
    assert all("v1" not in t for t in targets)


def test_a_policy_none_rule_still_denies(client: TestClient) -> None:
    denied = call(client, "get", {"folder": "private", "name": "x"}, "policy")
    assert denied.json() == {"error": "denied"}


def test_revoked_and_unknown_tokens_are_denied(client: TestClient) -> None:
    body = {"folder": "demo", "name": "example-service"}
    assert call(client, "get", body, "revoked").json() == {"error": "denied"}
    fake = call(client, "get", body, Authorization="Bearer sas_" + "x" * 43)
    assert (fake.status_code, fake.json()) == (403, {"error": "denied"})
    none = call(client, "get", body)
    assert (none.status_code, none.json()) == (401, {"error": "token_required"})
    basic = call(client, "get", body, Authorization="Basic abc")
    assert basic.status_code == 401


def test_requests_are_read_strictly(client: TestClient) -> None:
    headers = {"Authorization": f"Bearer {TOKENS['read_demo']['token']}"}
    extra = call(client, "get", {"folder": "demo", "name": "x", "more": 1}, "read_demo")
    assert (extra.status_code, extra.json()) == (400, {"error": "invalid_request"})
    duplicate = client.post(
        "/api/v1/get",
        content=b'{"folder":"demo","folder":"infra","name":"x"}',
        headers={**headers, "Content-Type": "application/json"},
    )
    assert duplicate.status_code == 400
    form = client.post("/api/v1/get", data={"folder": "demo", "name": "x"}, headers=headers)
    assert form.status_code == 400
    assert call(client, "nope", {}, "read_demo").json() == {"error": "not_found"}


def test_only_a_plain_loopback_client_on_the_old_address(core: Core, vault_dir: Path) -> None:
    app = compat.compat_app(core, LISTEN, Settings(directory=vault_dir, key=KEY))
    body = {"folder": "demo", "name": "example-service"}
    for client, headers in (
        (TestClient(app, base_url=f"http://{LISTEN}", client=("10.0.0.5", 1)), {}),
        (TestClient(app, base_url="http://127.0.0.1:9999", client=("127.0.0.1", 1)), {}),
        (
            TestClient(app, base_url=f"http://{LISTEN}", client=("127.0.0.1", 1)),
            {"X-Forwarded-For": "192.0.2.1"},
        ),
    ):
        answer = call(client, "get", body, "read_demo", **headers)
        assert (answer.status_code, answer.json()) == (403, {"error": "unexpected_origin"})
    browser = TestClient(app, base_url=f"http://{LISTEN}", client=("127.0.0.1", 1))
    answer = call(browser, "get", body, "read_demo", Origin="https://example.test")
    assert (answer.status_code, answer.json()) == (403, {"error": "api_client_required"})


def test_search_like_the_secrets_service(client: TestClient) -> None:
    agent = call(client, "search", {"query": "example"}, "read_demo").json()
    assert agent["items"] == [{"folder": "demo", "name": "example-service"}]
    admin = call(client, "search", {"query": "demo"}, "admin").json()
    assert admin["items"] == []
    assert "demo" in admin["folders"]
    assert call(client, "search", {"query": "x"}, "revoked").json() == {"error": "denied"}


def test_folders(client: TestClient, vault_dir: Path) -> None:
    listed = call(client, "folders/list", {}, "admin")
    assert listed.json()["folders"] == Vault(vault_dir, KEY).folders()
    assert call(client, "folders/list", {}, "read_demo").json() == {"error": "denied"}
    # An agent token makes a subfolder of a folder it writes, never a top-level one.
    sub = call(client, "folders/create", {"name": "infra/new"}, "policy")
    assert (sub.status_code, sub.json()) == (201, {"created": True})
    top = call(client, "folders/create", {"name": "top"}, "policy")
    assert top.json() == {"error": "denied"}
    reader = call(client, "folders/create", {"name": "demo/new"}, "read_demo")
    assert reader.json() == {"error": "denied"}
    made = call(client, "folders/create", {"name": "top"}, "admin")
    assert made.status_code == 201
    again = call(client, "folders/create", {"name": "top"}, "admin")
    assert (again.status_code, again.json()) == (400, {"error": "invalid_request"})


def test_a_native_token_needs_folder_creation_on_the_parent(core: Core, client: TestClient) -> None:
    from mvd.core.identity import Kind

    who = core.identities.add("native-writer", Kind.AGENT)
    boss = core.identities.add("native-boss", Kind.PERSON)
    core.permissions.grant(
        who, by=boss, pattern="security.secret.write", scope="vault:infra", bootstrap=True
    )
    token = core.identities.issue_token(who.id, "t")[1]
    headers = {"Authorization": f"Bearer {token}"}
    refused = client.post("/api/v1/folders/create", json={"name": "infra/n"}, headers=headers)
    assert refused.json() == {"error": "denied"}
    core.permissions.grant(
        who, by=boss, pattern="security.folder.create", scope="vault:infra", bootstrap=True
    )
    made = client.post("/api/v1/folders/create", json={"name": "infra/n"}, headers=headers)
    assert made.status_code == 201


def test_a_narrow_manager_token_sees_only_folder_names_it_may_read(
    core: Core, client: TestClient
) -> None:
    from mvd.core.identity import Kind

    who = core.identities.add("narrow-manager", Kind.AGENT)
    boss = core.identities.add("narrow-boss", Kind.PERSON)
    core.permissions.grant(who, by=boss, pattern="security.token.manage", bootstrap=True)
    headers = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    listed = client.post("/api/v1/folders/list", json={}, headers=headers)
    assert listed.json() == {"folders": []}
    found = client.post("/api/v1/search", json={"query": "demo"}, headers=headers)
    assert found.json()["folders"] == []
    core.permissions.grant(
        who, by=boss, pattern="security.folder.read", scope="vault:demo", bootstrap=True
    )
    listed = client.post("/api/v1/folders/list", json={}, headers=headers)
    assert listed.json() == {"folders": ["demo", "demo/child"]}


def test_token_management_waits_for_its_own_change(client: TestClient) -> None:
    answer = call(client, "tokens/list", {"x": 1}, "admin")
    assert (answer.status_code, answer.json()) == (503, {"error": "unavailable"})


def test_the_address_is_the_loopback_with_a_port() -> None:
    assert compat.parse_listen("127.0.0.1:8471") == ("127.0.0.1", 8471)
    for bad in ("0.0.0.0:8471", "localhost:8471", "127.0.0.1", "127.0.0.1:0", "[::1]:8471"):
        with pytest.raises(ValueError, match=r"127\.0\.0\.1"):
            compat.parse_listen(bad)


def test_serve_refuses_another_compat_address(tmp_path: Path) -> None:
    from mvd.cli import EXIT_UNREADABLE, main

    args = ["serve", "--data", str(tmp_path / "d"), "--vault-compat", "0.0.0.0:8471"]
    assert main(args, {"MVD_LANG": "en"}) == EXIT_UNREADABLE


def test_serve_stops_when_the_old_port_is_still_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import socket

    from mvd.cli import EXIT_UNREADABLE, main

    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.bind(("127.0.0.1", 0))
    held.listen()
    try:
        port = held.getsockname()[1]
        args = ["serve", "--data", str(tmp_path / "d"), "--vault-compat", f"127.0.0.1:{port}"]
        assert main(args, {"MVD_LANG": "en"}) == EXIT_UNREADABLE
        assert "could not start" in capsys.readouterr().err
    finally:
        held.close()
