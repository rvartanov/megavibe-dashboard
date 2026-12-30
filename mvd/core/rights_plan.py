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
from mvd.core.permissions import Answer, Grant, Holder, HolderGrant, Mode, Permissions
from mvd.core.proposals import CONCIERGE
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
    store: Store
    permissions: Permissions
    actions: ActionRegistry
    identities: Identities
    roles: Roles
    ways: dict[str, list[Way]]
    everyone: list[Principal]  # who is on
    # What each way in may do.
    rights: dict[str, dict[str, rights_list.Places]]
    names: dict[str, str]  # of everybody, also who is off or removed
    ends: dict[str, str]  # way in -> when its key ends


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
    with store.reading() as conn:
        ends = dict(conn.execute("SELECT 'token:' || id, expires_at FROM token").fetchall())
    all_ = _All(
        store,
        permissions,
        actions,
        identities,
        roles,
        ways,
        [p for p in identities.all() if p.active],
        rights,
        {p.id: p.name for p in identities.all(removed=True)},
        {str(k): str(v or "") for k, v in ends.items()},
    )
    found = [
        *_sorts(all_),
        *_several(all_),
        *_connections(all_, open_tasks),
        *_double(all_),
        *_decides(all_),
        *_addresses(all_),
        *_renews(all_),
        *_asleep(all_),
        *_groups(all_),
        *_talking(all_, talks),
    ]
    return sorted(found, key=lambda i: i.step)  # stable: each kind stays together


def _keys(all_: _All, who: Principal) -> list[Way]:
    """The ways in that somebody holds. A role without a key is none."""
    return [way for way in all_.ways.get(who.id, []) if way[1] != "role"]


def _label(all_: _All, way: Way) -> dict[str, Any]:
    label = way[2] or way[0].partition(":")[2][:8]
    return {"way": way[1], "label": label, "ends": all_.ends.get(way[0], "")[:10]}


def _given(all_: _All) -> list[tuple[str | None, str | None, str, bool]]:
    """``(who, group, role, whether the role is on)`` of every role that is given and not past."""
    with all_.store.reading() as conn:
        rows = conn.execute(
            "SELECT a.principal, a.grp, r.name, r.active FROM assignment a"
            " JOIN role r ON r.id = a.role WHERE a.ended_at IS NULL"
            " AND (a.ends_at IS NULL OR datetime(a.ends_at) > datetime('now')) ORDER BY r.name"
        ).fetchall()
    return [(r[0], r[1], str(r[2]), bool(r[3])) for r in rows]


def _off(all_: _All) -> dict[str, list[str]]:
    """The roles that somebody has, also through a group, and that are switched off."""
    given = [(who, group, role) for who, group, role, on in _given(all_) if not on]
    found: dict[str, list[str]] = {}
    for one in all_.everyone if given else []:
        groups = {group.id for group in all_.roles.groups_of(one)}
        roles = {role for who, group, role in given if who == one.id or group in groups}
        if roles:
            found[one.id] = sorted(roles)
    return found


def _sorts(all_: _All) -> Iterator[Item]:
    off = _off(all_)
    for who in all_.identities.all():
        if not who.active:
            yield Item(3, "paused", who.name)
        elif who.id in off:
            lines = tuple({"name": role} for role in off[who.id])
            yield Item(3, "role_off", who.name, {"count": len(lines)}, lines, asks=True)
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
        elif who.id not in off:
            yield Item(3, "folded", who.name)


def _several(all_: _All) -> Iterator[Item]:
    """Decision 23: who has more than one key or app is split by hand."""
    persons = _keys_of_persons(all_)
    for who in all_.everyone:
        if who.kind is Kind.PERSON:
            lines = [_label(all_, w) for w in _keys(all_, who) if w[1] != "person"]
            lines += persons.get(who.id, [])
            if lines:
                yield Item(
                    3, "keys_of_person", who.name, {"count": len(lines)}, tuple(lines), asks=True
                )
            continue
        keys = _keys(all_, who)
        if len(keys) < 2:
            continue

        def does(way: Way) -> Any:
            # Not the rights only: what comes through a role is not handed on, for one.
            return all_.rights[way[0]], way[3].assignment, way[3].roles, way[3].restriction

        same = all(does(way) == does(keys[0]) for way in keys)
        yield Item(
            3,
            "keys_same" if same else "keys_differ",
            who.name,
            {"count": len(keys)},
            tuple(_label(all_, way) for way in keys),
            asks=True,
        )


def _keys_of_persons(all_: _All) -> dict[str, list[dict[str, Any]]]:
    """The keys that are a person as themselves, and that MVD did not make for a passkey, a
    password or a link to sign in with."""
    with all_.store.reading() as conn:
        own = {
            str(r[0])
            for r in conn.execute(
                "SELECT token FROM passkey UNION SELECT token FROM password_token"
                " UNION SELECT token FROM web_session WHERE by_link = 1"
            )
        }
    found: dict[str, list[dict[str, Any]]] = {}
    for token, via, label, who in all_.identities.working_tokens():
        if who.kind is not Kind.PERSON or who.restriction is not None or token in own:
            continue
        if who.assignment is None:
            way = (f"token:{token}", "address" if via == "url" else "key", label, who)
            found.setdefault(who.id, []).append(_label(all_, way))
    return found


def _connections(all_: _All, open_tasks: Callable[[Collection[str]], int]) -> Iterator[Item]:
    parties: dict[str, list[str]] = {}
    for one, head in all_.identities.connected().items():
        parties.setdefault(head, []).append(one)
    for head, under in sorted(parties.items(), key=lambda p: all_.names[p[0]]):
        shared = open_tasks([head, *under])
        yield Item(
            3,
            "connections",
            all_.names[head],
            {"count": len(under), "tasks": shared},
            tuple({"name": name} for name in sorted(all_.names[u] for u in under)),
            asks=shared > 0,
        )


def _double(all_: _All) -> Iterator[Item]:
    shown = all_.identities.display_names()
    roles = {r.name: [r.name, *filter(None, [r.display_name])] for r in all_.roles.roles()}
    for who in all_.identities.all():
        names = [who.name, *([shown[who.id]] if who.id in shown else [])]
        same = tuple(
            {"name": role}
            for role, called in roles.items()
            if any(same_name(one, other) for one in called for other in names)
        )
        if same:
            yield Item(3, "double", who.name, {"count": len(same)}, same, asks=True)


def _decides(all_: _All) -> Iterator[Item]:
    """Decision 10: an AI approves no risky action any more. Only in the Concierge's role can one
    approve at all; the right to decide does nothing for another AI."""
    for who in all_.everyone:
        if who.kind is Kind.PERSON:
            continue
        ways = all_.ways.get(who.id, [])
        # It decides by that role alone, whatever other roles it has.
        concierge = [way for way in ways if way[1] == "role" and way[3].role == CONCIERGE]
        free = {
            action.name
            for way in concierge
            for action in all_.actions
            if action.risk is Risk.RISKY and action.proposable
            if set(all_.rights[way[0]].get(action.name, {}).values())
            & {Mode.FREE.value, Mode.REPORT.value}
        }
        if free:
            lines = tuple({"action": name} for name in sorted(free))
            yield Item(3, "decides", who.name, {"count": len(lines)}, lines)
        elif not concierge and any(a in all_.rights[way[0]] for way in ways for a in DECIDES):
            yield Item(3, "decides_nothing", who.name)


def _addresses(all_: _All) -> Iterator[Item]:
    """Decision 9: no new address for who has a risky right. What works keeps working."""
    for who in all_.everyone:
        if not any(way[1] == "address" for way in all_.ways.get(who.id, [])):
            continue
        held = [grant for some in _sources(all_, who).values() for grant in some]
        risky = sorted(
            action.name
            for action in all_.actions
            if action.risk is Risk.RISKY and any(all_.permissions.gives(g, action) for g in held)
        )
        if risky:
            lines = tuple({"action": name} for name in risky)
            yield Item(3, "address_risky", who.name, {"count": len(risky)}, lines)


def _renews(all_: _All) -> Iterator[Item]:
    """Decision 29: a key that replaces itself keeps its end."""
    for who in all_.everyone:
        # Only the key of a role can.
        keys = [w for w in _keys(all_, who) if w[1] == "key" and w[3].assignment is not None]
        if who.kind is not Kind.PERSON and keys:
            yield Item(4, "ends", who.name, lines=tuple(_label(all_, way) for way in keys))


def _sources(all_: _All, who: Principal) -> dict[str, list[Grant | HolderGrant]]:
    """Every grant of somebody, by where it comes from, whether it counts or not."""
    itself = replace(who, assignment=None, role=None, roles=(), restriction=None)
    holders = [group.holder for group in all_.roles.groups_of(itself)]
    roles = {role.id: role.holder for _, role in all_.roles.live_roles(itself)}
    return {
        "rights": list(all_.permissions.grants(itself)),
        "groups": [g for h in holders for g in all_.permissions.holder_grants(h)],
        "roles": [g for h in roles.values() for g in all_.permissions.holder_grants(h)],
    }


def _asleep(all_: _All) -> Iterator[Item]:
    """Decision 22: what does not count today stays asleep until a yes. What that yes would do."""
    for who in all_.everyone:
        # Who has no key acts in its role without one, as MVD's own Concierge does.
        ways = _keys(all_, who) or all_.ways.get(who.id, [])
        for source, grants in _sources(all_, who).items():
            before: dict[str, dict[str, Any]] = {}
            after: dict[str, dict[str, Any]] = {}
            for way in ways:
                counts = {g.id for g in all_.permissions.effective_grants(way[3])}
                more = [g for g in grants if g.id not in counts]
                if not more:
                    continue
                named = {"name": who.name, "way": way[1], "label": way[2]}
                before[way[0]] = {**named, "rights": all_.rights[way[0]]}
                rights = _together(all_, way[3], more, role=source == "roles")
                after[way[0]] = {**named, "rights": rights}
            if not before:
                continue
            lines: list[dict[str, Any]] = []
            for d in rights_list.between(before, after, [a.name for a in all_.actions]):
                one = {"action": d.action, "place": d.place, "before": d.before, "after": d.after}
                if one not in lines:
                    lines.append(one)
            kind = f"asleep_{source}"
            if lines:
                yield Item(4, kind, who.name, {"count": len(lines)}, tuple(lines), asks=True)
            else:
                yield Item(4, "asleep_same", who.name, {"source": source})


def _together(
    all_: _All, acting: Principal, more: Iterable[Grant | HolderGrant], *, role: bool
) -> dict[str, rights_list.Places]:
    held = [*all_.permissions.effective_grants(acting), *more]
    limit = acting.restriction
    now, then = all_.permissions.answers(acting), all_.permissions.answers(acting, held=held)

    def answer(action: str, place: str | None) -> Answer:
        said = then(action, place)
        # What a person decides asks first when it comes through a role (decision 5).
        new = role and said.mode is not None and now(action, place).mode is None
        if new and all_.actions.get(action).person_decides:
            return Answer(Mode.APPROVE, said.because)
        return said

    limits = [] if limit is None else [limit.scope, *limit.also]
    return rights_list.places_of(all_.permissions, all_.actions, held, answer, limits)


def _groups(all_: _All) -> Iterator[Item]:
    groups = {group.id: group.name for group in all_.roles.groups()}
    given = _given(all_)
    for id_, name in groups.items():
        inside = sorted(all_.names.get(m) or groups.get(m, m) for m in all_.roles.members(id_))
        lines: list[dict[str, Any]] = [{"member": m} for m in inside]
        lines += [{"role": role} for _, group, role, _ in given if group == id_]
        for grant in all_.permissions.holder_grants(Holder("group", id_)):
            lines.append({"gives": grant.pattern or grant.role, "place": grant.scope or ""})
        yield Item(5, "group", name, {"count": len(inside)}, tuple(lines), asks=True)


def _talking(all_: _All, talks: Collection[str]) -> Iterator[Item]:
    """Decision 14: everybody can talk with everybody, except a machine."""
    everywhere = {rights_list.EVERYWHERE: Mode.FREE.value}
    for who in all_.everyone:
        keys = _keys(all_, who)
        if who.name.startswith(MACHINE):
            continue
        # A key that is limited to some actions stays limited.
        free = [way for way in keys if way[3].restriction is None]
        if any(all_.rights[way[0]].get(action) != everywhere for way in free for action in talks):
            yield Item(5, "talks", who.name)
