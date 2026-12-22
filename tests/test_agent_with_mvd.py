"""mvd-agent against the real MVD app (in-process): enrol with a one-time code, then report;
the report the agent builds passes the server's strict shape. Synthetic data only."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvd_agent import apply, cli, collect
from mvd_agent.client import AgentError
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import web_machines

LOCAL = "local.example.test"  # its certificate does not verify


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    client = TestClient(create_app(core))

    def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        answer = client.request(method, path, json=body, headers=headers)
        if answer.status_code >= 400:
            raise AgentError("error.http", status=answer.status_code, code="")
        return answer.json()

    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(
        collect,
        "caddy_config",
        lambda admin: {
            "apps": {
                "http": {
                    "servers": {
                        "s": {
                            "routes": [
                                {
                                    "match": [{"host": ["app.example.test", LOCAL]}],
                                    "handle": [
                                        {
                                            "handler": "reverse_proxy",
                                            "upstreams": [{"dial": "127.0.0.1:8080"}],
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                }
            }
        },
    )
    monkeypatch.setattr(
        collect, "listeners", lambda: [{"bind": "127.0.0.1", "port": 8080, "process": None}]
    )
    monkeypatch.setattr(
        collect,
        "certificate",
        lambda host: {
            "host": host,
            "issuer": "Example CA",
            "not_before": "2026-12-01T00:00:00+00:00",
            "not_after": "2027-03-01T00:00:00+00:00",
            "verified": "local" not in host,
        },
    )
    yield core, client
    core.store.close()


def code_for(core: Core, client: TestClient) -> str:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="system.machine.manage")
    token = core.identities.issue_token(who.id, "t")[1]
    made = client.post(
        "/api/system/machines",
        json={"name": "server-a"},
        headers=strong_headers(core, token),
    )
    return str(made.json()["code"])


def test_enrol_then_report_once(
    world: tuple[Core, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    token_file = tmp_path / "agent-token"
    monkeypatch.setattr("sys.stdin", io.StringIO(code_for(core, client) + "\n"))
    url = "https://mvd.example.test"
    assert (
        cli.main(["enrol", "--url", url, "--machine", "server-a", "--token-file", str(token_file)])
        == 0
    )
    assert token_file.stat().st_mode & 0o777 == 0o600
    # A second enrol refuses to overwrite the token.
    assert (
        cli.main(["enrol", "--url", url, "--machine", "server-a", "--token-file", str(token_file)])
        == 1
    )
    assert cli.main(["report", "--url", url, "--token-file", str(token_file), "--once"]) == 0
    with core.store.reading() as conn:
        (stored,) = conn.execute("SELECT report FROM system_machine").fetchone()
    assert "app.example.test" in stored
    assert "Example CA" in stored
    assert [c["verified"] for c in json.loads(stored)["certificates"]] == [True, False]


class FirstCertificate(web_machines.Strict):
    """A certificate as the first MVD with machines knew it."""

    host: str
    issuer: str | None = None
    not_after: str | None = None


class FirstReport(web_machines.Report):
    certificates: list[FirstCertificate]  # type: ignore[assignment]


def test_an_older_mvd_still_gets_the_report(
    world: tuple[Core, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    monkeypatch.setattr(web_machines, "Report", FirstReport)
    token_file = tmp_path / "agent-token"
    monkeypatch.setattr("sys.stdin", io.StringIO(code_for(core, client) + "\n"))
    url = "https://mvd.example.test"
    cli.main(["enrol", "--url", url, "--machine", "server-a", "--token-file", str(token_file)])
    assert cli.main(["report", "--url", url, "--token-file", str(token_file), "--once"]) == 0
    with core.store.reading() as conn:
        (stored,) = conn.execute("SELECT report FROM system_machine").fetchone()
    report = json.loads(stored)
    assert report["listeners"]  # nothing else is lost
    # To that MVD a date meant a verified certificate, so an unverified one stays unknown.
    assert report["certificates"] == [
        {
            "host": "app.example.test",
            "issuer": "Example CA",
            "not_after": "2027-03-01T00:00:00+00:00",
        },
        {"host": LOCAL, "issuer": None, "not_after": None},
    ]


@pytest.mark.parametrize(
    ("status", "calls"), [(400, 2), (422, 2), (401, 1), (403, 1), (429, 1), (500, 1)]
)
def test_only_a_refused_shape_is_sent_again_and_only_once(
    monkeypatch: pytest.MonkeyPatch, status: int, calls: int
) -> None:
    sent: list[Any] = []

    def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        sent.append(body)
        raise AgentError("error.http", status=status, code="")

    monkeypatch.setattr(cli, "call", call)
    cert = {"host": LOCAL, "issuer": "x", "not_before": "a", "not_after": "b", "verified": True}
    with pytest.raises(AgentError):
        cli.send_report("https://mvd.example.test", {"certificates": [cert]}, "t")
    assert len(sent) == calls
    assert sent[0] == {"certificates": [cert]}  # the full report first, unchanged


def test_the_agent_applies_the_routes_and_mvd_records_it(
    world: tuple[Core, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    token_file = tmp_path / "agent-token"
    monkeypatch.setattr("sys.stdin", io.StringIO(code_for(core, client) + "\n"))
    url = "https://mvd.example.test"
    cli.main(["enrol", "--url", url, "--machine", "server-a", "--token-file", str(token_file)])
    who = core.identities.add("operator", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="system-operator")
    auth = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    change = {
        "action": "save_route",
        "route": {"domain": "app.example.test", "port": 8080, "access": "local_https"},
        "revision": 0,
    }
    base = "/api/system/machines/server-a/routes"
    plan = client.post(f"{base}/preview", json=change, headers=auth).json()
    assert (
        client.post(
            f"{base}/apply", json={**change, "plan_id": plan["plan_id"]}, headers=auth
        ).status_code
        == 200
    )
    monkeypatch.setattr(apply, "probe_route", lambda route: True)  # no Caddy listens here
    caddy = tmp_path / "caddy"
    caddy.write_text("#!/bin/sh\nexit 0\n")
    caddy.chmod(0o755)
    managed = tmp_path / "mvd.d" / "mvd.caddy"
    managed.parent.mkdir()
    args = ["report", "--url", url, "--token-file", str(token_file), "--once"]
    args += ["--caddy", str(caddy), "--managed-file", str(managed)]
    args += ["--caddyfile", str(tmp_path / "Caddyfile")]
    assert cli.main(args) == 0
    assert managed.read_text() == plan["file"]
    shown = client.get(base, headers=auth).json()
    assert shown["applied_revision"] == 1
    assert shown["paused"] is False


def test_the_agent_measures_the_checks_of_its_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "monitoring.toml"
    registry.write_text(
        '[[system]]\nid = "server-a"\nkind = "machine"\n'
        '[[check]]\nid = "server-a.disk"\nsystem = "server-a"\ntype = "disk"\nvia = "server-a"\n'
    )
    core = build_core(tmp_path / "data", monitoring_registry=registry)
    client = TestClient(create_app(core))

    def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code < 400, answer.text
        return answer.json()

    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(collect, "caddy_config", lambda admin: None)
    token_file = tmp_path / "agent-token"
    monkeypatch.setattr("sys.stdin", io.StringIO(code_for(core, client) + "\n"))
    url = "https://mvd.example.test"
    cli.main(["enrol", "--url", url, "--machine", "server-a", "--token-file", str(token_file)])
    assert cli.main(["report", "--url", url, "--token-file", str(token_file), "--once"]) == 0
    with core.store.reading() as conn:
        (stored,) = conn.execute("SELECT body FROM monitoring_observation").fetchone()
    assert "agent.disk" in stored
    core.store.close()
