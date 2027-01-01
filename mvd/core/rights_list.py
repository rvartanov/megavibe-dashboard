"""What everybody may do, written down, and what differs between two of those lists.

ADR 0028 decision 21: before and after a change to how rights are counted, a list says for every
person, key and sign-in of an app each action, each place and the mode. The list asks
:meth:`Permissions.answers`, the same answer as the check at each call, so it cannot say something
else than what happens. It reads only.

A right changes only at a place that a grant, an exception or the limit of a key names. Asking
"everywhere" and each of those places therefore says it for every place: one that nobody named has
the answer of the nearest named place it lies in. Only a place that differs from that is kept.

A list also says what would hold if everybody who is paused were on again, and with them each role
that is off (``asleep``), so that a change does not go unseen until then. One role at a time: a
strict role that is off must not hide that another one became freer.

The list holds rights as :meth:`Permissions.answers` counts them. Rules that core or a domain adds
on top are not in it, so a change to one of those shows nothing here: what comes through a role is
never handed on, an order to a machine goes by the name of a role, some steps want a person as
themselves, who takes part in a conversation, the policy on a machine, and what a risky action asks
of a browser session. Nor is acting for somebody else: under a standing order, on a person's
instruction, or with a short signed token of an agent, which counts one of its roles.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from mvd.core import permissions as counting
from mvd.core.actions import ActionRegistry
from mvd.core.identity import MACHINE, Identities, Kind, Principal, direct_roles
from mvd.core.oauth import OAuth
from mvd.core.permissions import Answer, Grant, HolderGrant, Mode, Permissions
from mvd.core.storage import Store, utc_now

FORMAT = 1
EVERYWHERE = ""  # stands for "no place in particular": what holds where nothing else is said
NOT = "no"
WAYS = ("person", "key", "address", "app", "role")
# From the least to the most freedom.
_FREEDOM = {NOT: 0, Mode.APPROVE.value: 1, Mode.REPORT.value: 2, Mode.FREE.value: 3}

PEOPLE = "people"  # the first of ``asleep``: everybody on, and the roles as they are

Places = Mapping[str, str]  # place -> mode or NOT
Ways = dict[str, dict[str, Any]]  # id -> one way in


def at(places: Places, place: str) -> str:
    """The mode at ``place``: that of the nearest place in the list that holds it."""
    while place:
        if place in places:
            return places[place]
        place = place.rpartition("/")[0]
    return places.get(EVERYWHERE, NOT)


def of(permissions: Permissions, actions: ActionRegistry, who: Principal) -> dict[str, Places]:
    """``{action: places}`` for everything this principal may do somewhere."""
    limit = who.restriction
    limits = [] if limit is None else [limit.scope, *limit.also]
    answer = permissions.answers(who)
    return places_of(permissions, actions, permissions.effective_grants(who), answer, limits)


def places_of(
    permissions: Permissions,
    actions: ActionRegistry,
    grants: Sequence[Grant | HolderGrant],
    answer: Callable[[str, str | None], Answer],
    limits: Iterable[str | None] = (),
) -> dict[str, Places]:
    """``{action: places}`` of these grants, on every place they or ``limits`` name."""
    limits = [s for s in limits if s]
    found: dict[str, Places] = {}
    for action in actions:
        named = {EVERYWHERE, *limits}
        covered = action.everyone and any(
            answer(action.name, place or None).mode is not None for place in named
        )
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
    for token, via, label, who in identities.working_tokens():
        if who.kind is Kind.PERSON and who.restriction is None and who.assignment is None:
            continue  # this person's own session: the line above
        yield f"token:{token}", "address" if via == "url" else "key", label, who
    for grant, who in oauth.working_grants():
        yield f"app:{grant}", "app", "", who
    for who in everyone:
        with store.reading() as conn:
            filled = direct_roles(conn, who.id)
        for assignment, _, role in filled:
            # MVD's own agent acts in one role without a key, also when it has keys. For anybody
            # else this keeps each role in sight while another one of theirs is off.
            acting = replace(who, assignment=assignment, role=role, roles=(role,), adds=True)
            yield f"role:{assignment}", "role", "", acting


def ways_in(
    store: Store, identities: Identities, oauth: OAuth
) -> dict[str, list[tuple[str, str, str, Principal]]]:
    """``{principal id: its ways in}``, as :func:`_ways` has them."""
    found: dict[str, list[tuple[str, str, str, Principal]]] = {}
    for way in _ways(store, identities, oauth):
        found.setdefault(way[3].id, []).append(way)
    return found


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


def rules(permissions: Permissions, actions: ActionRegistry) -> str:
    """A mark of the code that decides: two lists with the same one do not show what an update
    changes in how rights are counted, only what changed in the rights."""
    said = [
        counting.COUNTING,
        sorted([r.name, *r.patterns] for r in permissions.roles()),
        sorted(
            [a.name, a.risk.value, a.person_decides, a.everyone, *filter(None, [a.given_by])]
            for a in actions
        ),
    ]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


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

    def asked() -> Ways:
        return ways(copy, permissions, actions, identities, oauth)

    def other(some: Ways) -> Ways:
        """Only what differs from now."""
        return {k: way for k, way in some.items() if now.get(k) != way}

    now = asked()
    with copy.transaction() as conn:
        conn.execute("UPDATE principal SET active = 1 WHERE active = 0 AND removed_at IS NULL")
        off = [str(r[0]) for r in conn.execute("SELECT id FROM role WHERE active = 0 ORDER BY id")]
    asleep = {PEOPLE: other(asked())}
    for role in off:
        with copy.transaction() as conn:
            conn.execute("UPDATE role SET active = 1 WHERE id = ?", (role,))
        asleep[f"role:{role}"] = other(asked())
        with copy.transaction() as conn:
            conn.execute("UPDATE role SET active = 0 WHERE id = ?", (role,))
    return {
        "format": FORMAT,
        "made_at": utc_now(),
        "version": version,
        "migrated": migrated,
        "rules": rules(permissions, actions),
        "actions": sorted(a.name for a in actions),
        "everyone": sorted(a.name for a in actions if a.everyone),
        "ways": now,
        "asleep": asleep,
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
    # Everybody may do it from the later list on: wider, and chosen (ADR 0028 decision 14).
    everyone: bool = False

    @property
    def wider(self) -> bool:
        return _FREEDOM[self.after] > _FREEDOM[self.before]


class NotAList(ValueError):
    """The data is not a list that :func:`everybody` made."""


class Migrated(ValueError):
    """The earlier list says what a newer version makes of the database, not what held."""


def _checked(data: Any) -> dict[str, Ways]:
    """What each way in may do: now (""), and each time with somebody or something on."""
    try:
        if data["format"] != FORMAT or not isinstance(data["migrated"], bool):
            raise NotAList
        named = [data["rules"], *data["actions"], *data.get("everyone", [])]
        if not all(isinstance(a, str) for a in named):
            raise NotAList
        now, asleep = data["ways"], data["asleep"]
        for some in (now, asleep[PEOPLE], *asleep.values()):
            for way in some.values():
                if not isinstance(way["name"], str) or way["way"] not in WAYS:
                    raise NotAList
                for places in way["rights"].values():
                    if not places or any(m not in _FREEDOM for m in places.values()):
                        raise NotAList
        return {"": now, **{k: {**now, **some} for k, some in asleep.items()}}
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
    everyone = set(after.get("everyone", [])) - set(before.get("everyone", []))
    found: dict[tuple[str, ...], Difference] = {}
    for when in dict.fromkeys(["", PEOPLE, *old, *new]):
        # A role that is on in one of the two lists, or not there, is counted there already.
        for d in between(old.get(when, old[PEOPLE]), new.get(when, new[PEOPLE]), known):
            key = (d.name, d.way, d.action, d.place, d.before, d.after)
            chosen = (
                d.action in everyone
                and (d.before, d.after) == (NOT, Mode.FREE.value)
                and not d.name.startswith(MACHINE)
            )
            found.setdefault(key, replace(d, asleep=when != "", everyone=chosen))
    return [found[key] for key in sorted(found)]


def between(old: Ways, new: Ways, known: Collection[str]) -> list[Difference]:
    """What differs, for each way in that is in one of the two; ``known``: the actions there
    already were."""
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
