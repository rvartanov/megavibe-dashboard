"""The one permission model: default deny, templates, scopes and risky actions."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mvd.core import identity, permissions
from mvd.core.actions import Action, ActionRegistry, Risk
from mvd.core.identity import Identities, Kind, Principal
from mvd.core.permissions import GrantError, Holder, Mode, Permissions, RoleTemplate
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


def test_an_exception_takes_an_object_out_of_a_grant(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    boss, who = _who(ids, "boss"), _who(ids, "who")
    perms.grant(boss, by=boss, pattern="security.secret.read", bootstrap=True)
    grant = perms.grant(who, by=boss, pattern="security.secret.read", excluded=["vault:Private"])
    assert grant.excluded == ("vault:Private",)
    assert perms.grants(who)[0].excluded == ("vault:Private",)
    assert perms.allowed(who, "security.secret.read", "vault:Infra")
    assert perms.allowed(who, "security.secret.read", "vault:Later")  # a future folder
    assert not perms.allowed(who, "security.secret.read", "vault:Private")
    assert not perms.allowed(who, "security.secret.read", "vault:Private/child")
    assert perms.allowed(who, "security.secret.read", "vault:PrivateNot")


def test_a_more_specific_grant_still_reaches_inside_an_exception(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    boss, who = _who(ids, "boss"), _who(ids, "who")
    perms.grant(boss, by=boss, pattern="security.secret.read", bootstrap=True)
    perms.grant(who, by=boss, pattern="security.secret.read", excluded=["vault:A"])
    perms.grant(who, by=boss, pattern="security.secret.read", scope="vault:A/open")
    assert perms.allowed(who, "security.secret.read", "vault:A/open/x")
    assert not perms.allowed(who, "security.secret.read", "vault:A/closed")


def test_exceptions_must_lie_inside_the_scope(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    boss, who = _who(ids, "boss"), _who(ids, "who")
    perms.grant(boss, by=boss, pattern="security.secret.read", bootstrap=True)
    bad: list[object] = [
        ["vault:B"],  # outside vault:A
        ["vault:A"],  # the scope itself
        ["vault:A/x", "vault:A/x/y"],  # one inside another
        ["not a scope"],
        "vault:A/x",  # a string, not a list
        [f"vault:A/{n}" for n in range(51)],
    ]
    for excluded in bad:
        with pytest.raises(GrantError):
            perms.grant(
                who,
                by=boss,
                pattern="security.secret.read",
                scope="vault:A",
                excluded=excluded,  # type: ignore[arg-type]
            )
    assert perms.grants(who) == []


def test_nobody_hands_on_past_their_own_exceptions(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    root, mid, low = _who(ids, "root"), _who(ids, "mid"), _who(ids, "low")
    perms.grant(root, by=root, pattern="security.secret.read", bootstrap=True)
    perms.grant(mid, by=root, pattern="security.secret.read", excluded=["vault:P"])
    # Without the exception, or covering it, it reaches further than mid's own grant.
    with pytest.raises(GrantError):
        perms.grant(low, by=mid, pattern="security.secret.read")
    with pytest.raises(GrantError):
        perms.grant(low, by=mid, pattern="security.secret.read", scope="vault:P/x")
    # The same or a wider exception, or a scope beside it, is fine.
    perms.grant(low, by=mid, pattern="security.secret.read", excluded=["vault:P"])
    perms.grant(low, by=mid, pattern="security.secret.read", scope="vault:Q")
    perms.grant(
        low, by=mid, pattern="security.secret.read", scope="vault:R", excluded=["vault:R/s"]
    )
    assert not perms.allowed(low, "security.secret.read", "vault:P")
    assert perms.allowed(low, "security.secret.read", "vault:Q")


def test_a_role_grant_keeps_its_exceptions(tmp_path: Path) -> None:
    from mvd.core.roles import Roles

    store = Store(tmp_path / "s" / "mvd.db", [identity.SCHEMA, permissions.SCHEMA])
    registry = ActionRegistry()
    registry.register(ACTIONS[3:], domain="security")
    perms = Permissions(store, registry)
    ids = Identities(store)
    roles = Roles(store, ids, perms)
    boss = ids.add("boss", Kind.PERSON)
    perms.grant(boss, by=boss, pattern="security.secret.read", bootstrap=True)
    role = roles.create_role("reader", by=boss)
    grant = perms.grant_holder(
        role.holder, by=boss, pattern="security.secret.read", excluded=["vault:P"]
    )
    assert perms.holder_grants(Holder("role", role.id))[0].excluded == ("vault:P",)
    assert grant.excluded == ("vault:P",)


def test_percent_encoded_scopes_hold_any_name(env: tuple[Permissions, Identities]) -> None:
    from mvd.core.permissions import scope_segment, valid_scope

    assert scope_segment("Infra") == "Infra"
    assert scope_segment("My keys") == "My%20keys"
    assert scope_segment(".hidden") == "%2Ehidden"
    assert scope_segment("a.b-c_d") == "a.b-c_d"
    assert scope_segment("café") == "caf%C3%A9"
    assert scope_segment("..") == "%2E."
    assert scope_segment("a/b") == "a%2Fb"
    for good in ("vault:My%20keys", "vault:caf%C3%A9/x", "vault:%2E.", "vault:" + "a" * 1000):
        assert valid_scope(good), good
    assert valid_scope("vault:" + scope_segment("界" * 128))
    assert valid_scope("vault:" + scope_segment("\U0001f511" * 128))  # 4-byte characters
    for bad in (
        "vault:a%2",
        "vault:a%2f",
        "vault:%",
        "vault:a b",
        "vault:..",
        "vault:" + "a" * 2100,
    ):
        assert not valid_scope(bad), bad
    perms, ids = env
    boss, who = _who(ids, "boss"), _who(ids, "who")
    perms.grant(boss, by=boss, pattern="security.secret.read", bootstrap=True)
    perms.grant(who, by=boss, pattern="security.secret.read", scope="vault:My%20keys")
    assert perms.allowed(who, "security.secret.read", "vault:My%20keys/sub")
    assert not perms.allowed(who, "security.secret.read", "vault:My%20keys2")


def test_a_domain_spells_its_scopes_one_way(env: tuple[Permissions, Identities]) -> None:
    perms, ids = env
    boss, who = _who(ids, "boss"), _who(ids, "a")
    role = Holder("role", "unknown")
    perms.add_scope_checks({"repo": lambda scope: scope == scope.lower()})
    with pytest.raises(ValueError, match="twice"):
        perms.add_scope_checks({"repo": lambda scope: True})
    grant = {"by": boss, "bootstrap": True, "pattern": "monitoring.incident.close"}
    with pytest.raises(GrantError, match="invalid scope"):
        perms.grant(who, **grant, scope="repo:Acme/app")  # type: ignore[arg-type]
    # An exception that never matches would leave nothing out, so it is refused too.
    for scope in ("repo:acme", None):
        with pytest.raises(GrantError, match="in the exceptions"):
            perms.grant(who, **grant, scope=scope, excluded=["repo:acme/App"])  # type: ignore[arg-type]
    with pytest.raises(GrantError, match="invalid scope"):
        perms.grant_holder(role, by=boss, pattern="monitoring.incident.close", scope="repo:Acme")
    perms.grant(who, **grant, scope="repo:acme", excluded=["repo:acme/app"])  # type: ignore[arg-type]
    assert not perms.allowed(who, "monitoring.incident.close", "repo:acme/app")
    # Other scope types keep only the general rules.
    perms.grant(who, **grant, scope="service:Web")  # type: ignore[arg-type]


def test_within_another_principal_needs_both_on_the_same_object(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    person, agent = _who(ids, "a"), _who(ids, "b")
    read, close = "monitoring.incident.read", "monitoring.incident.close"
    perms.grant(person, by=person, bootstrap=True, pattern=read, scope="host:one")
    perms.grant(person, by=person, bootstrap=True, pattern=close)
    perms.grant(person, by=person, bootstrap=True, pattern="security.secret.read")
    perms.grant(agent, by=agent, bootstrap=True, pattern=read, excluded=["host:two"])
    perms.grant(agent, by=agent, bootstrap=True, pattern=close, mode="approve")
    both = replace(person, within=agent)
    assert perms.allowed(both, read, "host:one")
    assert not perms.allowed(both, read, "host:two")  # neither the person nor the agent
    assert not perms.allowed(both, read, "host:three")  # the agent only
    assert not perms.allowed(both, "security.secret.read")  # the person only
    assert perms.mode(person, close) is Mode.FREE
    assert perms.mode(both, close) is Mode.APPROVE
    assert set(perms.allowed_actions(both)) == {read, close}
    perms.grant(person, by=person, bootstrap=True, pattern=read)
    assert perms.allowed(both, read, "host:three")
    assert not perms.allowed(both, read, "host:two")  # the agent's exception
    gone = replace(both, within=replace(agent, active=False))
    assert perms.allowed_actions(gone) == []
    assert not perms.allowed(gone, read, "host:one")


def test_what_a_principal_asks_first_waits_for_an_approval(
    env: tuple[Permissions, Identities],
) -> None:
    perms, ids = env
    who, other = _who(ids, "a"), _who(ids, "b")
    read, close = "monitoring.incident.read", "monitoring.incident.close"
    asking = replace(who, asks=frozenset({read, close}))
    assert perms.mode(asking, close) is None  # it never adds a right
    for one in (who, other):
        perms.grant(one, by=one, bootstrap=True, pattern="monitoring.*")
    assert perms.mode(who, close) is Mode.FREE
    assert perms.mode(asking, close) is Mode.APPROVE
    assert perms.mode(asking, read) is Mode.FREE  # looking is never asked
    assert perms.mode(replace(asking, within=other), close) is Mode.APPROVE
    assert perms.mode(replace(other, within=asking), close) is Mode.APPROVE
