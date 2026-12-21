"""The vault over MCP (plan step 7a): the same actions, scopes, modes and audit as the API.
Synthetic vault fixture only."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.security.service import Settings

ORIGIN = "https://mvd.example.test"
KEY = bytes(range(32))
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"

HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    settings = Settings(directory=directory, key=KEY)
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains, origins=[ORIGIN])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    # The MCP session manager runs only inside the app's lifespan.
    with TestClient(create_app(core), base_url=ORIGIN) as running:
        yield running


def _agent(core: Core, name: str, *grants: dict[str, Any]) -> str:
    who = core.identities.add(name, Kind.AGENT)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=boss, bootstrap=True, **grant)
    return core.identities.issue_token(who.id, "t")[1]


def _rpc(client: TestClient, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    answer = client.post("/mcp", json=body, headers={**HEADERS, "Authorization": f"Bearer {token}"})
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def _call(client: TestClient, token: str, tool: str, **arguments: Any) -> Any:
    return _rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})


def _tools(client: TestClient, token: str) -> set[str]:
    return {t["name"] for t in _rpc(client, token, "tools/list")["tools"]}


def test_the_vault_tools_follow_the_grants(core: Core, client: TestClient) -> None:
    lister = _agent(core, "lister", {"pattern": "security.folder.read", "scope": "vault:demo"})
    names = _tools(client, lister)
    assert {"vault_folders", "vault_items", "vault_search"} <= names
    assert not {"vault_read", "vault_write"} & names
    # A wildcard never reaches a value: reading is risky and needs the exact action.
    wide = _agent(core, "wide", {"pattern": "security.*"})
    assert "vault_read" not in _tools(client, wide)
    reader = _agent(core, "reader", {"pattern": "security.secret.read", "scope": "vault:demo"})
    assert "vault_read" in _tools(client, reader)


def test_an_agent_reads_only_inside_its_folder(core: Core, client: TestClient) -> None:
    token = _agent(core, "reader", {"pattern": "security.secret.read", "scope": "vault:demo"})
    ok = _call(client, token, "vault_read", folder="demo", name="example-service")
    assert ok.get("isError") is not True
    assert ok["structuredContent"]["value"] == "synthetic-value-1"
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("security.secret.read", "ok")
    assert "synthetic-value-1" not in repr(entry)
    sub = _call(client, token, "vault_read", folder="demo/child", name="nested")
    assert sub["structuredContent"]["value"] == "synthetic-value-2"
    other = _call(client, token, "vault_read", folder="infra", name="backup/password")
    assert other["isError"] is True
    assert "synthetic" not in repr(other)
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("security.secret.read", "denied")
    bad = _call(client, token, "vault_read", folder="../demo", name="example-service")
    assert bad["isError"] is True


def test_names_and_search_stay_inside_visible_folders(core: Core, client: TestClient) -> None:
    token = _agent(core, "lister", {"pattern": "security.folder.read", "scope": "vault:demo"})
    folders = _call(client, token, "vault_folders")["structuredContent"]["folders"]
    assert "demo" in folders
    assert "infra" not in folders
    items = _call(client, token, "vault_items", folder="demo")["structuredContent"]["items"]
    assert "example-service" in items
    hidden = _call(client, token, "vault_items", folder="infra")
    assert hidden["isError"] is True
    found = _call(client, token, "vault_search", query="backup")["structuredContent"]
    assert all(item["folder"].startswith("demo") for item in found["items"])


def test_a_write_in_approve_mode_waits_for_a_person(core: Core, client: TestClient) -> None:
    grant = {"pattern": "security.secret.write", "scope": "vault:demo", "mode": Mode.APPROVE}
    token = _agent(core, "writer", grant)
    answer = _call(client, token, "vault_write", folder="demo", name="new-item", secret="s3")
    assert answer["isError"] is True
    assert answer["structuredContent"]["status"] == "approval_required"
    reader = _agent(core, "reader", {"pattern": "security.secret.read", "scope": "vault:demo"})
    missing = _call(client, reader, "vault_read", folder="demo", name="new-item")
    assert missing["isError"] is True


def test_a_free_write_saves_and_create_only_refuses_an_existing_item(
    core: Core, client: TestClient
) -> None:
    token = _agent(
        core,
        "writer",
        {"pattern": "security.secret.write", "scope": "vault:demo"},
        {"pattern": "security.secret.read", "scope": "vault:demo"},
    )
    saved = _call(client, token, "vault_write", folder="demo", name="new-item", secret="s3")
    assert saved["structuredContent"] == {"saved": True}
    read = _call(client, token, "vault_read", folder="demo", name="new-item")
    assert read["structuredContent"]["value"] == "s3"
    again = _call(
        client, token, "vault_write", folder="demo", name="new-item", secret="x", create_only=True
    )
    assert again["isError"] is True
    entry = core.audit.entries()[-1]
    assert "s3" not in repr(entry)


def test_a_read_in_approve_mode_runs_after_a_person_approved(
    core: Core, client: TestClient
) -> None:
    grant = {"pattern": "security.secret.read", "scope": "vault:demo", "mode": Mode.APPROVE}
    token = _agent(core, "reader", grant)
    listed = _rpc(client, token, "tools/list")["tools"]
    schema = next(t["inputSchema"] for t in listed if t["name"] == "vault_read")
    assert "mvd_approval" in schema["properties"]
    asked = _call(client, token, "vault_read", folder="demo", name="example-service")
    assert asked["structuredContent"]["status"] == "approval_required"
    assert "synthetic" not in repr(asked)
    boss = core.identities.by_name("boss")
    assert boss is not None
    core.permissions.grant(
        boss, by=boss, bootstrap=True, pattern="security.secret.read", scope="vault:demo"
    )
    approval = asked["structuredContent"]["approval"]
    core.approvals.decide(approval, boss, approve=True)
    done = _call(
        client, token, "vault_read", folder="demo", name="example-service", mvd_approval=approval
    )
    assert done["structuredContent"]["value"] == "synthetic-value-1"
