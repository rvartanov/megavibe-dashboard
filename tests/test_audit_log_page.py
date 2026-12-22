"""The Log page's core routes: audit paging and filters, verify, approval history."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind

MVD = "https://mvd.example.test"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=MVD)


def _token(core: Core, name: str, *patterns: str) -> str:
    who = core.identities.add(name, Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return core.identities.issue_token(who.id, "test")[1]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_audit_pages_back_and_filters(core: Core, client: TestClient) -> None:
    reader = _token(core, "reader", "core.audit.read")
    for n in range(5):
        core.audit.append("agent-a", f"security.secret.read{n % 2}", f"item={n}", "ok")
    core.audit.append("Person-B via x", "core.role.manage", "role=r", "denied")

    first = client.get("/api/core/audit?limit=3", headers=_auth(reader)).json()
    assert [e["seq"] for e in first] == sorted((e["seq"] for e in first), reverse=True)
    older = client.get(
        f"/api/core/audit?limit=3&before={first[-1]['seq']}", headers=_auth(reader)
    ).json()
    assert older
    assert max(e["seq"] for e in older) < first[-1]["seq"]

    by_actor = client.get("/api/core/audit?actor=person-b", headers=_auth(reader)).json()
    assert [e["actor"] for e in by_actor] == ["Person-B via x"]
    by_action = client.get(
        "/api/core/audit?action=security.secret.read1", headers=_auth(reader)
    ).json()
    assert {e["target"] for e in by_action} == {"item=1", "item=3"}


def test_audit_time_bounds_take_an_offset(core: Core, client: TestClient) -> None:
    reader = _token(core, "reader", "core.audit.read")
    core.audit.append("agent-a", "x.y", "t", "ok")
    now = core.audit.recent(1)[0].time
    later = client.get(
        "/api/core/audit", params={"from": "2999-01-01T00:00:00+01:00"}, headers=_auth(reader)
    )
    assert later.status_code == 200
    assert later.json() == []
    until = client.get("/api/core/audit", params={"to": now}, headers=_auth(reader)).json()
    assert all(e["time"] < now for e in until)
    naive = client.get(
        "/api/core/audit", params={"from": "2026-12-21T00:00:00"}, headers=_auth(reader)
    )
    assert naive.status_code == 400


def test_verify_checks_the_chain_and_is_remembered(core: Core, client: TestClient) -> None:
    reader = _token(core, "reader", "core.audit.read")
    assert client.get("/api/core/audit/verify", headers=_auth(reader)).json() == {}
    core.audit.append("agent-a", "x.y", "t", "ok")
    result = client.post("/api/core/audit/verify", headers=_auth(reader)).json()
    assert result["ok"] is True
    assert result["count"] >= 1
    assert result["problems"] == []
    assert client.get("/api/core/audit/verify", headers=_auth(reader)).json() == result


def test_the_log_routes_need_audit_read(core: Core, client: TestClient) -> None:
    nobody = _token(core, "nobody")
    for method, path in (
        ("get", "/api/core/audit?actor=x"),
        ("get", "/api/core/audit/verify"),
        ("post", "/api/core/audit/verify"),
        ("get", "/api/core/approvals/history"),
    ):
        assert getattr(client, method)(path, headers=_auth(nobody)).status_code == 403


def test_approval_history_shows_decided_and_expired_not_open(
    core: Core, client: TestClient
) -> None:
    reader = _token(core, "reader", "core.audit.read")
    agent = core.identities.add("agent-a", Kind.AGENT)
    with core.store.transaction() as conn:
        for approval_id, state, expires in (
            ("ap_open", "pending", "2999-01-01T00:00:00+00:00"),
            ("ap_old", "pending", "2000-01-01T00:00:00+00:00"),
            ("ap_yes", "approved", "2999-01-01T00:00:00+00:00"),
        ):
            conn.execute(
                "INSERT INTO approval (id, principal, actor, action, summary, status,"
                " created_at, expires_at, digest) VALUES (?, ?, 'agent-a', 'x.y', 's', ?,"
                " ?, ?, 'd')",
                (
                    approval_id,
                    agent.id,
                    state,
                    f"2026-12-2{len(approval_id)}T00:00:00+00:00",
                    expires,
                ),
            )
    found = client.get("/api/core/approvals/history", headers=_auth(reader)).json()
    assert {a["id"]: a["status"] for a in found} == {"ap_old": "expired", "ap_yes": "approved"}
