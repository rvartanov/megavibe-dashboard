"""Rights in words a person can read (ADR 0028 decision 12).

Each part of MVD has at most three levels, look, work and manage, each with the ones before it.
What is risky, or decides about others, stands apart: always by name, never along with a level.
What everybody has for their own account stands apart too. A domain says in its contract where each
of its actions belongs; every action is in exactly one place.

This says how rights are shown and in which packages they can be given (:meth:`Packages.offers`).
The check is :meth:`Permissions.answers`, and what a page shows here comes from that same answer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mvd.core.actions import ActionRegistry
from mvd.core.permissions import Answer, Grant, HolderGrant, Offer
from mvd.core.rights_list import EVERYWHERE, Places

if TYPE_CHECKING:
    from mvd.core.domain import Domain

LEVELS = ("look", "work", "manage")
BY_NAME = "by_name"
OWN = "own"


@dataclass(frozen=True)
class Part:
    """Where some actions belong. Several domains may add to one part; ``name`` has the i18n key
    ``rights.part.<name>``. ``places`` are the kinds of scope its actions are checked on.

    ``on_one`` are the actions checked on one such place, and ``on_all`` those checked without a
    place that still reach each of them. Only a part that says so can tell who reaches a place."""

    name: str
    look: tuple[str, ...] = ()
    work: tuple[str, ...] = ()
    manage: tuple[str, ...] = ()
    by_name: tuple[str, ...] = ()
    own: tuple[str, ...] = ()
    places: tuple[str, ...] = ()
    on_one: tuple[str, ...] = ()
    on_all: tuple[str, ...] = ()

    def items(self) -> Iterable[tuple[str, str]]:
        for kind in (*LEVELS, BY_NAME, OWN):
            for action in getattr(self, kind):
                yield action, kind


@dataclass
class Packages:
    """Every part with its levels, put together from the domains."""

    # part -> level (or BY_NAME, OWN) -> actions
    parts: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    where: dict[str, tuple[str, str]] = field(default_factory=dict)
    places: dict[str, set[str]] = field(default_factory=dict)
    # part -> action -> whether it is checked on the place itself
    reaching: dict[str, dict[str, bool]] = field(default_factory=dict)

    @classmethod
    def collect(cls, domains: Iterable[Domain]) -> Packages:
        made = cls()
        for domain in domains:
            for part in domain.packages:
                kinds = made.parts.setdefault(part.name, {})
                made.places.setdefault(part.name, set()).update(part.places)
                reaching = made.reaching.setdefault(part.name, {})
                reaching.update(dict.fromkeys(part.on_one, True))
                reaching.update(dict.fromkeys(part.on_all, False))
                for action, kind in part.items():
                    if action in made.where:
                        raise ValueError(f"action {action} is in two places")
                    made.where[action] = (part.name, kind)
                    kinds.setdefault(kind, []).append(action)
        return made

    def offers(self) -> dict[str, Offer]:
        """Every package to give, by ``package:<part>.<level>``: a level with all before it."""
        found = {}
        for part, kinds in self.parts.items():
            actions: list[str] = []
            for level in LEVELS:
                if kinds.get(level):
                    actions += kinds[level]
                    found[f"package:{part}.{level}"] = Offer(
                        part, level, tuple(actions), frozenset(self.places[part])
                    )
        return found

    def foreign(self, part: str, place: str) -> bool:
        """Whether a place is only of other parts, such as a folder of the vault for the tasks: a
        right limited to it does nothing here. A kind that no part names stays in view."""
        kind = place.partition(":")[0]
        return kind not in self.places[part] and any(kind in k for k in self.places.values())

    def level(
        self, part: str, held: Iterable[str], among: Iterable[str] | None = None
    ) -> str | None:
        """The highest level of which somebody has everything, with all of what comes before;
        with ``among``, everything of these actions."""
        only = None if among is None else set(among)
        has = set(held)
        found = None
        for level in LEVELS:
            actions = self.parts[part].get(level, [])
            if only is not None:
                actions = [a for a in actions if a in only]
            if not has.issuperset(actions):
                break
            if actions:
                found = level
        return found


def lines(
    packages: Packages,
    actions: ActionRegistry,
    rights: Mapping[str, Places],
    answer: Callable[[str, str | None], Answer],
    through: Callable[[Grant | HolderGrant], dict[str, Any]],
    among: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """One line per part and place: the level (of the actions ``among``, or of all), every action
    with its mode, and through what.

    ``rights`` is what :func:`mvd.core.rights_list.of` says; a place inside another one has a line
    of its own only when something differs there."""
    found = []
    for part, kinds in packages.parts.items():
        mine = [a for some in kinds.values() for a in some if a in rights]
        places = {place for a in mine for place in rights[a]}
        named = {EVERYWHERE, *(p for p in places if not packages.foreign(part, p))}
        told: dict[str, dict[str, str]] = {}
        for place in sorted(named, key=lambda p: (p.count("/"), p != EVERYWHERE, p)):
            answers = {a: answer(a, place or None) for a in mine}
            modes = {a: one.mode.value for a, one in answers.items() if one.mode is not None}
            around = place
            while around and around not in told:
                around = around.rpartition("/")[0]
            before = told.get(around, {})
            told[place] = modes
            if modes == before:
                continue
            line = _line(packages, actions, part, place, answers, through, among)
            # Where less is allowed than around it, also when that is nothing.
            line["inside"] = around or None if before else None
            line["except"] = bool(before) and not modes
            found.append(line)
    return found


def here(
    packages: Packages,
    actions: ActionRegistry,
    place: str,
    answer: Callable[[str, str | None], Answer],
    through: Callable[[Grant | HolderGrant], dict[str, Any]],
) -> list[dict[str, Any]]:
    """One line per part that knows this kind of place, with what may be done to it."""
    found = []
    for part, reaching in packages.reaching.items():
        if place.partition(":")[0] not in packages.places[part]:
            continue
        answers = {a: answer(a, place if one else None) for a, one in reaching.items()}
        if any(one.mode is not None for one in answers.values()):
            found.append(_line(packages, actions, part, place, answers, through, reaching))
    return found


def _line(
    packages: Packages,
    actions: ActionRegistry,
    part: str,
    place: str,
    answers: Mapping[str, Answer],
    through: Callable[[Grant | HolderGrant], dict[str, Any]],
    among: Iterable[str] | None = None,
) -> dict[str, Any]:
    modes = {a: one.mode.value for a, one in answers.items() if one.mode is not None}
    because = {g.id: g for a, one in answers.items() if a in modes for g in one.because}
    return {
        "part": part,
        "place": place or None,
        "inside": None,
        "except": False,
        "level": packages.level(part, modes, among),
        "actions": [
            {
                "name": a,
                "label": actions.get(a).label,
                "risk": actions.get(a).risk.value,
                "level": packages.where[a][1],
                "mode": mode,
            }
            for a, mode in modes.items()
        ],
        "through": _told(through(g) for g in because.values()),
        # Something in it needs no right: everybody may do it (decision 14).
        "everyone": any(one.mode is not None and not one.because for one in answers.values()),
    }


def _told(some: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each reason once: a role with ten rights is one reason."""
    found: list[dict[str, Any]] = []
    for one in some:
        if one not in found:
            found.append(one)
    return found
