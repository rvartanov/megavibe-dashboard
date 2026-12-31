"""Renewing agent tokens (issue #101). Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import make_strong

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import IdentityError, Kind, Principal, Restriction

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}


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


def _browser(core: Core, client: TestClient, who: Principal) -> None:
    """Signed in as with a passkey."""
    token = core.identities.issue_token(who.id, "test")[1]
    answer = client.post("/api/core/session", json={"token": token}, headers=ORIGIN)
    assert answer.status_code == 200
    make_strong(core, client)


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
    # The end stays where it was: renewing gives nothing new.
    assert expires is not None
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
    assert info.json()["renewable_from"] is None  # only a machine's end moves by it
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


def test_a_key_without_a_role_is_replaced_once_by_who_may_make_one(
    core: Core, client: TestClient
) -> None:
    """ADR 0028 decision 8: replacing works for every key and keeps the who."""
    admin, script = (
        core.identities.add("admin", Kind.PERSON),
        core.identities.add("script-a", Kind.AGENT),
    )
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    core.permissions.grant(script, by=admin, pattern="core.audit.read")
    narrow = Restriction(("core.audit.read",))
    token_id, old = core.identities.issue_token(script.id, "nightly", 20, restriction=narrow)
    path = f"/api/core/tokens/{token_id}/replace"
    body = {"days": 30, "grace_hours": 0}
    # Not with a key, not without the right to make one.
    assert client.post(path, json=body, headers=_bearer(old)).status_code in (401, 403)
    _browser(core, client, admin)
    assert client.post(path, json=body, headers=ORIGIN).status_code == 403
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.token.issue")
    made = client.post(path, json=body, headers=ORIGIN)
    assert made.status_code == 201, made.text
    found = core.identities.lookup(made.json()["token"])
    assert found is not None
    assert (found[1].id, found[1].restriction) == (script.id, narrow)
    assert core.identities.lookup(old) is None
    # It may have leaked: no second successor, and no longer life.
    assert client.post(path, json=body, headers=ORIGIN).status_code == 400
    # More than this person holds comes with it: refused.
    core.permissions.grant(script, by=admin, bootstrap=True, pattern="security.secret.read")
    again = f"/api/core/tokens/{found[0]}/replace"
    assert client.post(again, json=body, headers=ORIGIN).status_code == 403


def test_only_keys_of_agents_without_a_role_are_replaced_there(
    core: Core, client: TestClient
) -> None:
    _, _, of_a_role, _ = _agent(core)
    admin = core.identities.by_name("admin")
    assert admin is not None
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.token.issue")
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    keys = [
        of_a_role,
        core.identities.issue_token(machine.id, "agent")[0],
        core.identities.issue_token(admin.id, "own")[0],
    ]
    _browser(core, client, admin)
    for token_id in keys:
        answer = client.post(
            f"/api/core/tokens/{token_id}/replace", json={"days": 5}, headers=ORIGIN
        )
        assert answer.status_code == 409, token_id
    unknown = client.post("/api/core/tokens/t_none/replace", json={"days": 5}, headers=ORIGIN)
    assert unknown.status_code in (403, 404)


def test_a_key_known_by_its_first_id_is_revoked_with_what_replaced_it(core: Core) -> None:
    script = core.identities.add("script-a", Kind.AGENT)
    first, _ = core.identities.issue_token(script.id, "imported")
    _, other = core.identities.issue_token(script.id, "another")
    second, _, _ = core.identities.rotate_token(first, grace=timedelta(hours=1), without_role=True)
    _, third, _ = core.identities.rotate_token(second, grace=timedelta(0), without_role=True)
    core.identities.revoke_with_successors(first)
    assert core.identities.lookup(third) is None
    assert core.identities.lookup(other) is not None
