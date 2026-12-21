"""Renewing agent tokens (issue #101). Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import IdentityError, Kind, Principal

MVD = "https://mvd.example.test"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _agent(core: Core, days: int = 20) -> tuple[Principal, str, str, str]:
    """An agent connected to role-a: ``(agent, assignment, token_id, token)``."""
    admin = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.manage")
    role = core.roles.create_role("role-a", by=admin)
    agent, assignment, token = core.roles.connect(role.id, "agent-a", by=admin, days=days)
    assert token is not None
    found = core.identities.lookup(token)
    assert found is not None
    return agent, assignment.id, found[0], token


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_renewal_keeps_the_reach_and_ends_the_old_token(core: Core) -> None:
    agent, assignment, token_id, old = _agent(core)
    new_id, new, expires = core.identities.rotate_token(token_id, grace=timedelta(0))
    assert new != old
    assert core.identities.lookup(old) is None
    found = core.identities.lookup(new)
    assert found is not None
    assert found[0] == new_id
    assert found[1].id == agent.id
    assert found[1].assignment == assignment  # same role, so the same grants
    # Same lifetime as the old token was issued for.
    assert timedelta(days=19) < expires - datetime.now(UTC) <= timedelta(days=20)


def test_the_old_token_works_through_the_grace_period(core: Core) -> None:
    _, _, token_id, old = _agent(core)
    core.identities.rotate_token(token_id, grace=timedelta(hours=1))
    assert core.identities.lookup(old) is not None


def test_a_token_is_renewed_once(core: Core) -> None:
    _, _, token_id, _ = _agent(core)
    core.identities.rotate_token(token_id, grace=timedelta(hours=1))
    with pytest.raises(IdentityError):
        core.identities.rotate_token(token_id, grace=timedelta(hours=1))


def test_revoked_tokens_and_ended_assignments_renew_nothing(core: Core) -> None:
    _, assignment, token_id, _ = _agent(core)
    admin = core.identities.by_name("admin")
    assert admin is not None
    core.roles.end_assignment(assignment, by=admin)
    with pytest.raises(IdentityError):
        core.identities.rotate_token(token_id, grace=timedelta(0))


def test_an_agent_renews_its_own_token_near_the_end(core: Core, client: TestClient) -> None:
    agent, _, token_id, old = _agent(core, days=20)
    info = client.get("/api/core/token", headers=_bearer(old))
    assert info.status_code == 200
    assert info.json()["id"] == token_id
    assert info.json()["renewable_from"] is not None
    renewed = client.post("/api/core/token/rotate", headers=_bearer(old))
    assert renewed.status_code == 201
    body = renewed.json()
    assert client.get("/api/core/me", headers=_bearer(body["token"])).json()["id"] == agent.id
    # The old one still works for the grace period, but cannot be renewed again.
    assert client.get("/api/core/me", headers=_bearer(old)).status_code == 200
    assert client.post("/api/core/token/rotate", headers=_bearer(old)).status_code == 409
    entries = [(e.action, e.outcome) for e in core.audit.entries()]
    assert ("core.token.rotate", "ok") in entries
    assert all(body["token"] not in str(e) for e in core.audit.entries())


def test_renewal_waits_for_the_last_days(core: Core, client: TestClient) -> None:
    _, _, _, token = _agent(core, days=90)
    assert client.post("/api/core/token/rotate", headers=_bearer(token)).status_code == 409


def test_renewal_needs_a_valid_bearer_token(client: TestClient) -> None:
    assert client.post("/api/core/token/rotate").status_code == 401
    assert client.post("/api/core/token/rotate", headers=_bearer("nope")).status_code == 401


def test_only_a_role_connection_token_is_renewed(core: Core, client: TestClient) -> None:
    other = core.identities.add("agent-b", Kind.AGENT)
    token_id, token = core.identities.issue_token(other.id, "carried over", 5)
    with pytest.raises(IdentityError):
        core.identities.rotate_token(token_id, grace=timedelta(0))
    assert client.post("/api/core/token/rotate", headers=_bearer(token)).status_code == 409
    assert core.identities.lookup(token) is not None  # untouched


def test_a_failed_audit_entry_leaves_the_old_token_renewable(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, token = _agent(core)
    real = core.audit.append

    def broken(actor: str, action: str, target: str, outcome: str) -> object:
        if action == "core.token.rotate" and outcome == "ok":
            raise RuntimeError("disk full")
        return real(actor, action, target, outcome)

    monkeypatch.setattr(core.audit, "append", broken)
    with pytest.raises(RuntimeError):
        client.post("/api/core/token/rotate", headers=_bearer(token))
    monkeypatch.setattr(core.audit, "append", real)
    assert client.post("/api/core/token/rotate", headers=_bearer(token)).status_code == 201


def test_agent_token_ends_follow_renewal(core: Core) -> None:
    agent, _, token_id, _ = _agent(core, days=5)
    (found,) = [e for e in core.identities.agent_token_ends() if e[0] == agent.id]
    assert timedelta(days=4) < found[2] - datetime.now(UTC) <= timedelta(days=5)
    core.identities.rotate_token(token_id, grace=timedelta(0), days=30)
    (found,) = [e for e in core.identities.agent_token_ends() if e[0] == agent.id]
    assert found[2] - datetime.now(UTC) > timedelta(days=29)
