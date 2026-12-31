"""The role and the agent of the Concierge come with MVD (ADR 0023 decision 2): on a new install
and on one that was set up halfway, choosing an AI and giving its key is all."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_concierge_ai import (
    _answer,
    _ask,
    _person,
    _said,
    client,
    core,
    fake,
    maintainer,
)

from mvd.concierge import own, runner
from mvd.concierge.ai import KEY, PROVIDER, Ai
from mvd.core.actions import Risk
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import tools_of
from mvd.core.permissions import Mode

__all__ = ["client", "core", "fake", "maintainer"]


# What "Make the Concierge role" and the preset at Roles gave before the role came with MVD.
BEFORE = (
    ("concierge-keeper", Mode.FREE),
    ("monitoring-watcher", Mode.FREE),
    ("system-viewer", Mode.FREE),
    ("monitoring-operator", Mode.APPROVE),
    ("system-operator", Mode.APPROVE),
)


def _choose(core: Core) -> None:
    core.settings.save(PROVIDER, "anthropic", "person:maintainer")


def _grants(core: Core) -> list[tuple[str, Mode]]:
    role = core.roles.role_by_name("concierge")
    assert role is not None
    return sorted(
        (g.role or g.pattern or "", g.mode) for g in core.permissions.holder_grants(role.holder)
    )


ALL = sorted((r.name, r.mode) for r in own.RIGHTS)


def test_the_role_is_made_later_when_the_start_did_not(
    core: Core, maintainer: Principal, fake: Callable[..., Any]
) -> None:
    fake(_answer("All is well."))
    _choose(core)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    assert Ai(core).state() == "starting"
    assert runner.run_once(core) is True
    assert (_grants(core), _said(core, thread)) == (ALL, ["All is well."])


def test_an_agent_with_rights_of_its_own_is_left_alone(core: Core, maintainer: Principal) -> None:
    other = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    core.permissions.grant(other, by=maintainer, bootstrap=True, pattern="tasks.*")
    _choose(core)
    runner.run_once(core)
    made = core.identities.get(own.agent_id(core) or "")
    assert made is not None
    assert made.name == "concierge-ai"
    role = core.roles.role_by_name("concierge")
    assert role is not None
    assert core.roles.live_assignment_of(role.id, other) is None


@pytest.mark.parametrize("how", ["taken out", "paused"])
def test_an_agent_that_was_stopped_by_hand_stays_stopped(
    core: Core, maintainer: Principal, how: str
) -> None:
    role = core.roles.create_role("concierge", by=maintainer)
    left = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    assignment = core.roles.assign(role.id, by=maintainer, principal=left)
    if how == "paused":
        core.identities.set_active(left.id, False)
    else:
        core.roles.end_assignment(assignment.id, by=maintainer)
    _choose(core)
    runner.begin(core)
    assert runner.run_once(core) is False
    assert Ai(core).state() == "no_role"
    assert core.identities.by_name("concierge-ai") is None


@pytest.mark.parametrize("more", ["group", "stood for others", "other role"])
def test_an_agent_with_more_than_its_name_is_left_alone(
    core: Core, maintainer: Principal, more: str
) -> None:
    other = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    if more == "group":
        group = core.roles.create_group("team", by=maintainer)
        core.roles.add_member(group.id, other, by=maintainer)
    elif more == "stood for others":
        second = core.identities.add("agent-b", Kind.AGENT)
        with core.store.transaction() as conn:
            conn.execute(
                "UPDATE principal SET connection_of = ? WHERE id = ?", (other.id, second.id)
            )
    else:
        role = core.roles.create_role("writer", by=maintainer)
        core.roles.assign(role.id, by=maintainer, principal=other)
    _choose(core)
    runner.run_once(core)
    assert own.agent_id(core) not in (None, other.id)


def test_a_provider_and_a_key_are_enough(
    core: Core, maintainer: Principal, fake: Callable[..., Any]
) -> None:
    runner.begin(core)
    assert _grants(core) == ALL
    assert core.identities.by_name("concierge") is None  # no agent while no AI is chosen
    person = _person(core, maintainer, "person-a", "tasks.*")
    provider = fake(
        _answer("", ("task_create", {"title": "look at the backup"})), _answer("Made it.")
    )
    _choose(core)
    thread = _ask(core, person, strong=True)
    assert runner.run_once(core) is True
    assert Ai(core).state() == "ready"
    assert provider.results()[0]["is_error"] is False, provider.results()
    assert _said(core, thread)[0].startswith("Made it.")
    agent = core.identities.by_name("concierge")
    assert agent is not None
    with core.store.reading() as conn:
        keys = conn.execute("SELECT COUNT(*) FROM token WHERE principal = ?", (agent.id,))
        assert keys.fetchone()[0] == 0
    # A later start changes nothing.
    before = _grants(core), len(core.identities.all())
    runner.begin(core)
    runner.run_once(core)
    assert (_grants(core), len(core.identities.all())) == before


def test_the_rights_are_those_its_tools_ask(core: Core) -> None:
    offered = {*runner.READS, *runner.PREVIEWS, *runner.CHANGES}
    asked = set(runner._actions(core, offered))
    per_machine = {"system.machine.actions", "system.machine.sudo"}  # by name, per machine
    named = {r.name for r in own.RIGHTS if not r.template}
    assert set(own.OWN.patterns) | named == asked - per_machine
    risky = {a for a in asked if core.actions.get(a).risk is Risk.RISKY}
    assert named == (risky - per_machine) | {"core.mail.send"}
    assert offered <= set(tools_of(core))


def test_a_role_made_by_hand_gets_the_same(core: Core, maintainer: Principal) -> None:
    role = core.roles.create_role("concierge", by=maintainer)
    for template, mode in BEFORE:
        core.permissions.grant_holder(role.holder, by=maintainer, role=template, mode=mode)
    left = core.identities.add("concierge", Kind.AGENT, created_by=maintainer.id, beside_role=True)
    runner.begin(core)
    held = _grants(core)
    assert [g for g in ALL if g not in held] == []
    assert not {name for name, _ in held} & set(own.BEFORE)
    _choose(core)
    runner.run_once(core)
    agent = Ai(core).agent()
    assert agent is not None
    assert agent.id == left.id  # what was left halfway is used
    # And it can be put back in the role by whoever made it once.
    [mine] = core.roles.assignments(role.id)
    core.roles.end_assignment(mine.id, by=maintainer)
    assert Ai(core).state() == "no_role"
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="*")
    for right in own.RIGHTS:
        if not right.template:
            core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern=right.name)
    core.roles.assign(role.id, by=maintainer, principal=left)
    assert Ai(core).state() == "ready"


@pytest.mark.parametrize("who", ["person", "agent with a key", "agent whose key ended", "paused"])
def test_nobody_else_gets_more_by_an_update(core: Core, maintainer: Principal, who: str) -> None:
    role = core.roles.create_role("concierge", by=maintainer)
    core.permissions.grant_holder(role.holder, by=maintainer, role="concierge-keeper")
    kind = Kind.PERSON if who in ("person", "paused") else Kind.AGENT
    other = core.identities.add("concierge", kind, beside_role=True)
    core.roles.assign(role.id, by=maintainer, principal=other)
    if kind is Kind.AGENT:
        core.identities.issue_token(other.id, "outside")
    if who == "agent whose key ended":
        with core.store.transaction() as conn:
            conn.execute(
                "UPDATE token SET revoked_at = created_at WHERE principal = ?", (other.id,)
            )
    if who == "paused":
        core.identities.set_active(other.id, False)
    runner.begin(core)
    assert _grants(core) == [("concierge-keeper", Mode.FREE)]
    _choose(core)
    runner.run_once(core)
    agent = Ai(core).agent()
    assert agent is not None  # it answers, with the rights the role has
    assert (agent.name, agent.id != other.id) == ("concierge-ai", True)
    # Once the other is out of the role, the next start gives the rest.
    for a in core.roles.assignments(role.id):
        if a.principal == other.id:
            core.roles.end_assignment(a.id, by=maintainer)
    runner.begin(core)
    assert [g for g in ALL if g not in _grants(core)] == []


def test_an_app_that_was_disconnected_is_no_longer_the_concierge(
    core: Core, maintainer: Principal
) -> None:
    role = core.roles.create_role("concierge", by=maintainer)
    other = core.identities.add("outside", Kind.AGENT)
    held = core.roles.assign(role.id, by=maintainer, principal=other)
    later = "2999-01-01T00:00:00+00:00"
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO oauth_grant (id, client, principal, assignment, resource, expires_at,"
            " created_by, created_at) VALUES ('og_a', 'c', ?, ?, 'r', ?, 'person:x', ?)",
            (other.id, held.id, later, later),
        )
    runner.begin(core)
    assert _grants(core) == []
    core.oauth.end_connection("og_a")
    runner.begin(core)
    assert [g for g in ALL if g not in _grants(core)] == []


def test_what_the_maintainer_takes_away_stays_away(core: Core, maintainer: Principal) -> None:
    runner.begin(core)
    role = core.roles.role_by_name("concierge")
    assert role is not None
    [dns] = [
        g for g in core.permissions.holder_grants(role.holder) if g.pattern == "system.dns.publish"
    ]
    core.permissions.revoke_holder(dns.id)
    _choose(core)
    runner.run_once(core)
    [mine] = core.roles.assignments(role.id)
    core.roles.end_assignment(mine.id, by=maintainer)
    runner.begin(core)
    runner.run_once(core)
    assert ("system.dns.publish", Mode.APPROVE) not in _grants(core)
    assert Ai(core).state() == "no_role"


def test_without_a_key_nothing_starts(
    core: Core, monkeypatch: pytest.MonkeyPatch, client: TestClient, maintainer: Principal
) -> None:
    runner.begin(core)
    _choose(core)
    real = core.settings.resolved
    empty = type("Empty", (), {"present": False, "set_at": None})()
    monkeypatch.setattr(core.settings, "resolved", lambda k: empty if k == KEY else real(k))
    assert runner.run_once(core) is False
    assert Ai(core).missing() == (KEY,)
    assert own.agent_id(core) is None


def test_the_built_in_agent_does_not_count_while_the_ai_is_off(
    core: Core, client: TestClient, maintainer: Principal
) -> None:
    runner.begin(core)
    _choose(core)
    runner.run_once(core)
    core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern="concierge.*")
    me = {"Authorization": f"Bearer {core.identities.issue_token(maintainer.id, 't')[1]}"}
    [held] = client.get("/api/concierge/holders", headers=me).json()["holders"]
    assert held["name"] == "concierge"
    core.settings.save(PROVIDER, "off", "person:maintainer")
    assert client.get("/api/concierge/holders", headers=me).json() == {"holders": []}
