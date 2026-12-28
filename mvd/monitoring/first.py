"""Agents first: which notices of a problem go out, and which wait or are not needed.

With ``monitoring.notices.first`` on ``agents`` a problem goes to the agents through its case, and
people hear of it when only they can go on or when nobody is on it (:mod:`mvd.core.care` has the
times), and only then, or at severity 1, also how it ended. Every notice still goes into the
outbox with the incident; here is decided what happens to it. So nothing is lost when this is
turned off again.

Everything here is pure: no clock, no database.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime

from mvd.core.care import Act, Care, End, by_person, due_at, ended, name_of
from mvd.monitoring.store import RECOVERY_ACTOR, Incident, Notice


class How(enum.StrEnum):
    NEEDS_YOU = "needs_you"  # only a person can go on
    UNTAKEN = "untaken"  # nobody took it up in time
    SILENT = "silent"  # somebody did, and was not heard of since
    SOLVED = "solved"
    PASSED = "passed"  # over by itself


@dataclass(frozen=True)
class Story:
    """What a person is told about a problem besides its measurements."""

    how: How
    acts: tuple[Act, ...] = ()
    needs: Act | None = None
    bad: tuple[str, str] | None = None  # what was wrong, en and nl


@dataclass(frozen=True)
class Decision:
    """Of the notices of one incident: the one that goes out now, and those not needed any more.
    What is in neither waits."""

    send: Notice | None = None
    story: Story | None = None
    drop: list[Notice] = field(default_factory=list)


def _choose(waiting: list[Notice], story: Story) -> Decision:
    """One notice for the whole: the newest that says most."""
    order = ("reminder", "opened", "worsened", "recovered")
    best = max(waiting, key=lambda n: (order.index(n.kind) if n.kind in order else 0, n.id))
    return Decision(best, story, [n for n in waiting if n is not best])


def _open(
    incident: Incident, waiting: list[Notice], care: Care, told_at: datetime | None, now: datetime
) -> Decision:
    if care.needs is not None:
        if told_at is not None and told_at >= care.needs.at:
            return Decision(drop=waiting)  # said once; it is up to them now
        return _choose(waiting, Story(How.NEEDS_YOU, needs=care.needs))
    if now < due_at(care, datetime.fromisoformat(incident.opened_at), incident.severity):
        return Decision()
    how = How.UNTAKEN if care.taken_at is None else How.SILENT
    return _choose(waiting, Story(how, care.acts))


def _closed(
    incident: Incident, waiting: list[Notice], care: Care, told_at: datetime | None, now: datetime
) -> Decision:
    by = incident.closed_by or RECOVERY_ACTOR
    if by_person(by) or not any(n.kind == "recovered" for n in waiting):
        return Decision(drop=waiting)  # whoever closed it knows
    if told_at is None and incident.severity != 1:
        return Decision(drop=waiting)  # nobody heard of it, so its end is no news
    closed_at = datetime.fromisoformat(incident.closed_at or incident.opened_at)
    by_hand = by != RECOVERY_ACTOR
    end = ended(care, closed_at, by_hand, now)
    if end is End.WAIT:
        return Decision()
    if end is End.PASSED:
        return _choose(waiting, Story(How.PASSED, care.acts))
    acts = care.acts
    if by_hand and incident.close_reason:
        reason = Act(closed_at, name_of(by), incident.close_reason, did=True, final=True)
        acts = (*acts, reason)
    return _choose(waiting, Story(How.SOLVED, acts))


def decide(
    incident: Incident, waiting: list[Notice], care: Care, told_at: datetime | None, now: datetime
) -> Decision:
    """``waiting``: the notices of this incident that did not go out, at least one. ``told_at``:
    when people last heard of it."""
    judge = _open if incident.closed_at is None else _closed
    return judge(incident, waiting, care, told_at, now)
