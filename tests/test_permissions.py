"""The one permission model: default deny, templates, scopes and risky actions."""

from __future__ import annotations

from pathlib import Path

import pytest

from mvd.core import identity, permissions
from mvd.core.actions import Action, ActionRegistry, Risk
from mvd.core.identity import Identities, Kind, Principal
from mvd.core.permissions import GrantError, Permissions, RoleTemplate
from mvd.core.storage import Store

ACTIONS = (
    Action("monitoring.incident.read", Risk.READ, "x"),
    Action("monitoring.incident.close", Risk.WRITE, "x"),
    Action("monitoring.config.wipe", Risk.RISKY, "x"),
    Action("security.secret.read", Risk.READ, "x"),
)


@pytest.fixture
def env(tmp_path: Path) -> tuple[Permissions, Identities]:
    store = Store(tmp_path / "s" / "mvd.db", [identity.SCHEMA, permissions.SCHEMA])
    registry = ActionRegistry()
    registry.register(ACTIONS[:3], domain="monitoring")
    registry.register(ACTIONS[3:], domain="security")
    perms = Permissions(store, registry)
    perms.add_roles([RoleTemplate("watcher", "x", ("monitoring.incident.*",))])
    return perms, Identities(store)


def _who(ids: Identities, name: str) -> Principal:
    return ids.add(name, Kind.AGENT)


def test_default_is_deny(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    who = _who(ids, "a")
    assert not perms.allowed(who, "monitoring.incident.read")
    assert perms.allowed_actions(who) == []


def test_viewer_reads_but_never_writes(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    who = _who(ids, "a")
    perms.grant(who, by=who, bootstrap=True, role="viewer")
    assert perms.allowed(who, "monitoring.incident.read")
    assert perms.allowed(who, "security.secret.read")
    assert not perms.allowed(who, "monitoring.incident.close")


def test_wildcards_never_cover_risky_actions(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    who = _who(ids, "a")
    perms.grant(who, by=who, bootstrap=True, pattern="monitoring.*")
    assert perms.allowed(who, "monitoring.incident.close")
    assert not perms.allowed(who, "monitoring.config.wipe")


def test_grants_cannot_exceed_the_granter(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    boss, other = _who(ids, "boss"), _who(ids, "other")
    perms.grant(boss, by=boss, bootstrap=True, role="watcher", scope="service:web")
    with pytest.raises(GrantError, match="themselves"):
        perms.grant(boss, by=boss, role="viewer")
    with pytest.raises(GrantError, match="do not hold"):
        perms.grant(other, by=boss, role="watcher")
    perms.grant(other, by=boss, role="watcher", scope="service:web/disk")
    assert perms.allowed(other, "monitoring.incident.close", "service:web/disk")


def test_admin_template_does_not_hand_out_risky_actions(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    who = _who(ids, "a")
    perms.grant(who, by=who, bootstrap=True, role="admin")
    assert perms.allowed(who, "monitoring.incident.close")
    assert not perms.allowed(who, "monitoring.config.wipe")
    perms.grant(who, by=who, bootstrap=True, pattern="monitoring.config.wipe")
    assert perms.allowed(who, "monitoring.config.wipe")


def test_domain_templates_and_scopes(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    who = _who(ids, "a")
    perms.grant(who, by=who, bootstrap=True, role="watcher", scope="service:web")
    assert perms.allowed(who, "monitoring.incident.close", "service:web")
    assert perms.allowed(who, "monitoring.incident.close", "service:web/disk")
    assert not perms.allowed(who, "monitoring.incident.close", "service:webshop")
    assert not perms.allowed(who, "monitoring.incident.close")
    assert not perms.allowed(who, "security.secret.read", "service:web")


def test_unknown_actions_and_inactive_principals_are_refused(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    who = _who(ids, "a")
    perms.grant(who, by=who, bootstrap=True, role="admin")
    assert not perms.allowed(who, "monitoring.unknown.read")
    ids.set_active(who.id, False)
    inactive = ids.get(who.id)
    assert inactive is not None
    assert not perms.allowed(inactive, "monitoring.incident.read")


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"role": "viewer", "pattern": "*"},
        {"role": "nope"},
        {"pattern": "x.y.*"},
        {"role": "viewer", "scope": "bad scope"},
    ],
)
def test_bad_grants_are_refused(
    env: tuple[Permissions, Identities], kwargs: dict[str, str]
) -> None:
    perms, ids = env
    who = _who(ids, "a")
    with pytest.raises(GrantError):
        perms.grant(who, by=who, bootstrap=True, **kwargs)


def test_revoke(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    who = _who(ids, "a")
    grant = perms.grant(who, by=who, bootstrap=True, role="viewer")
    perms.revoke(grant.id)
    assert not perms.allowed(who, "monitoring.incident.read")


def test_a_delegated_wildcard_needs_the_wildcard_itself(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    boss, other = _who(ids, "boss"), _who(ids, "other")
    # Holding every current incident action one by one is not holding "incident.*".
    for name in ("monitoring.incident.read", "monitoring.incident.close"):
        perms.grant(boss, by=boss, bootstrap=True, pattern=name)
    with pytest.raises(GrantError, match="do not hold"):
        perms.grant(other, by=boss, pattern="monitoring.incident.*")
    perms.grant(boss, by=boss, bootstrap=True, pattern="monitoring.*")
    perms.grant(other, by=boss, pattern="monitoring.incident.*")
    assert perms.allowed(other, "monitoring.incident.close")
