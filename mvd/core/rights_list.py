"""What everybody may do, written down, and what differs between two of those lists.

ADR 0028 decision 21: before and after a change to how rights are counted, a list says for every
person, key and sign-in of an app each action, each place and the mode. The list asks
:meth:`Permissions.answers`, the same answer as the check at each call, so it cannot say something
else than what happens. It reads only.

A right changes only at a place that a grant, an exception or the limit of a key names. Asking
"everywhere" and each of those places therefore says it for every place: one that nobody named has
the answer of the nearest named place it lies in. Only a place that differs from that is kept.

A list also says what would hold if everybody who is paused and every role that is off were on
again (``asleep``), so that a change does not go unseen until then.

The list holds rights as :meth:`Permissions.answers` counts them. Rules that core or a domain adds
on top are not in it, so a change to one of those shows nothing here: what comes through a role is
never handed on, an order to a machine goes by the name of a role, some steps want a person as
themselves, who takes part in a conversation, the policy on a machine, and what a risky action asks
of a browser session. Nor is acting for somebody else: under a standing order, on a person's
instruction, or with a short signed token of an agent, which counts one of its roles.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from mvd.core.actions import ActionRegistry
from mvd.core.identity import Identities, Kind, Principal, acting_roles, direct_roles
from mvd.core.oauth import OAuth
from mvd.core.permissions import Mode, Permissions
from mvd.core.storage import Store, utc_now

FORMAT = 1
EVERYWHERE = ""  # stands for "no place in particular": what holds where nothing else is said
NOT = "no"
WAYS = ("person", "key", "address", "app", "role")
# From the least to the most freedom.
_FREEDOM = {NOT: 0, Mode.APPROVE.value: 1, Mode.REPORT.value: 2, Mode.FREE.value: 3}

Places = Mapping[str, str]  # place -> mode or NOT


def at(places: Places, place: str) -> str:
    """The mode at ``place``: that of the nearest place in the list that holds it."""
    while place:
        if place in places:
            return places[place]
        place = place.rpartition("/")[0]
    return places.get(EVERYWHERE, NOT)


def of(permissions: Permissions, actions: ActionRegistry, who: Principal) -> dict[str, Places]:
    """``{action: places}`` for everything this principal may do somewhere."""
    answer = permissions.answers(who)
    grants = permissions.effective_grants(who)
    limit = who.restriction
    limits = [] if limit is None else [limit.scope, *limit.also]
    found: dict[str, Places] = {}
    for action in actions:
        named = {EVERYWHERE, *(s for s in limits if s)}
        covered = False
        for grant in grants:
            if permissions.gives(grant, action):
                covered = True
                named.update(s for s in (grant.scope, *grant.excluded) if s)
        if not covered:
            continue
        places: dict[str, str] = {}
        for place in sorted(named, key=lambda p: (p.count("/"), p != EVERYWHERE, p)):
            mode = answer(action.name, place or None).mode
            said = NOT if mode is None else mode.value
            if said != at(places, place):
                places[place] = said
        if places:
            found[action.name] = places
    return found


def _ways(
    store: Store, identities: Identities, oauth: OAuth
) -> Iterator[tuple[str, str, str, Principal]]:
    """``(id, way, label, principal)`` of everyone who can act now."""
    everyone = [who for who in identities.all() if who.active]
    for who in everyone:
        if who.kind is Kind.PERSON:
            yield f"person:{who.id}", "person", "", who
    outside = set()
    for token, via, label, who in identities.working_tokens():
        outside.add(who.id)
        if who.kind is Kind.PERSON and who.restriction is None and who.assignment is None:
            continue  # this person's own session: the line above
        yield f"token:{token}", "address" if via == "url" else "key", label, who
    for grant, who in oauth.working_grants():
        outside.add(who.id)
        yield f"app:{grant}", "app", "", who
    for who in everyone:
        if who.kind is Kind.AGENT and who.id not in outside:
            # MVD's own agent acts in its role without a key.
            with store.reading() as conn:
                filled = direct_roles(conn, who.id)
                if not filled:
                    continue
                assignment, _, role = filled[0]
                roles = acting_roles(conn, who, role)
            yield (
                f"role:{who.id}",
                "role",
                "",
                replace(who, assignment=assignment, role=role, roles=roles),
            )


def ways(
    store: Store,
    permissions: Permissions,
    actions: ActionRegistry,
    identities: Identities,
    oauth: OAuth,
) -> dict[str, dict[str, Any]]:
    """What everybody who can act now may do."""
    return {
        way_id: {
            "name": who.name,
            "kind": who.kind.value,
            "way": way,
            "label": label,
            "roles": list(who.roles),
            "rights": of(permissions, actions, who),
        }
        for way_id, way, label, who in _ways(store, identities, oauth)
    }


def everybody(
    copy: Store,
    permissions: Permissions,
    actions: ActionRegistry,
    identities: Identities,
    oauth: OAuth,
    *,
    version: str,
    migrated: bool,
) -> dict[str, Any]:
    """The whole list, ready for a file. It holds names and places, never a key.

    Only for a ``copy`` of the database that is thrown away: this switches everybody and every role
    on in it, to say what is ``asleep``. ``migrated``: whether this version first had to bring the
    copy up to date, so that the list says what will hold and not what holds."""
    now = ways(copy, permissions, actions, identities, oauth)
    with copy.transaction() as conn:
        conn.execute("UPDATE principal SET active = 1 WHERE active = 0 AND removed_at IS NULL")
        conn.execute("UPDATE role SET active = 1 WHERE active = 0")
    awake = ways(copy, permissions, actions, identities, oauth)
    return {
        "format": FORMAT,
        "made_at": utc_now(),
        "version": version,
        "migrated": migrated,
        "actions": sorted(a.name for a in actions),
        "ways": now,
        # Only what differs from ``ways``.
        "asleep": {k: way for k, way in awake.items() if now.get(k) != way},
    }


@dataclass(frozen=True)
class Difference:
    """One way in that may do something else at a place (and at what lies in it)."""

    way: str
    name: str
    kind: str  # one of WAYS
    action: str
    place: str
    before: str
    after: str
    # The way in, or the action, is only in the later list.
    new_way: bool = False
    new_action: bool = False
    # Only once whoever is paused, or a role that is off, is switched on again.
    asleep: bool = False

    @property
    def wider(self) -> bool:
        return _FREEDOM[self.after] > _FREEDOM[self.before]


class NotAList(ValueError):
    """The data is not a list that :func:`everybody` made."""


class Migrated(ValueError):
    """The earlier list says what a newer version makes of the database, not what held."""


Ways = dict[str, dict[str, Any]]


def _checked(data: Any) -> tuple[Ways, Ways]:
    """The ways in as they are, and as they are with everybody switched on."""
    try:
        if data["format"] != FORMAT or not isinstance(data["migrated"], bool):
            raise NotAList
        if not all(isinstance(a, str) for a in data["actions"]):
            raise NotAList
        for some in (data["ways"], data["asleep"]):
            for way in some.values():
                if not isinstance(way["name"], str) or way["way"] not in WAYS:
                    raise NotAList
                for places in way["rights"].values():
                    if not places or any(m not in _FREEDOM for m in places.values()):
                        raise NotAList
        return data["ways"], {**data["ways"], **data["asleep"]}
    except (KeyError, TypeError, AttributeError):
        raise NotAList from None


def differences(before: Any, after: Any) -> list[Difference]:
    """Everything that is wider or narrower in ``after``, by name, way in, action and place, also
    what only shows once somebody is switched on again. Raises :class:`NotAList`, and
    :class:`Migrated` for an earlier list that cannot be trusted as one."""
    old, new = _checked(before), _checked(after)
    if before["migrated"]:
        raise Migrated
    known = set(before["actions"])
    found = _between(old[0], new[0], known)
    seen = {(d.way, d.action, d.place, d.before, d.after) for d in found}
    found += [
        replace(d, asleep=True)
        for d in _between(old[1], new[1], known)
        if (d.way, d.action, d.place, d.before, d.after) not in seen
    ]
    return sorted(found, key=lambda d: (d.name, d.way, d.action, d.place, d.asleep))


def _between(old: Ways, new: Ways, known: set[str]) -> list[Difference]:
    found = []
    for way in sorted({*old, *new}):
        was, now = old.get(way), new.get(way)
        one = now or was
        assert one is not None  # noqa: S101 (from one of the two)
        had = was["rights"] if was else {}
        has = now["rights"] if now else {}
        for action in sorted({*had, *has}):
            a, b = had.get(action, {}), has.get(action, {})
            told: dict[str, tuple[str, str]] = {}
            for place in sorted({EVERYWHERE, *a, *b}, key=lambda p: (p.count("/"), p != "", p)):
                pair = at(a, place), at(b, place)
                around = place.rpartition("/")[0]
                while around and around not in told:
                    around = around.rpartition("/")[0]
                same_as = told.get(around if around in told else EVERYWHERE)
                told[place] = pair
                if pair[0] != pair[1] and pair != same_as:
                    found.append(
                        Difference(
                            way,
                            one["name"],
                            one["way"],
                            action,
                            place,
                            *pair,
                            new_way=was is None,
                            new_action=action not in known,
                        )
                    )
    return found
