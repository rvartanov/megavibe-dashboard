"""The action registry: everything a person or agent can do in MVD has a name.

An action is named ``<domain>.<object>.<verb>``, for example
``monitoring.incident.close``. Each domain registers its actions with a risk
level when the app is assembled. Permissions, the audit log, the API and the
MCP server all work from this one list, so there is one path to every action.

Risk levels:

- ``read``: looks only; not written to the audit log.
- ``write``: changes something; always audited.
- ``risky``: changes something that is hard to undo or reaches outside;
  always audited, and role templates grant it only on purpose.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

_PART = r"[a-z][a-z0-9_]*"
ACTION_NAME = re.compile(rf"{_PART}\.{_PART}\.{_PART}")

# Actions MVD once had. A right on one of them can still stand in a role; it gives nothing, so
# it never stops anyone from handing that role out. Such a name never comes back, or the old
# right would suddenly give something. An action that goes away gets its name here.
RETIRED = frozenset(
    {
        "communication.overview.read",
        "docs.overview.read",
        "monitoring.overview.read",
        "system.overview.read",
    }
)


class Risk(StrEnum):
    READ = "read"
    WRITE = "write"
    RISKY = "risky"


@dataclass(frozen=True)
class Action:
    """One thing that can be done. ``label`` is an i18n key."""

    name: str
    risk: Risk
    label: str
    # Changes to who may do what (ADR 0003 decision 6): an agent, or anyone acting as
    # a role, needs a person's approval for these, whatever mode their grant has.
    person_decides: bool = False
    # Whether someone without the right may propose it (ADR 0003 decision 15). Off for
    # actions whose route checks the caller's own holdings (handing on rights, tokens):
    # those are asked for as requestable rights instead.
    proposable: bool = True
    # Everybody may do it without a right (ADR 0028 decision 14): each person, AI and program that
    # is on, but not the account of a machine. A right that asks first still asks first, and a key
    # that is limited to other actions stays limited. The domain checks who takes part.
    everyone: bool = False
    # An action on things from outside MVD, given one thing at a time (ADR 0027 decision 9): only a
    # right that names this action and a place counts, never a wildcard, a template or a right for
    # everywhere. So a new thing is open to nobody, whatever they may do elsewhere. This is the
    # action whose holders give that right, without having it themselves.
    given_by: str = ""

    def __post_init__(self) -> None:
        if not ACTION_NAME.fullmatch(self.name):
            raise ValueError(f"action name must be domain.object.verb: {self.name!r}")
        if self.everyone and (self.risk is Risk.RISKY or self.person_decides):
            raise ValueError(f"not everybody can have {self.name!r}")
        if self.given_by and self.everyone:
            raise ValueError(f"{self.name!r} is for everybody or given by name")

    @property
    def domain(self) -> str:
        return self.name.split(".", 1)[0]

    @property
    def audited(self) -> bool:
        return self.risk is not Risk.READ


class UnknownActionError(KeyError):
    """No action with this name is registered."""


class ActionRegistry:
    """All registered actions. A name can be registered once."""

    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}

    def register(self, actions: Iterable[Action], *, domain: str) -> None:
        actions = tuple(actions)
        named = {a.name: a for a in actions}
        for action in actions:
            if action.given_by:
                giver = named.get(action.given_by)
                # Risky, or a wildcard would hand the right on after all.
                if giver is None or giver.risk is not Risk.RISKY or giver.given_by:
                    raise ValueError(f"{action.name}: {action.given_by} cannot give it")
            if action.domain != domain:
                raise ValueError(f"{action.name} does not belong to domain {domain}")
            if action.name in RETIRED:
                raise ValueError(f"action {action.name} is retired: choose another name")
            if action.name in self._actions:
                raise ValueError(f"action {action.name} is registered twice")
            self._actions[action.name] = action

    def get(self, name: str) -> Action:
        try:
            return self._actions[name]
        except KeyError:
            raise UnknownActionError(name) from None

    def __contains__(self, name: object) -> bool:
        return name in self._actions

    def __iter__(self) -> Iterator[Action]:
        return iter(sorted(self._actions.values(), key=lambda a: a.name))

    def matching(self, pattern: str) -> list[Action]:
        """Actions matched by a grant pattern (see :func:`pattern_matches`)."""
        return [a for a in self if pattern_matches(pattern, a.name)]


def pattern_matches(pattern: str, name: str) -> bool:
    """Whether a grant pattern covers an action name.

    A pattern is an exact action name, or a prefix ending in ``.*``
    (``monitoring.*``, ``monitoring.incident.*``), or ``*`` for everything.
    """
    if pattern == "*":
        return True
    if pattern.endswith(".*"):
        return name.startswith(pattern[:-1])
    return pattern == name
