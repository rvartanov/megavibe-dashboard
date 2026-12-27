"""What one person or agent may do, and through what (ADR 0028 decision 16).

Rights are counted per way in: a key for a role has the rights of the roles of its owner, a key
without one has the single rights. Ways in that may do the same are told together. Everything comes
from the same answer as the check at each call (:meth:`Permissions.answers`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from mvd.core import packages, rights_list
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Grant, HolderGrant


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


def _ways(core: Core, target: Principal) -> list[tuple[str, str, str, Principal]]:
    found = rights_list.ways_of(core.store, core.identities, core.oauth, target.id)
    outside = [way for way in found if way[1] != "role"]
    # A role by itself only says something about who has no other way in.
    return outside or found


def overview(core: Core, target: Principal) -> dict[str, Any]:
    """``may``: per set of ways in that can do the same, the lines of
    :func:`mvd.core.packages.lines`. ``asleep``: the single rights that count for no way in."""
    parts = packages.Packages.collect(core.domains)
    through = _through(core)
    ways = _ways(core, target)
    ends = {t["id"]: t["expires_at"] for t in core.identities.tokens(target.id)}
    ends |= {c.id: c.expires_at for c in core.oauth.connections(target.id)}
    told: dict[str, dict[str, Any]] = {}
    for way_id, way, label, who in ways:
        rights = rights_list.of(core.permissions, core.actions, who)
        lines = packages.lines(parts, core.actions, rights, core.permissions.answers(who), through)
        same = told.setdefault(json.dumps(lines, sort_keys=True), {"ways": [], "lines": lines})
        same["ways"].append(
            {
                "way": way,
                "label": label,
                "ends_at": ends.get(way_id.partition(":")[2]),
                "limited": who.restriction is not None,
            }
        )
    as_itself = any(who.assignment is None for *_, who in ways)
    return {
        "may": list(told.values()),
        "asleep": []
        if as_itself or not target.active
        else [g.id for g in core.permissions.grants(target)],
        # A person acts as themselves: a role of theirs counts only with a key made for it.
        "roles_asleep": target.kind is Kind.PERSON
        and target.active
        and not any(who.assignment is not None for *_, who in ways)
        and bool(core.roles.live_roles(target)),
    }
