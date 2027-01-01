"""Actions that are given one thing at a time (ADR 0027 decision 9). Made-up data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mvd.app import DOMAINS, build_core
from mvd.core.actions import Action, Risk
from mvd.core.context import Core, Forbidden
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.packages import Part
from mvd.core.permissions import GrantError, Mode

LOOK, RUN, MANAGE = "sample.thing.read", "sample.thing.run", "sample.thing.manage"
SAMPLE = Domain(
    name="sample",
    label="domain.ai",
    icon="bot",
    actions=(
        Action(MANAGE, Risk.RISKY, "x", proposable=False),
        Action(LOOK, Risk.READ, "x", given_by=MANAGE),
        Action(RUN, Risk.WRITE, "x", given_by=MANAGE),
    ),
    packages=(Part("sample", look=(LOOK,), work=(RUN,), by_name=(MANAGE,), places=("thing",)),),
)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", domains=(*DOMAINS, SAMPLE))
    yield built
    built.store.close()


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    return who


@pytest.fixture
def agent(core: Core) -> Principal:
    return core.identities.add("agent-a", Kind.AGENT)


def _may(core: Core, who: Principal, action: str = LOOK, scope: str | None = "thing:one/a") -> bool:
    return core.permissions.allowed(who, action, scope)


def test_a_wide_right_opens_nothing(core: Core, admin: Principal, agent: Principal) -> None:
    everything = core.identities.add("all", Kind.PERSON)
    for pattern in ("*", "*.read", "sample.*"):
        core.permissions.grant(everything, by=admin, bootstrap=True, pattern=pattern)
    # Also not with a place: a wildcard never names the action.
    core.permissions.grant(
        everything, by=admin, bootstrap=True, pattern="sample.thing.*", scope="thing:one"
    )
    for who in (everything, admin):
        for action in (LOOK, RUN):
            assert not _may(core, who, action)
            assert not _may(core, who, action, None)
            assert action not in core.permissions.allowed_actions(who)
        with pytest.raises(Forbidden):
            core.perform(who, RUN, lambda: None, scope="thing:one/a")


def test_a_right_that_names_it_is_for_that_thing_alone(
    core: Core, admin: Principal, agent: Principal
) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:one")
    assert _may(core, agent)
    assert LOOK in core.permissions.allowed_actions(agent)
    assert not _may(core, agent, RUN)
    assert not _may(core, agent, LOOK, "thing:two/a")
    assert not _may(core, agent, LOOK, None)


def test_it_is_never_given_without_a_thing(core: Core, admin: Principal, agent: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    with pytest.raises(GrantError, match="names what it is for"):
        core.permissions.grant(agent, by=admin, pattern=LOOK)
    role = core.roles.create_role("helper", by=admin)
    with pytest.raises(GrantError, match="names what it is for"):
        core.permissions.grant_holder(role.holder, by=admin, pattern=LOOK)


def test_only_who_manages_the_thing_gives_it(
    core: Core, admin: Principal, agent: Principal
) -> None:
    with pytest.raises(GrantError, match="do not hold"):
        core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:one")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE, scope="thing:one")
    core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:one/a")
    for scope in ("thing:two", "thing:one-more"):
        with pytest.raises(GrantError, match="do not hold"):
            core.permissions.grant(agent, by=admin, pattern=LOOK, scope=scope)


def test_a_right_to_manage_that_asks_first_gives_nothing_on(
    core: Core, admin: Principal, agent: Principal
) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE, mode=Mode.APPROVE)
    with pytest.raises(GrantError, match="do not hold"):
        core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:one")


def test_managing_is_not_using(core: Core, admin: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    assert not _may(core, admin)


def test_a_package_on_one_thing_counts(core: Core, admin: Principal, agent: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    core.permissions.grant(agent, by=admin, role="package:sample.look", scope="thing:one")
    assert _may(core, agent)
    assert not _may(core, agent, LOOK, "thing:two/a")


def test_an_action_for_everybody_is_not_given_by_name() -> None:
    with pytest.raises(ValueError, match="everybody"):
        Action("sample.thing.say", Risk.WRITE, "x", everyone=True, given_by=MANAGE)
