"""Who is on a problem, and when a person has to hear about it all the same.

With "agents first" a problem goes to the agents, and people hear how it ended. That is only
safe with a fixed net under it: when nobody takes the problem up in time, or whoever did falls
silent, the people are told. The rules here are plain times, without AI: an agent that does not
run leaves no trace, and no trace means that the net goes off.

Everything here is pure: what is known about a problem in, a decision out. The domains that know
(cases, tasks) are brought together in ``mvd.app``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

# Per severity (1 is the most urgent): how long a problem may wait for someone to take it up, and
# how long whoever did may stay silent.
UNTAKEN = {1: timedelta(minutes=15), 2: timedelta(hours=1), 3: timedelta(hours=24)}
SILENT = {1: timedelta(hours=1), 2: timedelta(hours=4), 3: timedelta(hours=48)}
# Work that waits until a date is quiet until then, but never longer than this after the last word.
MOST_QUIET = timedelta(days=14)

# A web address, also without its scheme, as mail programs make a link of that.
_ADDRESS = re.compile(r"(?i)\S*://\S+|\bwww\.\S+|\b[\w-]+(\.[\w-]+)*\.[a-z]{2,}(:\d+)?/\S*")


@dataclass(frozen=True)
class Act:
    """Something someone wrote about a problem. ``did``: it is about work on it, so not only a
    first look. ``final``: the word it was closed with."""

    at: datetime
    by: str
    text: str
    did: bool = False
    final: bool = False


@dataclass(frozen=True)
class Care:
    """What is known about who is on a problem. The empty one means: nobody."""

    # The last sign of whoever is on it now; None when nobody is.
    taken_at: datetime | None = None
    # When the last one who was on it stopped, for the clock of the next.
    left_at: datetime | None = None
    quiet_until: datetime | None = None
    # What only a person can do.
    needs: Act | None = None
    acts: tuple[Act, ...] = ()

    @property
    def helped(self) -> bool:
        return any(a.did for a in self.acts)


def _latest(*moments: datetime | None) -> datetime | None:
    return max((m for m in moments if m is not None), default=None)


def merge(cares: Iterable[Care]) -> Care:
    """What several sources know about one problem."""
    all_of = list(cares)
    needs = max((c.needs for c in all_of if c.needs), key=lambda a: a.at, default=None)
    return Care(
        taken_at=_latest(*(c.taken_at for c in all_of)),
        left_at=_latest(*(c.left_at for c in all_of)),
        quiet_until=_latest(*(c.quiet_until for c in all_of)),
        needs=needs,
        acts=tuple(sorted((a for c in all_of for a in c.acts), key=lambda a: a.at)),
    )


def since(care: Care, moment: datetime) -> Care:
    """Only what was said since then: a case or a task can be older than the problem, and who was
    on an earlier one is not on this one by that."""

    def fresh(at: datetime | None) -> datetime | None:
        return at if at is not None and at >= moment else None

    taken = fresh(care.taken_at)
    return Care(
        taken_at=taken,
        left_at=fresh(care.left_at),
        quiet_until=care.quiet_until if taken else None,
        needs=care.needs if care.needs and care.needs.at >= moment else None,
        acts=tuple(a for a in care.acts if a.at >= moment),
    )


def due_at(care: Care, opened_at: datetime, severity: int) -> datetime:
    """When the people are told of a problem that is still there."""
    level = min(max(severity, 1), 3)
    if care.taken_at is None:
        return max(opened_at, care.left_at or opened_at) + UNTAKEN[level]
    due = care.taken_at + SILENT[level]
    if care.quiet_until is not None and level > 1:
        due = max(due, min(care.quiet_until, care.taken_at + MOST_QUIET))
    return due


def without_addresses(text: str, instead: str) -> str:
    """The text without web addresses: words an agent wrote go to a person in a mail from MVD, and
    what it read may have steered it."""
    return _ADDRESS.sub(instead, text)


def shortened(act: Act, most: int) -> Act:
    text = act.text.strip()
    return replace(act, text=text if len(text) <= most else f"{text[: most - 1].rstrip()}…")
