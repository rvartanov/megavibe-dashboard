"""What steps 3 to 5 of ADR 0028 would change, for whom: a dry run that only reads.

It says what the decisions mean for the people, agents, keys and rights that are there now, so the
maintainer can choose before anything changes. It changes nothing and decides nothing: what it
cannot know, such as whether a key belongs to an AI or to a program, stands there as a question.

It is no proof of what the code of those steps will do. That is what the two lists of
:mod:`mvd.core.rights_list` are for, one before and one after each step.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from mvd.core import rights_list
from mvd.core.actions import ActionRegistry, Risk
from mvd.core.identity import MACHINE, Identities, Kind, Principal, same_name
from mvd.core.oauth import OAuth
from mvd.core.permissions import Grant, HolderGrant, Permissions
from mvd.core.roles import Roles
from mvd.core.storage import Store

DECIDES = ("core.proposal.decide", "core.approval.decide")

Way = tuple[str, str, str, Principal]  # as in rights_list


@dataclass(frozen=True)
class Item:
    """One thing for one name. ``kind`` has the text ``cli.plan.<kind>``; ``lines`` come under it.
    ``asks``: the maintainer has to choose something."""

    step: int
    kind: str
    name: str
    values: dict[str, Any] = field(default_factory=dict)
    lines: tuple[dict[str, Any], ...] = ()
    asks: bool = False


@dataclass(frozen=True)
class _All:
    permissions: Permissions
    actions: ActionRegistry
    identities: Identities
    roles: Roles
    ways: dict[str, list[Way]]
    everyone: list[Principal]
    # What each way in may do.
    rights: dict[str, dict[str, rights_list.Places]]

    def called(self, principal_id: str) -> str:
        return next((p.name for p in self.everyone if p.id == principal_id), principal_id)


def everything(
    store: Store,
    permissions: Permissions,
    actions: ActionRegistry,
    identities: Identities,
    oauth: OAuth,
    roles: Roles,
    *,
    open_tasks: Callable[[Collection[str]], int],
    talks: Collection[str],
) -> list[Item]:
    """``open_tasks`` counts the open tasks of these principals; ``talks`` are the actions of
    talking, which everybody can do from step 5 on."""
    ways = rights_list.ways_in(store, identities, oauth)
    rights = {
        way_id: rights_list.of(permissions, actions, who)
        for some in ways.values()
        for way_id, _, _, who in some
    }
    all_ = _All(
        permissions,
        actions,
        identities,
        roles,
        ways,
        [p for p in identities.all() if p.active],
        rights,
    )
    found = [
        *_sorts(all_),
        *_several(all_),
        *_connections(all_, open_tasks),
        *_double(all_),
        *_decides(all_),
        *_addresses(all_),
        *_asleep(all_),
        *_groups(all_),
        *_talking(all_, talks),
    ]
    return sorted(found, key=lambda i: i.step)  # stable: each kind stays together


def _keys(all_: _All, who: Principal) -> list[Way]:
    """The ways in that somebody holds. A role without a key is none."""
    return [way for way in all_.ways.get(who.id, []) if way[1] != "role"]


def _label(way: Way) -> dict[str, Any]:
    return {"way": way[1], "label": way[2] or way[0].partition(":")[2][:8]}


def _sorts(all_: _All) -> Iterator[Item]:
    for who in all_.identities.all():
        if not who.active:
            yield Item(3, "paused", who.name)
    for who in all_.everyone:
        if who.kind is Kind.PERSON:
            continue
        kinds = {way[1] for way in _keys(all_, who)}
        if who.name.startswith(MACHINE):
            yield Item(3, "sort_machine", who.name)
        elif "app" in kinds:
            yield Item(3, "sort_ai", who.name)
        elif kinds:
            yield Item(3, "sort_ask", who.name, asks=True)
        elif all_.ways.get(who.id):
            yield Item(3, "sort_no_key", who.name, asks=True)
        else:
            yield Item(3, "folded", who.name)


def _several(all_: _All) -> Iterator[Item]:
    """Decision 23: who has more than one key or app is split by hand."""
    for who in all_.everyone:
        keys = _keys(all_, who)
        if who.kind is Kind.PERSON:
            keys = [way for way in keys if way[1] != "person"]
        elif len(keys) < 2:
            continue
        if not keys:
            continue
        first = all_.rights[keys[0][0]]
        same = all(all_.rights[way[0]] == first for way in keys)
        if who.kind is Kind.PERSON:
            kind = "keys_of_person"
        else:
            kind = "keys_same" if same else "keys_differ"
        yield Item(
            3, kind, who.name, {"count": len(keys)}, tuple(_label(w) for w in keys), asks=True
        )


def _connections(all_: _All, open_tasks: Callable[[Collection[str]], int]) -> Iterator[Item]:
    parties: dict[str, list[str]] = {}
    for one, head in all_.identities.connected().items():
        parties.setdefault(head, []).append(one)
    for head, under in sorted(parties.items(), key=lambda p: all_.called(p[0])):
        shared = open_tasks([head, *under])
        yield Item(
            3,
            "connections",
            all_.called(head),
            {"count": len(under), "tasks": shared},
            tuple({"name": name} for name in sorted(all_.called(u) for u in under)),
            asks=shared > 0,
        )


def _double(all_: _All) -> Iterator[Item]:
    for role in all_.roles.roles():
        for who in all_.everyone:
            if same_name(role.name, who.name):
                yield Item(3, "double", who.name, asks=True)


def _decides(all_: _All) -> Iterator[Item]:
    """Decision 10: an AI approves no risky action any more."""
    for who in all_.everyone:
        held = {
            action
            for way in all_.ways.get(who.id, [])
            for action in DECIDES
            if action in all_.rights[way[0]]
        }
        if held and who.kind is not Kind.PERSON:
            yield Item(3, "decides", who.name)


def _addresses(all_: _All) -> Iterator[Item]:
    """Decision 9: no new address for who has a risky right. What works keeps working."""
    for who in all_.everyone:
        risky = {
            action
            for way in all_.ways.get(who.id, [])
            if way[1] == "address"
            for action in all_.rights[way[0]]
            if all_.actions.get(action).risk is Risk.RISKY
        }
        if risky:
            lines = tuple({"action": a} for a in sorted(risky))
            yield Item(3, "address_risky", who.name, {"count": len(risky)}, lines)


def _asleep(all_: _All) -> Iterator[Item]:
    """Decision 22: what does not count today stays asleep until a yes. What that yes would do."""
    for who in all_.everyone:
        for kind in ("asleep_rights", "asleep_roles"):
            before: dict[str, dict[str, Any]] = {}
            after: dict[str, dict[str, Any]] = {}
            some = False
            for way in _keys(all_, who):
                acting = way[3]
                if (acting.assignment is not None) != (kind == "asleep_rights"):
                    continue
                more = _other(all_, acting)
                if not more:
                    continue
                some = True
                named = {"name": who.name, "way": way[1], "label": way[2]}
                before[way[0]] = {**named, "rights": all_.rights[way[0]]}
                after[way[0]] = {**named, "rights": _together(all_, acting, more)}
            if not some:
                continue
            lines: list[dict[str, Any]] = []
            for d in rights_list.between(before, after, [a.name for a in all_.actions]):
                one = {"action": d.action, "place": d.place, "before": d.before, "after": d.after}
                if one not in lines:
                    lines.append(one)
            if lines:
                yield Item(4, kind, who.name, {"count": len(lines)}, tuple(lines), asks=True)
            else:
                yield Item(4, f"{kind}_same", who.name)


def _other(all_: _All, acting: Principal) -> list[Grant | HolderGrant]:
    """The grants of who acts like this that do not count for this way in."""
    itself = replace(acting, assignment=None, role=None, roles=())
    if acting.assignment is not None:
        return all_.permissions.effective_grants(itself)
    found: dict[str, Grant | HolderGrant] = {}
    for _, role in all_.roles.live_roles(itself):
        for grant in all_.permissions.holder_grants(role.holder):
            found[grant.id] = grant
    return list(found.values())


def _together(
    all_: _All, acting: Principal, more: Iterable[Grant | HolderGrant]
) -> dict[str, rights_list.Places]:
    held = [*all_.permissions.effective_grants(acting), *more]
    limit = acting.restriction
    return rights_list.places_of(
        all_.permissions,
        all_.actions,
        held,
        all_.permissions.answers(acting, held=held),
        [] if limit is None else [limit.scope, *limit.also],
    )


def _groups(all_: _All) -> Iterator[Item]:
    for group in all_.roles.groups():
        yield Item(5, "group", group.name, {"count": len(all_.roles.members(group.id))}, asks=True)


def _talking(all_: _All, talks: Collection[str]) -> Iterator[Item]:
    """Decision 14: everybody can talk with everybody, except a machine."""
    for who in all_.everyone:
        keys = _keys(all_, who)
        if who.name.startswith(MACHINE) or not keys:
            continue
        # A key that is limited to some actions stays limited.
        free = [way for way in keys if way[3].restriction is None]
        if any(action not in all_.rights[way[0]] for way in free for action in talks):
            yield Item(5, "talks", who.name)
