"""Agents first: which notices of a problem go out, and which wait or are not needed.

With ``monitoring.notices.first`` on ``agents`` a problem goes to the agents through its case, and
people hear one thing at the end: how it was solved, what only they can do, or that nobody is on
it (:mod:`mvd.core.care` has the times). Every notice still goes into the outbox with the
incident; here is decided what happens to it. So nothing is lost when this is turned off again.

Everything here is pure: no clock, no database.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mvd.core.care import Act, Care, due_at
from mvd.monitoring.store import RECOVERY_ACTOR, Incident, Notice

# After a recovery whoever solved it writes down what it was; the mail waits this long for that,
# and this long for a task that somebody still has to close.
LAST_WORD = timedelta(minutes=30)
OPEN_TASK = timedelta(hours=24)


_NAME = re.compile(r"(?:agent|person):(\S+)")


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


def _by_themselves(actor: str) -> bool:
    """Whether a person did it, not an agent on their behalf."""
    return actor.startswith("person:") or (" via person:" in actor and "agent:" not in actor)


def _closed(
    incident: Incident, waiting: list[Notice], care: Care, told_at: datetime | None, now: datetime
) -> Decision:
    by = incident.closed_by or RECOVERY_ACTOR
    ended = [n for n in waiting if n.kind == "recovered"]
    if _by_themselves(by) or not ended:
        return Decision(drop=waiting)  # whoever closed it knows
    closed_at = datetime.fromisoformat(incident.closed_at or incident.opened_at)
    by_hand = by != RECOVERY_ACTOR
    over = now - closed_at
    if care.helped or by_hand:
        ready = by_hand or (care.taken_at is None and any(a.final for a in care.acts))
        if not ready and over < LAST_WORD:
            return Decision()
        acts = care.acts
        if by_hand and incident.close_reason:
            found = _NAME.search(by)
            name = found[1] if found else by
            acts = (*acts, Act(closed_at, name, incident.close_reason, did=True, final=True))
        return _choose(waiting, Story(How.SOLVED, acts))
    wanted = told_at is not None or incident.severity == 1
    if care.taken_at is not None and over < (LAST_WORD if wanted else OPEN_TASK):
        return Decision()  # somebody has it: maybe they still say what they did
    if wanted:
        return _choose(waiting, Story(How.PASSED, care.acts))
    return Decision(drop=waiting)


def decide(
    incident: Incident, waiting: list[Notice], care: Care, told_at: datetime | None, now: datetime
) -> Decision:
    """``waiting``: the notices of this incident that did not go out, at least one. ``told_at``:
    when people last heard of it."""
    judge = _open if incident.closed_at is None else _closed
    return judge(incident, waiting, care, told_at, now)
