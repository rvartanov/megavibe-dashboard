"""Deciding an approval or a proposal asks for a strong sign-in: a passkey, or a password with
a second step. A session of any other kind is refused and changes nothing. Synthetic data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong
from test_credentials import ORIGIN, PASSWORD, browser, core, ready

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode

__all__ = ["core"]

BODY = {"name": "agent-x", "kind": "agent"}
PRINCIPALS = "/api/core/principals"


def _approval(core: Core, admin: Principal) -> str:
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.manage", mode=Mode.APPROVE)
    return str(_ask(core, agent, {})["approval"])


def _proposal(core: Core, admin: Principal) -> str:
    agent = core.identities.add("agent-a", Kind.AGENT)
    return str(_ask(core, agent, {"MVD-Propose": "1"})["proposal"])


def _ask(core: Core, agent: Principal, extra: dict[str, str]) -> Any:
    token = core.identities.issue_token(agent.id, "t")[1]
    headers = {"Authorization": f"Bearer {token}", **extra}
    return browser(core).post(PRINCIPALS, json=BODY, headers=headers).json()["detail"]


CASES = [
    pytest.param(_approval, "approvals", {"approve": True}, id="approval"),
    pytest.param(_proposal, "proposals", {"decision": "approve"}, id="proposal"),
]


def _admin(core: Core) -> tuple[Principal, Any]:
    who, phone = ready(core)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    return who, phone


def _token_session(core: Core, who: Principal) -> TestClient:
    page = browser(core)
    token = core.identities.issue_token(who.id, "t")[1]
    assert page.post("/api/core/session", json={"token": token}, headers=ORIGIN).status_code == 200
    return page


def _link_session(core: Core, who: Principal) -> TestClient:
    page = browser(core)
    link = core.sessions.new_link(who.id)
    assert (
        page.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).status_code
        == 200
    )
    return page


@pytest.mark.parametrize("session", [_token_session, _link_session])
@pytest.mark.parametrize(("make", "kind", "body"), CASES)
def test_a_weaker_session_does_not_decide(
    core: Core, make: Any, kind: str, body: dict[str, object], session: Any
) -> None:
    who, _ = _admin(core)
    asked = make(core, who)
    page = session(core, who)
    refused = page.post(f"/api/core/{kind}/{asked}/decision", json=body, headers=ORIGIN)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    # It still waits, and the refusal is in the audit log.
    open_ = page.get(f"/api/core/{kind}").json()["to_decide"]
    assert [o["id"] for o in open_] == [asked]
    outcomes = [e.outcome for e in core.audit.entries() if e.action == f"core.{kind[:-1]}.decide"]
    assert outcomes == ["denied"]
    # The same person decides after a passkey sign-in.
    make_strong(core, page)
    decided = page.post(f"/api/core/{kind}/{asked}/decision", json=body, headers=ORIGIN)
    assert decided.status_code == 200, decided.text


@pytest.mark.parametrize(("make", "kind", "body"), CASES)
def test_a_password_with_its_second_step_decides(
    core: Core, make: Any, kind: str, body: dict[str, object]
) -> None:
    who, phone = _admin(core)
    asked = make(core, who)
    page = browser(core)
    first = page.post(
        "/api/core/session/password",
        json={"name": who.name, "password": PASSWORD},
        headers=ORIGIN,
    )
    assert first.status_code == 200, first.text
    second = page.post(
        "/api/core/session/second-step",
        json={"code": phone.code()},
        headers=ORIGIN,
    )
    assert second.status_code == 200, second.text
    decided = page.post(f"/api/core/{kind}/{asked}/decision", json=body, headers=ORIGIN)
    assert decided.status_code == 200, decided.text


@pytest.mark.parametrize(("make", "kind", "body"), CASES)
def test_a_strong_but_old_session_does_not_decide(
    core: Core, make: Any, kind: str, body: dict[str, object]
) -> None:
    who, _ = _admin(core)
    asked = make(core, who)
    page = _token_session(core, who)
    make_strong(core, page)
    old = (datetime.now(UTC) - timedelta(minutes=16)).isoformat(timespec="seconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = ?", (old,))
    refused = page.post(f"/api/core/{kind}/{asked}/decision", json=body, headers=ORIGIN)
    assert refused.status_code == 403
    assert [o["id"] for o in page.get(f"/api/core/{kind}").json()["to_decide"]] == [asked]
