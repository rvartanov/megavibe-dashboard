"""An action that everybody may do without a right (ADR 0028 decision 14), in the permission model
itself. Made-up actions: which real ones are for everybody, each domain says."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd.core import identity, permissions
from mvd.core.actions import Action, ActionRegistry, Risk
from mvd.core.identity import Identities, Kind, Principal, Restriction
from mvd.core.permissions import GrantError, Mode, Offer, Permissions
from mvd.core.storage import Store

TALK, FILE, ASSIGN = "chat.line.write", "chat.file.add", "chat.task.assign"


@pytest.fixture
def env(tmp_path: Path) -> tuple[Permissions, Identities]:
    store = Store(tmp_path / "s" / "mvd.db", [identity.SCHEMA, permissions.SCHEMA])
    registry = ActionRegistry()
    registry.register(
        (
            Action(TALK, Risk.WRITE, "x", everyone=True),
            Action(FILE, Risk.WRITE, "x"),
            Action(ASSIGN, Risk.WRITE, "x"),
        ),
        domain="chat",
    )
    return Permissions(store, registry), Identities(store)


@pytest.fixture
def admin(env: tuple[Permissions, Identities]) -> Principal:
    who = env[1].add("person-a", Kind.PERSON)
    env[0].grant(who, by=who, bootstrap=True, role="admin")
    return who


def test_everybody_may_without_a_right_and_nothing_more(
    env: tuple[Permissions, Identities],
) -> None:
    may, ids = env
    for name, kind in (("agent-a", Kind.AGENT), ("person-b", Kind.PERSON)):
        who = ids.add(name, kind)
        assert may.mode(who, TALK) is Mode.FREE
        assert may.mode(who, TALK, "chat:one") is Mode.FREE
        assert may.allowed_actions(who) == [TALK]
        assert may.allowed_actions(who, given=True) == []
        assert not may.allowed(who, FILE)


def test_not_who_is_off_a_machine_or_a_limited_key(env: tuple[Permissions, Identities]) -> None:
    may, ids = env
    who = ids.add("agent-a", Kind.AGENT)
    assert not may.allowed(replace(who, active=False), TALK)
    assert may.allowed_actions(replace(who, active=False)) == []
    other = replace(who, restriction=Restriction((FILE,)))
    assert not may.allowed(other, TALK)
    assert may.allowed_actions(other) == []
    machine = replace(who, name="machine.server-a")
    assert not may.allowed(machine, TALK)
    assert may.allowed_actions(machine) == []


def test_what_asks_first_still_asks_first(
    env: tuple[Permissions, Identities], admin: Principal
) -> None:
    may, ids = env
    who = ids.add("agent-a", Kind.AGENT)
    may.grant(who, by=admin, pattern=TALK, scope="chat:one", mode=Mode.APPROVE)
    assert may.mode(who, TALK, "chat:one") is Mode.APPROVE
    assert may.mode(who, TALK, "chat:two") is Mode.FREE
    # Nor until a day, after which it would be free.
    with pytest.raises(GrantError):
        may.grant(
            who,
            by=admin,
            pattern=TALK,
            mode=Mode.APPROVE,
            ends_at=(datetime.now(UTC) + timedelta(days=3)).isoformat(),
        )


def test_a_package_has_only_what_takes_a_right(env: tuple[Permissions, Identities]) -> None:
    may, _ = env
    look, work = "package:chat.look", "package:chat.work"
    may.add_packages(
        {
            look: Offer("chat", "look", (TALK,), frozenset()),
            work: Offer("chat", "work", (TALK, ASSIGN), frozenset()),
        }
    )
    assert {name: offer.actions for name, offer in may.packages().items()} == {work: (ASSIGN,)}


def test_a_risky_action_or_one_a_person_decides_is_never_for_everybody() -> None:
    for risk, decides in ((Risk.RISKY, False), (Risk.WRITE, True)):
        with pytest.raises(ValueError, match="not everybody"):
            Action("x.y.z", risk, "l", person_decides=decides, everyone=True)
