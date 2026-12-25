"""Who is on a problem, and when a person has to hear about it all the same.

With "agents first" a problem goes to the agents, and people hear how it ended. That is only
safe with a fixed net under it: when nobody takes the problem up in time, or whoever did falls
silent, the people are told. The rules here are plain times, without AI: an agent that does not
run leaves no trace, and no trace means that the net goes off.

Everything here is pure: what is known about a problem in, a decision out. The domains that know
(cases, tasks) are brought together in ``mvd.app``.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mvd.core.i18n import translate
from mvd.core.settings import Settings, UnknownSetting

# Who hears of a problem first: the people, or the agents with the people as their net.
FIRST = "monitoring.notices.first"
PEOPLE, AGENTS = "people", "agents"

# Per severity (1 is the most urgent): how long a problem may wait for someone to take it up, and
# how long whoever did may stay silent.
UNTAKEN = {1: timedelta(minutes=15), 2: timedelta(hours=1), 3: timedelta(hours=24)}
SILENT = {1: timedelta(hours=1), 2: timedelta(hours=4), 3: timedelta(hours=48)}
# Work that waits until a date is quiet until then, but never longer than this after the last word.
MOST_QUIET = timedelta(days=14)

# After the end whoever solved it writes down what it was; the mail waits this long for that,
# and this long for a task that somebody still has to close.
LAST_WORD = timedelta(minutes=30)
OPEN_TASK = timedelta(hours=24)

# Of what was written about a problem: the newest, each cut to this many characters.
MOST_ACTS, MOST_WORDS = 5, 1500

_NAMES = (re.compile(r" via (?:person|agent):(\S+)"), re.compile(r"(?:role|person|agent):(\S+)"))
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
    # The newest task about it that was closed as done with a word on what was done, and whether
    # another one is still open.
    done: Act | None = None
    open_task: bool = False
    # The newest signal of the problem itself.
    signal_at: datetime | None = None

    @property
    def helped(self) -> bool:
        return any(a.did for a in self.acts)

    @property
    def work_done(self) -> Act | None:
        """The word that ended the work, when all of it is done and nothing was said or seen
        since: whoever did it is ready, also when the problem is not closed yet."""
        if self.done is None or self.open_task:
            return None
        needs = self.needs.at if self.needs else None
        later = _latest(needs, self.taken_at, self.signal_at)
        return self.done if later is None or later <= self.done.at else None


class End(enum.Enum):
    WAIT = 0  # somebody may still say what they did
    SOLVED = 1
    PASSED = 2  # over by itself
    NOTHING = 3  # nobody has to hear of it


def agents_first(settings: Settings) -> bool:
    try:
        return bool(settings.value(FIRST) == AGENTS)
    except UnknownSetting:  # an app without monitoring
        return False


def name_of(actor: str) -> str:
    """Whoever the audit calls this, as people know them: the name of the person or agent."""
    found = next((m for p in _NAMES if (m := p.search(actor))), None)
    return found[1] if found else actor


def by_person(actor: str) -> bool:
    """Whether a person did it, not an agent on their behalf."""
    return actor.startswith("person:") or (" via person:" in actor and "agent:" not in actor)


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
        done=max((c.done for c in all_of if c.done), key=lambda a: a.at, default=None),
        open_task=any(c.open_task for c in all_of),
        signal_at=_latest(*(c.signal_at for c in all_of)),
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
        done=care.done if care.done and care.done.at >= moment else None,
        open_task=care.open_task,
        signal_at=fresh(care.signal_at),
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


def ended(care: Care, closed_at: datetime, by_hand: bool, wanted: bool, now: datetime) -> End:
    """What people hear of a problem that is over. ``wanted``: also when it passed by itself."""
    over = now - closed_at
    if care.helped or by_hand:
        ready = by_hand or (care.taken_at is None and any(a.final for a in care.acts))
        return End.SOLVED if ready or over >= LAST_WORD else End.WAIT
    if care.taken_at is not None and over < (LAST_WORD if wanted else OPEN_TASK):
        return End.WAIT
    return End.PASSED if wanted else End.NOTHING


def without_addresses(text: str, instead: str) -> str:
    """The text without web addresses: words an agent wrote go to a person in a mail from MVD, and
    what it read may have steered it."""
    return _ADDRESS.sub(instead, text)


def shortened(act: Act, most: int) -> Act:
    text = act.text.strip()
    return replace(act, text=text if len(text) <= most else f"{text[: most - 1].rstrip()}…")


def said(act: Act, language: str) -> list[str]:
    """What someone wrote in lines, with who it was: their words, never as if MVD says it."""
    link = translate("mail.story.link", language)
    text = without_addresses(shortened(act, MOST_WORDS).text, link)
    if not text:
        return [translate("mail.story.elsewhere", language, who=act.by)]
    head, *rest = [line.strip() for line in text.splitlines() if line.strip()]
    return [f"{act.by}: {head}", *rest]
