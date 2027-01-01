"""Actions that are given one thing at a time (ADR 0027 decision 9). Made-up data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mvd.app import DOMAINS, build_core
from mvd.core.actions import Action, ActionRegistry, Risk
from mvd.core.context import Core, Forbidden
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.packages import Part
from mvd.core.permissions import GrantError, Mode, RoleTemplate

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
    roles=(RoleTemplate("sample-user", "x", (LOOK,)),),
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


def test_the_strictest_right_to_manage_counts(
    core: Core, admin: Principal, agent: Principal
) -> None:
    def give(**how: Any) -> None:
        core.permissions.grant(agent, by=admin, pattern=RUN, scope="thing:one", **how)

    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE, scope="thing:one")
    strict = core.permissions.grant(
        admin, by=admin, bootstrap=True, pattern=MANAGE, mode=Mode.APPROVE
    )
    with pytest.raises(GrantError, match="do not hold"):
        give()
    core.permissions.revoke(strict.id)
    role = core.roles.create_role("helper", by=admin)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE, mode=Mode.REPORT)
    with pytest.raises(GrantError, match="looser"):
        give()
    give(mode=Mode.REPORT)
    core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:one")  # a read has no mode
    other = core.identities.add("other", Kind.PERSON)
    core.permissions.grant(other, by=other, bootstrap=True, role="admin")
    core.permissions.grant(other, by=other, bootstrap=True, pattern=MANAGE)
    core.permissions.grant_holder(role.holder, by=other, pattern=MANAGE, mode=Mode.APPROVE)
    core.roles.assign(role.id, by=other, principal=admin)
    with pytest.raises(GrantError, match="do not hold"):
        give(mode=Mode.REPORT)


def test_who_only_has_it_does_not_hand_it_on(
    core: Core, admin: Principal, agent: Principal
) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    user = core.identities.add("user", Kind.PERSON)
    core.permissions.grant(user, by=admin, pattern=RUN, scope="thing:one")
    assert _may(core, user, RUN)
    with pytest.raises(GrantError, match="do not hold"):
        core.permissions.grant(agent, by=user, pattern=RUN, scope="thing:one/a")


def test_exceptions_and_an_end_bind_who_manages(
    core: Core, admin: Principal, agent: Principal
) -> None:
    soon = (datetime.now(UTC) + timedelta(days=1)).isoformat(timespec="seconds")
    core.permissions.grant(
        admin, by=admin, bootstrap=True, pattern=MANAGE, excluded=["thing:one"], ends_at=soon
    )
    for scope, end in (("thing:one", soon), ("thing:two", None)):
        with pytest.raises(GrantError):
            core.permissions.grant(agent, by=admin, pattern=LOOK, scope=scope, ends_at=end)
    core.permissions.grant(agent, by=admin, pattern=LOOK, scope="thing:two", ends_at=soon)
    assert _may(core, agent, LOOK, "thing:two/a")


def test_managing_is_not_using(core: Core, admin: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    assert not _may(core, admin)


def test_a_package_on_one_thing_counts(core: Core, admin: Principal, agent: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    core.permissions.grant(agent, by=admin, role="package:sample.look", scope="thing:one")
    assert _may(core, agent)
    assert not _may(core, agent, LOOK, "thing:two/a")
    with pytest.raises(GrantError, match="names what it is for"):
        core.permissions.grant(agent, by=admin, role="package:sample.look")


def test_a_template_never_counts(core: Core, admin: Principal, agent: Principal) -> None:
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    core.permissions.grant(agent, by=admin, bootstrap=True, role="sample-user", scope="thing:one")
    assert not _may(core, agent)


@pytest.mark.parametrize("giver", ["sample.thing.none", LOOK, RUN, "other.thing.manage"])
def test_it_is_given_by_a_risky_action_of_the_same_domain(giver: str) -> None:
    actions = (
        Action(MANAGE, Risk.RISKY, "x"),
        Action(RUN, Risk.WRITE, "x"),
        Action(LOOK, Risk.READ, "x", given_by=giver),
    )
    with pytest.raises(ValueError, match="cannot give it"):
        ActionRegistry().register(actions, domain="sample")


def test_an_action_for_everybody_is_not_given_by_name() -> None:
    with pytest.raises(ValueError, match="everybody"):
        Action("sample.thing.say", Risk.WRITE, "x", everyone=True, given_by=MANAGE)
