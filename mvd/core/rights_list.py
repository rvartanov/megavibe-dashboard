"""What everybody may do, written down, and what differs between two of those lists.

ADR 0028 decision 21: before and after a change to how rights are counted, a list says for every
person, key and sign-in of an app each action, each place and the mode. The list asks
:meth:`Permissions.answers`, the same answer as the check at each call, so it cannot say something
else than what happens. It reads only.

A right changes only at a place that a grant, an exception or the limit of a key names. Asking
"everywhere" and each of those places therefore says it for every place: one that nobody named has
the answer of the nearest named place it lies in. Only a place that differs from that is kept.

Not in the list, because they are not a right: who takes part in a conversation, the policy on a
machine, and the steps a risky action asks of a browser session.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from mvd.core.actions import ActionRegistry
from mvd.core.identity import Identities, Kind, Principal
from mvd.core.oauth import OAuth
from mvd.core.permissions import Mode, Permissions
from mvd.core.storage import utc_now

FORMAT = 1
EVERYWHERE = ""  # stands for "no place in particular": what holds where nothing else is said
NOT = "no"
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


def _ways(identities: Identities, oauth: OAuth) -> Iterator[tuple[str, str, str, Principal]]:
    """``(id, way, label, principal)`` of everyone who can come in now."""
    for person in identities.all():
        if person.kind is Kind.PERSON and person.active:
            yield f"person:{person.id}", "person", "", person
    for token, via, label, who in identities.working_tokens():
        if who.kind is Kind.PERSON and who.restriction is None and who.assignment is None:
            continue  # this person's own session: the line above
        yield f"token:{token}", "address" if via == "url" else "key", label, who
    for grant, who in oauth.working_grants():
        yield f"app:{grant}", "app", "", who


def everybody(
    permissions: Permissions, actions: ActionRegistry, identities: Identities, oauth: OAuth
) -> dict[str, Any]:
    """The whole list, ready for a file. It holds names and places, never a key."""
    return {
        "format": FORMAT,
        "made_at": utc_now(),
        "actions": sorted(a.name for a in actions),
        "ways": {
            way_id: {
                "name": who.name,
                "kind": who.kind.value,
                "way": way,
                "label": label,
                "roles": list(who.roles),
                "rights": of(permissions, actions, who),
            }
            for way_id, way, label, who in _ways(identities, oauth)
        },
    }


@dataclass(frozen=True)
class Difference:
    """One way in that may do something else at a place (and at what lies in it)."""

    way: str
    name: str
    kind: str  # person, key, address or app
    action: str
    place: str
    before: str
    after: str
    # The way in, or the action, is only in the later list.
    new_way: bool = False
    new_action: bool = False

    @property
    def wider(self) -> bool:
        return _FREEDOM[self.after] > _FREEDOM[self.before]


class NotAList(ValueError):
    """The data is not a list that :func:`everybody` made."""


def _checked(data: Any) -> dict[str, dict[str, Any]]:
    try:
        if data["format"] != FORMAT or not isinstance(data["actions"], list):
            raise NotAList
        ways: dict[str, dict[str, Any]] = data["ways"]
        for way in ways.values():
            if not all(isinstance(way[k], str) for k in ("name", "way")):
                raise NotAList
            for places in way["rights"].values():
                if not places or any(m not in _FREEDOM for m in places.values()):
                    raise NotAList
    except (KeyError, TypeError, AttributeError):
        raise NotAList from None
    return ways


def differences(before: Any, after: Any) -> list[Difference]:
    """Everything that is wider or narrower in ``after``, by name, action and place. Raises
    :class:`NotAList`."""
    old, new = _checked(before), _checked(after)
    known = set(before["actions"])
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
    return sorted(found, key=lambda d: (d.name, d.way, d.action, d.place))
