"""The daily export of the desired state (ADR 0006 decision 10). Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.cli import main
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import model
from mvd.system.export import export

BASE = "/api/system"


def operator(core: Core) -> dict[str, str]:
    who = core.identities.add(f"op-{len(core.identities.all())}", Kind.PERSON)
    for grant in ({"role": "system-operator"}, {"pattern": "system.machine.manage"}):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def machine(core: Core, client: TestClient, name: str = "server-a") -> None:
    made = client.post(f"{BASE}/machines", json={"name": name}, headers=operator(core))
    assert made.status_code == 201, made.text


def add_route(core: Core, client: TestClient) -> None:
    who = operator(core)
    route = {"domain": "app.example.test", "path": "/", "port": 8080, "access": model.LOCAL_HTTPS}
    body = {"action": "save_route", "route": route, "revision": 0}
    seen = client.post(f"{BASE}/machines/server-a/routes/preview", json=body, headers=who)
    assert seen.status_code == 200, seen.text
    done = client.post(
        f"{BASE}/machines/server-a/routes/apply",
        json={**body, "plan_id": seen.json()["plan_id"]},
        headers=who,
    )
    assert done.status_code == 200, done.text


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core))
    core.store.close()


def test_the_export_holds_the_desired_routes_and_the_import_file(
    world: tuple[Core, TestClient], tmp_path: Path
) -> None:
    core, client = world
    machine(core, client)
    add_route(core, client)
    out = tmp_path / "export"
    done = export(core, out)
    assert done == {"machines": 1, "changed": 5}
    state = json.loads((out / "machines" / "server-a.json").read_text())
    assert state["revision"] == 1
    assert [r["domain"] for r in state["routes"]] == ["app.example.test"]
    caddy = (out / "machines" / "server-a.caddy").read_text()
    assert caddy.startswith("# Managed by MVD")
    assert "app.example.test" in caddy
    assert json.loads((out / "dns.json").read_text()) == {"revision": 0, "zones": {}}
    assert "Do not edit" in (out / "README.md").read_text()


def test_a_second_export_without_changes_changes_nothing(
    world: tuple[Core, TestClient], tmp_path: Path
) -> None:
    core, client = world
    machine(core, client)
    out = tmp_path / "export"
    export(core, out)
    before = {p.name: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert export(core, out)["changed"] == 0
    assert {p.name: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before


def test_a_removed_machine_loses_its_files_and_others_are_left_alone(
    world: tuple[Core, TestClient], tmp_path: Path
) -> None:
    core, client = world
    machine(core, client)
    out = tmp_path / "export"
    export(core, out)
    (out / "machines" / "notes.txt").write_text("kept")
    (out / "machines" / "notes.json").write_text("kept too")
    removed = client.delete(f"{BASE}/machines/server-a", headers=operator(core))
    assert removed.status_code in (200, 204), removed.text
    assert export(core, out) == {"machines": 0, "changed": 3}
    assert sorted(p.name for p in (out / "machines").iterdir()) == ["notes.json", "notes.txt"]


def test_the_command_line_writes_the_export(tmp_path: Path) -> None:
    data = tmp_path / "data"
    build_core(data).store.close()
    out = tmp_path / "export"
    assert main(["system", "export", "--data", str(data), "--out", str(out)]) == 0
    assert (out / "dns.json").is_file()
    assert (out / "machines").is_dir()
