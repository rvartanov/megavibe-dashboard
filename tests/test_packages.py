"""Packages of rights to give, and what MVD adds to one later (ADR 0028 decision 12).
Synthetic names."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import make_strong
from test_unused import ORIGIN, admin, agent, client, core  # noqa: F401 (fixtures)

from mvd.core.actions import Risk
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.packages import LEVELS, Packages
from mvd.core.permissions import GrantError, Mode, Offer

API = "/api/core"
WORK = "package:tasks.work"


def _may(core: Core, who: Principal) -> set[str]:  # noqa: F811
    own = Packages.collect(core.domains).parts["account"]["own"]
    everyone = {a.name for a in core.actions if a.everyone}
    return set(core.permissions.allowed_actions(who)) - set(own) - everyone


def _before(core: Core, monkeypatch: pytest.MonkeyPatch, *later: str) -> None:  # noqa: F811
    """As in a version of MVD that did not have these actions in the package yet."""
    now = core.permissions.packages()[WORK]
    then = replace(now, actions=tuple(a for a in now.actions if a not in later))
    monkeypatch.setitem(core.permissions._offers, WORK, then)


def test_nothing_risky_is_in_any_package(core: Core) -> None:  # noqa: F811
    found = core.permissions.packages()
    assert WORK in found
    for name, offer in found.items():
        assert offer.level in LEVELS
        assert name == f"package:{offer.part}.{offer.level}"
        assert all(core.actions.get(a).risk is not Risk.RISKY for a in offer.actions)
    risky = Offer("vault", "look", ("security.secret.read",), frozenset())
    with pytest.raises(ValueError, match="risky"):
        core.permissions.add_packages({"package:vault.look": risky})


def test_a_package_gives_what_is_in_it_and_the_levels_before(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    agent: Principal,  # noqa: F811
) -> None:
    parts = Packages.collect(core.domains).parts["tasks"]
    core.permissions.grant(agent, by=admin, role="package:tasks.look")
    assert _may(core, agent) == set(parts["look"])
    given = core.permissions.grant(agent, by=admin, role=WORK, mode=Mode.REPORT)
    assert _may(core, agent) == {*parts["look"], *parts["work"]}
    assert core.permissions.mode(agent, "tasks.task.create") is Mode.REPORT
    assert core.permissions.revoke(given.id, by=admin)
    assert _may(core, agent) == set(parts["look"])


def test_a_package_can_be_for_one_place(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    agent: Principal,  # noqa: F811
) -> None:
    core.permissions.grant(agent, by=admin, role=WORK, scope="board:one")
    assert core.permissions.allowed(agent, "tasks.task.create", "board:one")
    assert not core.permissions.allowed(agent, "tasks.task.create", "board:two")
    with pytest.raises(GrantError, match="nothing on vault:one"):
        core.permissions.grant(agent, by=admin, role=WORK, scope="vault:one")
    with pytest.raises(GrantError, match="unknown role template"):
        core.permissions.grant(agent, by=admin, role="package:tasks.everything")


def test_nobody_gives_a_package_they_do_not_have(core: Core, admin: Principal) -> None:  # noqa: F811
    giver = core.identities.add("person-b", Kind.PERSON)
    other = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(giver, by=admin, role="package:tasks.look")
    core.permissions.grant(other, by=giver, role="package:tasks.look")
    with pytest.raises(GrantError, match=r"do not hold: tasks\.task"):
        core.permissions.grant(other, by=giver, role=WORK)


def test_what_mvd_adds_later_waits_for_a_yes(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    agent: Principal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    later = "tasks.task.close"
    role = core.roles.create_role("does-the-tasks", by=admin)
    with monkeypatch.context() as old:
        _before(core, old, later)
        mine = core.permissions.grant(agent, by=admin, role=WORK, mode=Mode.REPORT)
        roles = core.permissions.grant_holder(role.holder, by=admin, role=WORK)
        assert core.permissions.new_in(mine) == []
    [mine] = core.permissions.grants(agent)
    assert core.permissions.new_in(mine) == [later]
    assert core.permissions.new_in(core.permissions.holder_grants(role.holder)[0]) == [later]
    assert later not in _may(core, agent)
    # Neither another mode nor another end brings it in.
    assert core.permissions.set_mode(mine.id, Mode.APPROVE, by=admin)
    assert core.permissions.set_end(mine.id, "2099-01-01T00:00:00+00:00", by=admin)
    assert core.permissions.set_end(mine.id, None, by=admin)
    assert later not in _may(core, agent)
    with pytest.raises(GrantError, match="not new"):
        core.permissions.take_in(mine.id, ["tasks.board.manage"], by=admin)
    assert core.permissions.take_in(mine.id, [later], by=admin)
    assert core.permissions.mode(agent, later) is Mode.APPROVE
    with pytest.raises(GrantError, match="not new"):
        core.permissions.take_in(mine.id, [later], by=admin)
    assert core.permissions.take_in(roles.id, [later], by=admin)
    assert core.permissions.new_in(core.permissions.holder_grants(role.holder)[0]) == []
    assert not core.permissions.take_in("g_0000000000000000", [later], by=admin)


def test_only_who_has_what_is_new_says_yes(
    core: Core,  # noqa: F811
    admin: Principal,  # noqa: F811
    agent: Principal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    later = "tasks.task.close"
    with monkeypatch.context() as old:
        _before(core, old, later)
        giver = core.identities.add("person-b", Kind.PERSON)
        core.permissions.grant(giver, by=admin, role=WORK)
        made = core.permissions.grant(agent, by=giver, role=WORK)
    with pytest.raises(GrantError, match="do not hold"):
        core.permissions.take_in(made.id, [later], by=giver)
    [own] = core.permissions.grants(giver)
    with pytest.raises(GrantError, match="themselves"):
        core.permissions.take_in(own.id, [later], by=giver)


def test_the_page_gives_a_package_and_says_yes(
    core: Core,  # noqa: F811
    client: TestClient,  # noqa: F811
    admin: Principal,  # noqa: F811
    agent: Principal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = core.identities.issue_token(admin.id, "t")[1]
    assert client.post(f"{API}/session", json={"token": token}, headers=ORIGIN).status_code == 200
    make_strong(core, client)
    offered: dict[str, Any] = {p["name"]: p for p in client.get(f"{API}/packages").json()}
    assert offered[WORK]["held"]
    assert "board" in offered[WORK]["places"]
    grants = f"{API}/principals/{agent.id}/grants"
    with monkeypatch.context() as old:
        _before(core, old, "tasks.task.close")
        assert client.post(grants, json={"role": WORK}, headers=ORIGIN).status_code == 201
    [shown] = client.get(grants).json()
    assert (shown["role"], shown["new"]) == (WORK, ["tasks.task.close"])
    path = f"{API}/grants/{shown['id']}/new"
    refused = client.post(path, json={"actions": ["docs.page.write"]}, headers=ORIGIN)
    assert refused.status_code == 400
    done = client.post(path, json={"actions": shown["new"]}, headers=ORIGIN)
    assert done.status_code == 200, done.text
    assert client.get(grants).json()[0]["new"] == []
    gone = client.post(f"{API}/grants/g_0/new", json={"actions": ["x"]}, headers=ORIGIN)
    assert gone.status_code == 404


def test_connecting_can_give_packages(
    core: Core,  # noqa: F811
    client: TestClient,  # noqa: F811
    admin: Principal,  # noqa: F811
) -> None:
    token = core.identities.issue_token(admin.id, "t")[1]
    client.post(f"{API}/session", json={"token": token}, headers=ORIGIN)
    make_strong(core, client)
    made = client.post(
        f"{API}/estate/connections",
        json={
            "name": "agent-new",
            "days": 1,
            "via": "bearer",
            "sort": "ai",
            "grants": [{"role": WORK}, {"role": "package:wiki.look"}],
        },
        headers=ORIGIN,
    )
    assert made.status_code == 201, made.text
    who = core.identities.by_name("agent-new")
    assert who is not None
    assert {"tasks.task.create", "docs.page.read"} <= _may(core, who)
