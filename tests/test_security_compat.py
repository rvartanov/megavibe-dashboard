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
from mvd.security.vault import Vault, bearer_digest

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


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_an_admin_token_issues_an_agent_token_on_both_sides(
    core: Core, client: TestClient, vault_dir: Path
) -> None:
    body = {"folders": ["demo"], "label": "new agent", "access": "read", "ttl_hours": 2}
    made = call(client, "tokens/create", body, "admin")
    assert made.status_code == 201
    new_id, bearer = made.json()["id"], made.json()["token"]
    assert set(made.json()) == {"id", "token"}
    assert bearer.startswith("sas_")
    read = client.post(
        "/api/v1/get", json={"folder": "demo", "name": "example-service"}, headers=_bearer(bearer)
    )
    assert read.json() == {"value": "synthetic-value-1"}
    other = client.post(
        "/api/v1/get", json={"folder": "infra", "name": "x"}, headers=_bearer(bearer)
    )
    assert other.json() == {"error": "denied"}
    # The Secrets Service tables hold it too, sealed, issued by the admin token.
    rows = {r.id: r for r in Vault(vault_dir, KEY).token_rows()}
    assert rows[new_id].issuer == TOKENS["admin"]["id"]
    assert rows[new_id].folders == ("demo",)
    assert rows[new_id].access == "read"
    assert rows[new_id].expires_at is not None
    assert rows[new_id].digest == bearer_digest(bearer)
    listed = call(client, "tokens/list", {}, "admin").json()["tokens"]
    mine = next(t for t in listed if t["id"] == new_id)
    assert (mine["label"], mine["folder"], mine["revoked"]) == ("new agent", "demo", False)
    assert all(t["kind"] == "agent" for t in listed)  # admin tokens are never listed
    assert any(
        e.action == "security.token.manage" and "token create" in e.target
        for e in core.audit.entries()
    )
    # Revoked on both sides: the bearer stops working and the row carries a fresh seal.
    gone = call(client, "tokens/revoke", {"id": new_id}, "admin")
    assert (gone.status_code, gone.json()) == (200, {"revoked": True})
    again = client.post(
        "/api/v1/get", json={"folder": "demo", "name": "example-service"}, headers=_bearer(bearer)
    )
    assert again.json() == {"error": "denied"}
    rows = {r.id: r for r in Vault(vault_dir, KEY).token_rows()}
    assert rows[new_id].revoked_at is not None
    twice = call(client, "tokens/revoke", {"id": new_id}, "admin")
    assert twice.json() == {"revoked": True}


def test_revoking_an_imported_token_ends_it_in_core(client: TestClient, vault_dir: Path) -> None:
    body = {"folder": "demo", "name": "example-service"}
    assert call(client, "get", body, "read_demo").status_code == 200
    gone = call(client, "tokens/revoke", {"id": TOKENS["read_demo"]["id"]}, "admin")
    assert gone.json() == {"revoked": True}
    assert call(client, "get", body, "read_demo").json() == {"error": "denied"}
    rows = {r.id: r for r in Vault(vault_dir, KEY).token_rows()}
    assert rows[TOKENS["read_demo"]["id"]].revoked_at is not None


def test_a_policy_token_is_issued_with_its_rules(client: TestClient) -> None:
    body = {
        "permissions": {"infra": "read_write", "private": "none"},
        "default_access": "read",
        "label": "policy agent",
        "ttl_hours": 1,
        "confirm_all": True,
    }
    made = call(client, "tokens/create", body, "admin")
    assert made.status_code == 201
    headers = _bearer(made.json()["token"])
    demo = client.post(
        "/api/v1/get", json={"folder": "demo", "name": "example-service"}, headers=headers
    )
    assert demo.json() == {"value": "synthetic-value-1"}
    private = client.post("/api/v1/get", json={"folder": "private", "name": "x"}, headers=headers)
    assert private.json() == {"error": "denied"}
    put = client.post(
        "/api/v1/put", json={"folder": "infra", "name": "n", "value": "v"}, headers=headers
    )
    assert put.json() == {"saved": True}
    listed = call(client, "tokens/list", {}, "admin").json()["tokens"]
    mine = next(t for t in listed if t["id"] == made.json()["id"])
    assert mine["access"] == "per_folder"
    assert mine["default_access"] == "read"
    assert mine["permissions"] == {"infra": "read_write", "private": "none"}


@pytest.mark.parametrize(
    ("body", "answer"),
    [
        (
            {"folders": ["demo"], "label": "x", "access": "read"},
            "ttl_hours_must_be_integer_1_to_720",
        ),
        (
            {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": 0},
            "ttl_hours_must_be_integer_1_to_720",
        ),
        (
            {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": True},
            "ttl_hours_must_be_integer_1_to_720",
        ),
        (
            {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": 721},
            "ttl_hours_must_be_integer_1_to_720",
        ),
        ({"folders": "*", "label": "x", "access": "read", "ttl_hours": 1}, "invalid_request"),
        ({"folders": ["demo"], "label": "x", "access": "all", "ttl_hours": 1}, "invalid_request"),
        ({"folders": ["demo"], "label": " x", "access": "read", "ttl_hours": 1}, "invalid_request"),
        ({"folders": ["../x"], "label": "x", "access": "read", "ttl_hours": 1}, "invalid_request"),
        ({"folders": ["nowhere"], "label": "x", "access": "read", "ttl_hours": 1}, "not_found"),
        (
            {"permissions": {"demo": "none"}, "default_access": None, "label": "x", "ttl_hours": 1},
            "invalid_request",
        ),
        (
            {
                "permissions": {"demo": "read"},
                "default_access": "read",
                "label": "x",
                "ttl_hours": 1,
            },
            "invalid_request",
        ),
        ({"label": "x", "ttl_hours": 1}, "invalid_request"),
    ],
)
def test_token_requests_are_checked_as_there(
    client: TestClient, vault_dir: Path, body: dict[str, Any], answer: str
) -> None:
    before = len(Vault(vault_dir, KEY).token_rows())
    refused = call(client, "tokens/create", body, "admin")
    assert refused.json() == {"error": answer}
    assert len(Vault(vault_dir, KEY).token_rows()) == before


def test_only_a_manager_handles_tokens(core: Core, client: TestClient) -> None:
    from mvd.core.identity import Kind

    for path, body in (("tokens/list", {}), ("tokens/revoke", {"id": "0" * 32})):
        assert call(client, path, body, "read_demo").json() == {"error": "denied"}
        assert call(client, path, body, "admin2").json() == {"error": "denied"}
    assert call(client, "tokens/list", {"x": 1}, "admin").json() == {"error": "invalid_request"}
    missing = call(client, "tokens/revoke", {"id": "0" * 32}, "admin")
    assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})
    bad = call(client, "tokens/revoke", {"id": "nope"}, "admin")
    assert bad.json() == {"error": "invalid_request"}
    admin_row = call(client, "tokens/revoke", {"id": TOKENS["admin"]["id"]}, "admin")
    assert admin_row.json() == {"error": "not_found"}  # admin tokens are not revoked here
    # An MVD manager lists, but only an imported admin token can be named as an issuer.
    who = core.identities.add("native-manager", Kind.AGENT)
    boss = core.identities.add("native-manager-boss", Kind.PERSON)
    core.permissions.grant(who, by=boss, pattern="security.token.manage", bootstrap=True)
    headers = _bearer(core.identities.issue_token(who.id, "t")[1])
    assert client.post("/api/v1/tokens/list", json={}, headers=headers).status_code == 200
    wanted: dict[str, Any] = {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": 1}
    made = client.post("/api/v1/tokens/create", json=wanted, headers=headers)
    assert made.json() == {"error": "denied"}


def test_a_failure_in_core_takes_the_new_row_back(
    core: Core, client: TestClient, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    def broken(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("disk")

    before = len(Vault(vault_dir, KEY).token_rows())
    monkeypatch.setattr(core.permissions, "grant", broken)
    body = {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": 1}
    failed = call(client, "tokens/create", body, "admin")
    assert (failed.status_code, failed.json()) == (503, {"error": "unavailable"})
    assert len(Vault(vault_dir, KEY).token_rows()) == before
    assert core.identities.by_name("vault-" + "0" * 8) is None


def test_a_token_never_outlives_its_issuer(vault_dir: Path) -> None:
    vault = Vault(vault_dir, KEY)
    with pytest.raises(PermissionError):
        vault.issue_token(["demo"], "x", "read", 1, issuer=TOKENS["admin2"]["id"])
    row, _ = vault.issue_token(["demo"], "x", "read", 720, issuer=TOKENS["admin"]["id"])
    assert row.expires_at is not None
    assert row.expires_at - row.created_at == 720 * 3600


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


def test_a_failing_audit_leaves_both_sides_unchanged(
    core: Core, client: TestClient, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    real = core.audit.append

    def append(actor: str, action: str, *rest: Any, **kw: Any) -> Any:
        if action == "security.token.manage":
            raise sqlite3.OperationalError("disk")
        return real(actor, action, *rest, **kw)

    before = {r.id: r.revoked_at for r in Vault(vault_dir, KEY).token_rows()}
    monkeypatch.setattr(core.audit, "append", append)
    body = {"folders": ["demo"], "label": "x", "access": "read", "ttl_hours": 1}
    assert call(client, "tokens/create", body, "admin").json() == {"error": "unavailable"}
    revoke = {"id": TOKENS["read_demo"]["id"]}
    assert call(client, "tokens/revoke", revoke, "admin").json() == {"error": "unavailable"}
    after = {r.id: r.revoked_at for r in Vault(vault_dir, KEY).token_rows()}
    assert after == before
    monkeypatch.setattr(core.audit, "append", real)
    read = call(client, "get", {"folder": "demo", "name": "example-service"}, "read_demo")
    assert read.status_code == 200


GATEWAY = "vault.example.test:8473"
DEVICE = "100.64.0.7"


def _gateway(
    tmp_path: Path, devices: str = DEVICE + "\n", mode: int = 0o600, name: str = "devices"
) -> compat.Gateway:
    path = tmp_path / name
    path.write_text(devices)
    os.chmod(path, mode)
    gateway = compat.parse_gateway([GATEWAY], path)
    assert gateway is not None
    return gateway


def _proxied(**overrides: str | None) -> dict[str, str]:
    """The headers the private gateway (a reverse proxy) sends for a listed device."""
    headers: dict[str, str | None] = {
        "X-Forwarded-For": DEVICE,
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": GATEWAY,
    }
    headers.update(overrides)
    return {k: v for k, v in headers.items() if v is not None}


def test_a_listed_device_reaches_it_through_the_private_gateway(
    core: Core, vault_dir: Path, tmp_path: Path
) -> None:
    gateway = _gateway(tmp_path)
    app = compat.compat_app(core, LISTEN, Settings(directory=vault_dir, key=KEY), gateway)
    proxied = TestClient(app, base_url=f"http://{GATEWAY}", client=("127.0.0.1", 1))
    body = {"folder": "demo", "name": "example-service"}
    answer = call(proxied, "get", body, "read_demo", **_proxied())
    assert answer.status_code == 200, answer.text
    # The plain loopback address keeps working next to it.
    plain = TestClient(app, base_url=f"http://{LISTEN}", client=("127.0.0.1", 1))
    assert call(plain, "get", body, "read_demo").status_code == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"X-Forwarded-For": "100.64.0.99"},  # not a listed device
        {"X-Forwarded-For": None},
        {"X-Forwarded-Proto": "http"},
        {"X-Forwarded-Proto": None},
        {"X-Forwarded-Host": "other.example.test:8473"},
        {"X-Forwarded-Host": None},
        {"X-Forwarded-Port": "8473"},
        {"Forwarded": "for=100.64.0.7"},
        {"Tailscale-Funnel-Request": "1"},
        {"X-Forwarded-For": "not-an-address"},
    ],
)
def test_the_gateway_shape_is_exact(
    core: Core, vault_dir: Path, tmp_path: Path, overrides: dict[str, str | None]
) -> None:
    gateway = _gateway(tmp_path)
    app = compat.compat_app(core, LISTEN, Settings(directory=vault_dir, key=KEY), gateway)
    proxied = TestClient(app, base_url=f"http://{GATEWAY}", client=("127.0.0.1", 1))
    answer = call(
        proxied, "get", {"folder": "demo", "name": "x"}, "read_demo", **_proxied(**overrides)
    )
    assert (answer.status_code, answer.json()) == (403, {"error": "unexpected_origin"})


def test_the_gateway_needs_loopback_a_known_host_and_a_private_device_file(
    core: Core, vault_dir: Path, tmp_path: Path
) -> None:
    body = {"folder": "demo", "name": "example-service"}
    settings = Settings(directory=vault_dir, key=KEY)
    gateway = _gateway(tmp_path)
    app = compat.compat_app(core, LISTEN, settings, gateway)
    remote = TestClient(app, base_url=f"http://{GATEWAY}", client=("10.0.0.5", 1))
    assert call(remote, "get", body, "read_demo", **_proxied()).status_code == 403
    unknown = TestClient(app, base_url="http://other.example.test:8473", client=("127.0.0.1", 1))
    headers = _proxied(**{"X-Forwarded-Host": "other.example.test:8473"})
    assert call(unknown, "get", body, "read_demo", **headers).status_code == 403
    # Without the gateway option, the proxied shape is refused as before.
    plain_app = compat.compat_app(core, LISTEN, settings)
    proxied = TestClient(plain_app, base_url=f"http://{GATEWAY}", client=("127.0.0.1", 1))
    assert call(proxied, "get", body, "read_demo", **_proxied()).status_code == 403
    # A device file others can read is not trusted.
    loose = compat.compat_app(core, LISTEN, settings, _gateway(tmp_path, mode=0o644, name="loose"))
    proxied = TestClient(loose, base_url=f"http://{GATEWAY}", client=("127.0.0.1", 1))
    assert call(proxied, "get", body, "read_demo", **_proxied()).status_code == 403
    # A browser stays refused through the gateway too.
    app_client = TestClient(app, base_url=f"http://{GATEWAY}", client=("127.0.0.1", 1))
    answer = call(app_client, "get", body, "read_demo", Origin="https://example.test", **_proxied())
    assert (answer.status_code, answer.json()) == (403, {"error": "api_client_required"})


@pytest.mark.parametrize(
    ("hosts", "devices"),
    [
        (["vault.example.test:8473"], None),
        ([], Path("/nonexistent")),
        (["vault.example.test"], Path("/x")),
        (["127.0.0.1:8473"], Path("/x")),
        (["VAULT.example.test:8473"], Path("/x")),
        ([f"h{i}.example.test:8473" for i in range(6)], Path("/x")),
        (["vault.example.test:70000"], Path("/x")),
    ],
)
def test_gateway_options_are_checked(hosts: list[str], devices: Path | None) -> None:
    with pytest.raises(compat.GatewayError) as caught:
        compat.parse_gateway(hosts, devices)
    assert caught.value.code in {"both", "too_many", "bad_host"}
    assert compat.parse_gateway([], None) is None
