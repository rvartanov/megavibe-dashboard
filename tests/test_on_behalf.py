"""Acting on a person's own instruction (ADR 0003 decision 18, ADR 0004 decision 6): core's
part. A domain says whether an instruction is real; core runs the call with the person's
current rights, never as the person themselves, and a risky change waits for that person."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from mvd.app import build_core
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool
from mvd.core.permissions import GrantError, Mode
from mvd.core.tools import Instruction, Tool

REF = "test:in_1"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def _person(core: Core, name: str = "maintainer") -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.grant.manage", "core.principal.manage", "system.dns.publish"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _agent(core: Core, by: Principal) -> Principal:
    return core.identities.add("concierge-ai", Kind.AGENT)


def _with_instructions(core: Core, agent: Principal, person: Principal) -> None:
    """A test domain that knows one instruction: ``REF``, from ``person``, for ``agent``."""

    def check(who: Principal, ref: str) -> Instruction | None:
        if who.id == agent.id and ref == REF:
            return Instruction(person.id, ref)
        return None

    core.domains = (
        *core.domains,
        Domain("test", "test", "bell", instructions=lambda _core: check),
    )


def _tool(core: Core, action: str, *, read_only: bool = False) -> Tool:
    def handler(who: Principal, args: Mapping[str, Any]) -> dict[str, str]:
        return core.perform(who, action, lambda: {"actor": who.actor}, detail="test")

    return Tool("do", "test", handler, action=action, read_only=read_only)


def _last_audit(core: Core) -> tuple[str, str, str, str]:
    with core.store.reading() as conn:
        row = conn.execute(
            "SELECT actor, action, target, outcome FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    return str(row[0]), str(row[1]), str(row[2]), str(row[3])


def test_an_instruction_runs_with_the_persons_rights_audited_on_behalf(core: Core) -> None:
    person = _person(core)
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    tool = _tool(core, "core.principal.manage")
    assert run_tool(core, agent, tool, {}).is_error  # the agent itself may not
    done = run_tool(core, agent, tool, {"mvd_instruction": REF})
    assert not done.is_error
    actor = done.structured_content["actor"]
    assert actor == f"{agent.actor} instruction={REF} on behalf of person:maintainer"
    assert _last_audit(core)[0] == actor
    assert _last_audit(core)[3] == "ok"


def test_an_unknown_instruction_is_refused_and_recorded(core: Core) -> None:
    person = _person(core)
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    other = core.identities.add("other-ai", Kind.AGENT)
    tool = _tool(core, "core.principal.manage")
    for who, ref in ((agent, "test:in_2"), (other, REF)):
        refused = run_tool(core, who, tool, {"mvd_instruction": ref})
        assert refused.is_error
        assert _last_audit(core)[3] == "denied"
        assert "instruction=" in _last_audit(core)[2]


def test_an_instruction_is_never_wider_than_the_person(core: Core) -> None:
    person = core.identities.add("reader", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, pattern="*.read")
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    refused = run_tool(core, agent, _tool(core, "core.principal.manage"), {"mvd_instruction": REF})
    assert refused.is_error
    assert "not allowed" in refused.content[0].text


def test_an_instruction_of_an_inactive_person_counts_for_nothing(core: Core) -> None:
    person = _person(core)
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    core.identities.set_active(person.id, False)
    refused = run_tool(core, agent, _tool(core, "core.principal.manage"), {"mvd_instruction": REF})
    assert refused.is_error
    assert _last_audit(core)[3] == "denied"


def test_an_instruction_is_carried_out_not_proposed_and_not_for_reads(core: Core) -> None:
    person = _person(core)
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    tool = _tool(core, "core.principal.manage")
    for extra in ({"mvd_propose": True}, {"mvd_proposal": "pr_" + "0" * 24}):
        assert run_tool(core, agent, tool, {"mvd_instruction": REF, **extra}).is_error
    read = _tool(core, "core.audit.read", read_only=True)
    assert run_tool(core, agent, read, {"mvd_instruction": REF}).is_error
    assert run_tool(core, agent, tool, {"mvd_instruction": "x" * 201}).is_error


def test_on_behalf_never_acts_as_the_person_themselves(core: Core) -> None:
    person = _person(core)
    acting = core.on_behalf(person.id, "role:concierge via agent:concierge-ai")
    assert acting is not None
    # It cannot change grants, decide approvals or file proposals.
    other = core.identities.add("agent-b", Kind.AGENT)
    with pytest.raises(GrantError):
        core.permissions.grant(other, by=acting, pattern="core.audit.read")
    assert acting.restriction is not None
    assert core.on_behalf(other.id, "x") is None  # only a person gives instructions


def test_a_risky_change_on_instruction_waits_for_the_persons_own_passkey(core: Core) -> None:
    person = _person(core)
    agent = _agent(core, person)
    _with_instructions(core, agent, person)
    tool = _tool(core, "system.dns.publish")
    # The person does it freely themselves, but on their instruction it waits for them.
    assert core.permissions.mode(person, "system.dns.publish") is Mode.FREE
    asked = run_tool(core, agent, tool, {"mvd_instruction": REF})
    assert asked.structured_content["status"] == "approval_required"
    approval = asked.structured_content["approval"]
    filed = core.approvals.get(approval)
    assert filed is not None
    assert filed.via is not None
    # The person decides it (their own instruction); the on-behalf principal cannot.
    acting = core.on_behalf(person.id, f"{agent.actor} instruction={REF}")
    assert acting is not None
    assert approval not in {a.id for a in core.approvals.pending_for(acting)}
    assert approval in {a.id for a in core.approvals.pending_for(person)}
    core.approvals.decide(approval, person, approve=True)
    # The approval binds the on-behalf call: the agent alone cannot use it.
    assert run_tool(core, agent, tool, {"mvd_approval": approval}).is_error
    done = run_tool(core, agent, tool, {"mvd_instruction": REF, "mvd_approval": approval})
    assert not done.is_error
    assert _last_audit(core)[0].endswith("on behalf of person:maintainer")


def test_a_persons_own_request_still_needs_someone_else(core: Core) -> None:
    person = _person(core)
    other = _person(core, "second")
    core.permissions.grant(
        person, by=person, bootstrap=True, pattern="core.principal.manage", mode=Mode.APPROVE
    )
    asked = run_tool(core, person, _tool(core, "core.principal.manage"), {})
    approval = asked.structured_content["approval"]
    filed = core.approvals.get(approval)
    assert filed is not None
    assert filed.via is None
    assert approval not in {a.id for a in core.approvals.pending_for(person)}
    assert approval in {a.id for a in core.approvals.pending_for(other)}
