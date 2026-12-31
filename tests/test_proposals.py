"""Proposals: without the right, ask someone who has it (ADR 0003 decision 15)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from older import as_before
from strong import make_strong, strong_headers

from mvd.app import build_core, create_app
from mvd.core import web as core_web
from mvd.core.approvals import RequestContext
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Mode
from mvd.core.proposals import ProposalError

MVD = "https://mvd.example.test"
SESSION = "/api/core/session"
PRINCIPALS = "/api/core/principals"
BODY = {"name": "agent-x", "kind": "agent"}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=MVD)


def _admin(core: Core, name: str = "admin") -> tuple[Principal, str]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, core.identities.issue_token(who.id, "test")[1]


def _browser(core: Core, token: str) -> TestClient:
    client = _client(core)
    assert client.post(SESSION, json={"token": token}, headers={"Origin": MVD}).status_code == 200
    make_strong(core, client)
    return client


def _auth(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _agent(core: Core, name: str = "agent-a") -> tuple[Principal, str]:
    agent = core.identities.add(name, Kind.AGENT)
    return agent, core.identities.issue_token(agent.id, "t")[1]


def _concierge(core: Core, admin: Principal, mode: Mode = Mode.FREE) -> str:
    """An agent filling the concierge role, which may manage principals in ``mode``."""
    role = core.roles.create_role("concierge", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.principal.manage", mode=mode)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    return core.identities.issue_token(agent.id, "t", assignment=assignment.id)[1]


def _propose(client: TestClient, token: str, body: object = BODY, **headers: str) -> Any:
    return client.post(
        PRINCIPALS, json=body, headers=_auth(token, **{"MVD-Propose": "1", **headers})
    )


def _decide(client: TestClient, token: str, proposal: str, decision: str, reason: str = "") -> Any:
    return client.post(
        f"/api/core/proposals/{proposal}/concierge-decision",
        json={"decision": decision, "reason": reason},
        headers=_auth(token),
    )


def test_without_the_header_a_refusal_stays_a_refusal(core: Core) -> None:
    _admin(core)
    _, token = _agent(core)
    asked = _client(core).post(PRINCIPALS, json=BODY, headers=_auth(token))
    assert asked.status_code == 403
    with core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM proposal").fetchone()[0] == 0


def test_the_concierge_approves_and_the_exact_request_runs_once(core: Core) -> None:
    admin, _ = _admin(core)
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)

    asked = _propose(client, token, **{"MVD-Reason": "need%20a%20helper"})
    assert asked.status_code == 202
    assert asked.json()["detail"]["status"] == "proposal_filed"
    proposal = asked.json()["detail"]["proposal"]
    assert core.identities.by_name("agent-x") is None
    # The same request again does not file a second proposal.
    assert _propose(client, token).json()["detail"]["proposal"] == proposal

    listed = client.get("/api/core/proposals", headers=_auth(concierge)).json()["to_decide"]
    assert [p["id"] for p in listed] == [proposal]
    assert '"agent-x"' in listed[0]["summary"]
    assert listed[0]["reason"] == "need a helper"

    # Not approved yet.
    early = client.post(PRINCIPALS, json=BODY, headers=_auth(token, **{"MVD-Proposal": proposal}))
    assert early.status_code == 403
    assert _decide(client, concierge, proposal, "approve").status_code == 200

    other = client.post(
        PRINCIPALS,
        json={"name": "agent-y", "kind": "agent"},
        headers=_auth(token, **{"MVD-Proposal": proposal}),
    )
    assert other.status_code == 403
    done = client.post(PRINCIPALS, json=BODY, headers=_auth(token, **{"MVD-Proposal": proposal}))
    assert done.status_code == 201
    again = client.post(
        PRINCIPALS,
        json={"name": "agent-x2", "kind": "agent"},
        headers=_auth(token, **{"MVD-Proposal": proposal}),
    )
    assert again.status_code == 403
    entries = [e for e in core.audit.entries() if e.action == "core.principal.manage"]
    ok = [e for e in entries if e.outcome == "ok"]
    assert len(ok) == 1
    assert f"proposal={proposal}" in ok[0].target
    assert "approved-by=role:concierge" in ok[0].target
    assert ok[0].actor == "agent:agent-a"


def test_it_runs_in_the_deciders_mode(core: Core) -> None:
    admin, admin_token = _admin(core)
    concierge = _concierge(core, admin, Mode.REPORT)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    assert _decide(client, concierge, proposal, "approve").status_code == 200
    done = client.post(PRINCIPALS, json=BODY, headers=_auth(token, **{"MVD-Proposal": proposal}))
    assert done.status_code == 201
    reports = client.get("/api/core/reports", headers=_auth(admin_token)).json()
    assert [r["action"] for r in reports] == ["core.principal.manage"]


def test_a_decider_in_approve_mode_must_escalate_to_a_person(core: Core) -> None:
    admin, admin_token = _admin(core)
    concierge = _concierge(core, admin, Mode.APPROVE)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    assert _decide(client, concierge, proposal, "approve").status_code == 400
    assert _decide(client, concierge, proposal, "escalate").status_code == 200
    # The concierge no longer sees it; a person does and approves it.
    assert client.get("/api/core/proposals", headers=_auth(concierge)).json()["to_decide"] == []
    browser = _browser(core, admin_token)
    assert [p["id"] for p in browser.get("/api/core/proposals").json()["to_decide"]] == [proposal]
    decided = browser.post(
        f"/api/core/proposals/{proposal}/decision",
        json={"decision": "approve"},
        headers={"Origin": MVD},
    )
    assert decided.status_code == 200
    done = client.post(PRINCIPALS, json=BODY, headers=_auth(token, **{"MVD-Proposal": proposal}))
    assert done.status_code == 201


@pytest.mark.parametrize("kind", [Kind.AGENT, Kind.PERSON])
def test_only_a_person_approves_a_risky_action(core: Core, kind: Kind) -> None:
    admin, _ = _admin(core)
    risky, place = "monitoring.registry.manage", "machine:made-up"
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=risky)
    role = core.roles.create_role("concierge", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=risky)
    one = core.identities.add("concierge-a", kind)
    given = core.roles.assign(role.id, by=admin, principal=one)
    decider = replace(one, assignment=given.id, role="concierge", roles=("concierge",))
    agent, _ = _agent(core)
    context = RequestContext("a" * 64, "PUT /made-up", body=b"{}")
    filed = core.proposals.file(agent, risky, place, context)
    assert filed is not None
    assert core.permissions.mode(decider, risky, place) is Mode.FREE
    # A person with a key for that role is not there themselves either.
    with pytest.raises(ProposalError, match="escalate"):
        core.proposals.decide(filed, decider, "approve")
    assert core.proposals.decide(filed, decider, "escalate").status == "escalated"
    assert core.proposals.decide(filed, admin, "approve").status == "approved"


def test_a_right_through_a_role_neither_shows_nor_refuses_a_proposal(core: Core) -> None:
    admin, _ = _admin(core)
    person = core.identities.add("person-b", Kind.PERSON)
    role = core.roles.create_role("manages-people", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.principal.manage")
    core.roles.assign(role.id, by=admin, principal=person)
    agent, _ = _agent(core)
    context = RequestContext("a" * 64, "POST /made-up", body=b"{}")
    filed = core.proposals.file(agent, "core.principal.manage", None, context)
    assert filed is not None
    assert core.permissions.mode(person, "core.principal.manage") is Mode.FREE
    for decision in ("reject", "answer", "approve"):
        with pytest.raises(ProposalError):
            core.proposals.decide(filed, person, decision, reason="no")
    assert core.proposals.decide(filed, admin, "reject", reason="no").status == "rejected"


def test_rejected_and_answered_proposals_never_run(core: Core) -> None:
    admin, _ = _admin(core)
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    first = _propose(client, token).json()["detail"]["proposal"]
    assert _decide(client, concierge, first, "reject").status_code == 200
    second = _propose(client, token, {"name": "agent-y", "kind": "agent"}).json()["detail"][
        "proposal"
    ]
    # An answer names the other route.
    assert _decide(client, concierge, second, "answer").status_code == 400
    assert _decide(client, concierge, second, "answer", "ask the maintainer").status_code == 200
    mine = client.get("/api/core/proposals", headers=_auth(token)).json()["mine"]
    assert {p["id"]: (p["status"], p["answer"]) for p in mine} == {
        first: ("rejected", None),
        second: ("answered", "ask the maintainer"),
    }
    for proposal, body in ((first, BODY), (second, {"name": "agent-y", "kind": "agent"})):
        tried = client.post(
            PRINCIPALS, json=body, headers=_auth(token, **{"MVD-Proposal": proposal})
        )
        assert tried.status_code == 403


def test_only_the_concierge_role_decides_with_a_token(core: Core) -> None:
    admin, admin_token = _admin(core)
    _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    # A person with a bearer token is not the concierge; a person signs in instead.
    assert _decide(client, admin_token, proposal, "approve").status_code == 403
    # The proposer never decides on their own proposal.
    browser = _client(core)
    assert _decide(browser, token, proposal, "approve").status_code == 403


def test_nobody_decides_on_their_own_proposal(core: Core) -> None:
    admin, _ = _admin(core)
    role = core.roles.create_role("concierge", by=admin)
    agent = core.identities.add("concierge-ai", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    concierge = core.identities.issue_token(agent.id, "t", assignment=assignment.id)[1]
    client = _client(core)
    # The concierge itself lacks the right and proposes; it cannot approve it.
    proposal = _propose(client, concierge).json()["detail"]["proposal"]
    assert client.get("/api/core/proposals", headers=_auth(concierge)).json()["to_decide"] == []
    assert _decide(client, concierge, proposal, "approve").status_code == 400


def test_the_deciders_right_is_checked_again_when_used(core: Core) -> None:
    admin, _ = _admin(core)
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    assert _decide(client, concierge, proposal, "approve").status_code == 200
    role = core.roles.role_by_name("concierge")
    assert role is not None
    for grant in core.permissions.holder_grants(role.holder):
        core.permissions.revoke_holder(grant.id)
    done = client.post(PRINCIPALS, json=BODY, headers=_auth(token, **{"MVD-Proposal": proposal}))
    assert done.status_code == 403
    assert core.identities.by_name("agent-x") is None


def test_rights_changes_cannot_be_proposed(core: Core) -> None:
    admin, _ = _admin(core)
    _concierge(core, admin)
    agent, token = _agent(core)
    asked = _client(core).post(
        f"/api/core/principals/{agent.id}/grants",
        json={"pattern": "core.*"},
        headers=_auth(token, **{"MVD-Propose": "1"}),
    )
    assert asked.status_code == 403


def test_a_body_that_cannot_be_shown_whole_cannot_be_proposed(core: Core) -> None:
    _admin(core)
    _, token = _agent(core)
    client = _client(core)
    asked = client.post(
        PRINCIPALS,
        content=b'{"name": "a", "name": "b", "kind": "agent"}',
        headers=_auth(token, **{"MVD-Propose": "1", "Content-Type": "application/json"}),
    )
    assert asked.status_code == 409


def test_a_person_without_the_right_neither_sees_nor_decides(core: Core) -> None:
    admin, _ = _admin(core)
    _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    bystander = core.identities.add("bystander", Kind.PERSON)
    bystander_token = core.identities.issue_token(bystander.id, "t")[1]
    assert (
        client.get("/api/core/proposals", headers=_auth(bystander_token)).json()["to_decide"] == []
    )
    browser = _browser(core, bystander_token)
    for decision in ("reject", "answer", "approve"):
        tried = browser.post(
            f"/api/core/proposals/{proposal}/decision",
            json={"decision": decision, "reason": "no"},
            headers={"Origin": MVD},
        )
        assert tried.status_code == 400
    assert core.proposals.get(proposal).status == "pending"  # type: ignore[union-attr]


def test_a_narrowed_token_cannot_propose_past_its_limit(core: Core) -> None:
    admin, _ = _admin(core)
    _concierge(core, admin)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="core.principal.read")
    narrowed = _client(core).post(
        f"/api/core/principals/{agent.id}/tokens",
        json={"label": "narrow", "patterns": ["core.principal.read"]},
        headers=strong_headers(core, core.identities.issue_token(admin.id, "x")[1]),
    )
    assert narrowed.status_code in (200, 201), narrowed.text
    token = narrowed.json()["token"]
    asked = _propose(_client(core), token)
    assert asked.status_code == 403
    with core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM proposal").fetchone()[0] == 0


def test_a_persons_no_is_not_overruled_by_the_concierge(core: Core) -> None:
    admin, admin_token = _admin(core)
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    first = _propose(client, token).json()["detail"]["proposal"]
    browser = _browser(core, admin_token)
    rejected = browser.post(
        f"/api/core/proposals/{first}/decision",
        json={"decision": "reject", "reason": "not now"},
        headers={"Origin": MVD},
    )
    assert rejected.status_code == 200
    again = _propose(client, token).json()["detail"]["proposal"]
    assert again != first
    assert core.proposals.get(again).status == "escalated"  # type: ignore[union-attr]
    assert _decide(client, concierge, again, "approve").status_code == 400
    audit = [e for e in core.audit.entries() if e.action == "core.proposal.decide"]
    assert any("reason='not now'" in e.target for e in audit)


def test_a_decision_is_taken_once(core: Core) -> None:
    admin, _ = _admin(core)
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    assert _decide(client, concierge, proposal, "reject").status_code == 200
    assert _decide(client, concierge, proposal, "approve").status_code == 400


def test_multi_step_routes_cannot_be_proposed(core: Core) -> None:
    for name in ("system.route.apply", "system.route.publish", "monitoring.check.run"):
        assert not core.actions.get(name).proposable


def _told(core: Core, *people: Principal) -> dict[str, int]:
    """How many notices each of these people got, through a round and one after it."""
    core_web.notify_approvals(core)
    core_web.notify_approvals(core)
    with core.store.reading() as conn:
        rows = conn.execute("SELECT principal, count(*) FROM push_told GROUP BY principal")
        found = {str(r[0]): int(r[1]) for r in rows.fetchall()}
    return {p.name: found.get(p.id, 0) for p in people}


def test_people_hear_of_a_proposal_that_waits_for_them(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(core.push), "ways", lambda *_a, **_k: (True, False))
    admin, _ = _admin(core)
    viewer = core.identities.add("person-c", Kind.PERSON)
    core.permissions.grant(viewer, by=viewer, bootstrap=True, role="viewer")
    concierge = _concierge(core, admin)
    _, token = _agent(core)
    client = _client(core)
    proposal = _propose(client, token).json()["detail"]["proposal"]
    # The Concierge looks at it first; only what it passes on goes to a person.
    assert _told(core, admin, viewer) == {"admin": 0, "person-c": 0}
    # As one from before people were told of proposals: the migration marks it.
    with core.store.transaction() as conn:
        conn.execute("UPDATE proposal SET notified_at = created_at")
    assert _decide(client, concierge, proposal, "escalate").status_code == 200
    assert _told(core, admin, viewer) == {"admin": 1, "person-c": 0}


def test_people_hear_at_once_of_what_only_they_can_approve(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(core.push), "ways", lambda *_a, **_k: (True, False))
    admin, _ = _admin(core)
    _concierge(core, admin)
    agent, _ = _agent(core)
    context = RequestContext("a" * 64, "PUT /made-up", body=b"{}")
    risky = "monitoring.registry.manage"
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=risky)
    assert core.proposals.file(agent, risky, "machine:made-up", context)
    assert _told(core, admin) == {"admin": 1}


@pytest.mark.parametrize("gone", ["paused", "no key", "narrowed key"])
def test_without_an_ai_as_concierge_people_hear_of_every_proposal(
    core: Core, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    monkeypatch.setattr(type(core.push), "ways", lambda *_a, **_k: (True, False))
    admin, _ = _admin(core)
    _concierge(core, admin)
    filler = core.identities.by_name("concierge-ai")
    assert filler is not None
    if gone == "paused":
        core.identities.set_active(filler.id, False)
    else:
        [key] = core.identities.tokens(filler.id)
        core.identities.revoke_token(str(key["id"]))
        if gone == "narrowed key":  # never decides on anything (``_may_see``)
            core.identities.issue_token(
                filler.id,
                "narrow",
                restriction=Restriction(("*",), None),
                assignment=str(key["assignment"]),
            )
    _, token = _agent(core)
    assert _propose(_client(core), token).status_code == 202
    assert _told(core, admin) == {"admin": 1}


def test_people_hear_of_what_the_concierge_may_not_decide(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(core.push), "ways", lambda *_a, **_k: (True, False))
    admin, _ = _admin(core)
    _concierge(core, admin)
    filler = core.identities.by_name("concierge-ai")
    assert filler is not None
    # Its own proposal, over a key of its own that does not have the role's rights.
    as_before(core.store)
    own = core.identities.issue_token(filler.id, "own")[1]
    assert _propose(_client(core), own).status_code == 202
    assert _told(core, admin) == {"admin": 1}


def test_an_action_that_is_gone_stops_no_other_notice(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(core.push), "ways", lambda *_a, **_k: (True, False))
    admin, _ = _admin(core)
    agent, token = _agent(core)
    context = RequestContext("a" * 64, "PUT /made-up", body=b"{}")
    assert core.proposals.file(agent, "made-up.gone", None, context)
    assert _propose(_client(core), token).status_code == 202
    assert _told(core, admin) == {"admin": 1}


def test_nobody_hears_of_a_proposal_that_was_decided_meanwhile(core: Core) -> None:
    admin, _ = _admin(core)
    _, token = _agent(core)
    proposal = _propose(_client(core), token).json()["detail"]["proposal"]
    assert [p.id for p in core.proposals.to_notify([])] == [proposal]
    core.proposals.decide(proposal, admin, "reject", reason="no")
    assert core.proposals.notices.claim(proposal) is None
