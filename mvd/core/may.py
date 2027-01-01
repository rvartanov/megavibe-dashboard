"""What one person or agent may do, and through what (ADR 0028 decision 16).

Rights are counted per way in: a key for a role has the rights of the roles of its owner, a key
without one has the single rights. Ways in that may do the same are told together. Everything comes
from the same answer as the check at each call (:meth:`Permissions.answers`).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any

from mvd.core import packages, removal, rights_list
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, direct_roles
from mvd.core.permissions import NO, Answer, Grant, HolderGrant
from mvd.core.roles import Role


def _through(core: Core) -> Callable[[Grant | HolderGrant], dict[str, Any]]:
    known: dict[tuple[str, str], str | None] = {}

    def through(grant: Grant | HolderGrant) -> dict[str, Any]:
        if isinstance(grant, Grant):
            return {"kind": "single", "id": grant.id, "name": None}
        kind, holder = grant.holder.kind, grant.holder.id
        if (kind, holder) not in known:
            found = core.roles.role(holder) if kind == "role" else core.roles.group(holder)
            known[kind, holder] = found.name if found else None
        return {"kind": kind, "id": holder, "name": known[kind, holder]}

    return through


def ways_of(core: Core) -> dict[str, list[tuple[str, str, str, Principal]]]:
    """``{principal id: its ways in}``. Only MVD's own agent works in a role without a key, in one
    role; anybody else can do nothing then."""
    found = rights_list.ways_in(core.store, core.identities, core.oauth)
    for who, ways in found.items():
        if any(way[1] == "role" for way in ways):
            own = removal.works_in(core, who)
            found[who] = [w for w in ways if w[1] != "role" or w[3].assignment == own]
    return found


def _named(
    core: Core, grants: Iterable[Grant | HolderGrant], rights: dict[str, rights_list.Places]
) -> None:
    """What asks for more than a right can differ between two places with the same right: keep
    every place a grant names in ``rights``, also when the right is the same around it."""
    also = {name for d in core.domains for name in d.also_asks} & rights.keys()
    for grant in grants if also else ():
        if grant.scope is None:
            continue
        for name in also:
            if core.permissions.gives(grant, core.actions.get(name)):
                here = rights_list.at(rights[name], grant.scope)
                rights[name] = {grant.scope: here, **rights[name]}


def _really(
    core: Core,
    who: Principal,
    answers: Callable[[str, str | None], Answer],
    refused: dict[tuple[str, str | None], dict[str, Any]],
) -> Callable[[str, str | None], Answer]:
    """The answer of the permission check, and of what an action asks beyond a right. What has the
    right but not the rest goes in ``refused``."""
    also = {name: check for d in core.domains for name, check in d.also_asks.items()}

    def answer(action: str, place: str | None) -> Answer:
        found = answers(action, place)
        if found.mode is None or action not in also or also[action](core, who, action, place):
            return found
        label = core.actions.get(action).label
        refused[action, place] = {"name": action, "label": label, "place": place}
        return NO

    return answer


def overview(core: Core, target: Principal) -> dict[str, Any]:
    """``may``: per set of ways in that can do the same, the lines of
    :func:`mvd.core.packages.lines`, and in ``refused`` the rights that do nothing because the
    action asks for more than a right. ``asleep``: the single rights that do not count for every
    way in; ``roles_asleep``: the roles, each with the assignment to switch it on by (none through a
    group)."""
    parts = packages.Packages.collect(core.domains)
    through = _through(core)
    ways = ways_of(core).get(target.id, [])
    ends = {t["id"]: t["expires_at"] for t in core.identities.tokens(target.id)}
    ends |= {c.id: c.expires_at for c in core.oauth.connections(target.id)}
    told: dict[str, dict[str, Any]] = {}
    for way_id, way, label, who in ways:
        rights = rights_list.of(core.permissions, core.actions, who)
        _named(core, core.permissions.effective_grants(who), rights)
        refused: dict[tuple[str, str | None], dict[str, Any]] = {}
        lines = packages.lines(
            parts,
            core.actions,
            rights,
            _really(core, who, core.permissions.answers(who), refused),
            through,
        )
        one = {"lines": lines, "refused": list(refused.values())}
        same = told.setdefault(json.dumps(one, sort_keys=True), {"ways": [], **one})
        same["ways"].append(
            {
                "way": way,
                "label": label,
                "ends_at": ends.get(way_id.partition(":")[2]),
                "limited": who.restriction is not None,
            }
        )
    # From before rights added up, and nobody said yes since (ADR 0028 decision 22).
    # Per way in: a right can count for one key and not for another.
    acting = [{g.id for g in core.permissions.effective_grants(who)} for *_, who in ways]
    with core.store.reading() as conn:
        adding = {role for _, role, _ in direct_roles(conn, target.id, adding=True)}
    only_in_a_role = all(who.assignment is not None for *_, who in ways)
    return {
        "may": list(told.values()),
        "asleep": [
            g.id
            for g in core.permissions.grants(target)
            if any(g.id not in counting for counting in acting)
        ],
        "roles_asleep": [
            {"assignment": given.id if given.principal else None, "name": role.name}
            for given, role in core.roles.live_roles(target)
            if role.id not in adding
        ]
        if not only_in_a_role
        else [],
    }


def of_role(core: Core, role: Role) -> dict[str, Any]:
    """What a role gives whoever acts in it: ``lines`` and ``refused`` as in :func:`overview`."""
    grants = core.permissions.holder_grants(role.holder)
    # Somebody in this role only. A role that is off opens nothing: the page says that once.
    acting = Principal(role.id, role.name, Kind.AGENT, True, assignment=role.id, role=role.name)
    held = core.permissions.answers(acting, held=grants)

    def answers(action: str, place: str | None) -> Answer:
        found = held(action, place)
        # Not what everybody may do without the role.
        return Answer(found.mode) if found.because else NO

    refused: dict[tuple[str, str | None], dict[str, Any]] = {}
    answer = _really(core, acting, answers, refused) if role.active else answers
    rights = rights_list.places_of(core.permissions, core.actions, grants, answers)
    _named(core, grants, rights)
    parts = packages.Packages.collect(core.domains)
    # What everybody may do anyway does not keep a role from a level, nor counts as its own.
    own = [a.name for a in core.actions if not a.everyone]
    lines = packages.lines(parts, core.actions, rights, answer, _through(core), own)
    return {
        "lines": [{**one, "everyone": False} for one in lines],
        "refused": list(refused.values()),
    }


def reach(core: Core, place: str) -> list[dict[str, Any]] | None:
    """Everybody who can do something on one place, such as ``machine:server-a``, with what and
    through what; None for a kind of place that no part answers
    for. Who has ways in that may not do the same
    comes once for each."""
    parts = packages.Packages.collect(core.domains)
    kind = place.partition(":")[0]
    if not any(kind in parts.places[part] for part, some in parts.reaching.items() if some):
        return None
    through = _through(core)
    shown = core.identities.display_names()
    found = []
    ways = ways_of(core)
    for target in core.identities.all():
        told: list[list[dict[str, Any]]] = []
        for *_, who in ways.get(target.id, []):
            answer = _really(core, who, core.permissions.answers(who), {})
            lines = packages.here(parts, core.actions, place, answer, through)
            if lines and lines not in told:
                told.append(lines)
        found += [
            {
                "id": target.id,
                "name": target.name,
                "display_name": shown.get(target.id),
                "kind": target.kind.value,
                "lines": lines,
            }
            for lines in told
        ]
    found.sort(key=lambda one: (one["kind"] != Kind.PERSON.value, one["name"]))
    return found
