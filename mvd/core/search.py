"""One search over every domain that keeps texts (issue #155).

A domain offers one :class:`Source` per kind of text it keeps (conversations, wiki pages,
register entries, tasks, ...). Core only passes the question on and puts the answers side by
side: each domain searches its own data and gives back only what the caller may read, so a
hidden result is not in the list and not in a count either. A source whose read action the
caller does not hold at all is not asked and not named. The vault offers no source: it keeps
its own search on names.

A question is one or more words, all of which must occur, and optionally a person (who
wrote or last changed it, or whose task it is) and a range of days in the server's time zone.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from mvd.core import choices
from mvd.core.identity import Principal
from mvd.core.settings import TIMEZONE

if TYPE_CHECKING:
    from mvd.core.context import Core

log = logging.getLogger(__name__)

MAX_TEXT = 200
MAX_WORDS = 8
LIMIT = 20
MAX_LIMIT = 50
AROUND = 80


class SearchError(ValueError):
    """A question that cannot be searched for; ``code`` is for the interface."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Question:
    """What to look for. ``person`` is a principal id; ``since`` (inclusive) and ``until``
    (exclusive) are moments as the store writes them, ``first`` and ``last`` the same range
    as days, for texts that carry a day of their own."""

    words: tuple[str, ...]
    person: str | None = None
    since: str | None = None
    until: str | None = None
    first: str | None = None
    last: str | None = None
    limit: int = LIMIT


@dataclass(frozen=True)
class Hit:
    """One result: ``link`` opens it in MVD (``#/...``), ``ref`` names it for an agent's own
    tools (a page path, a task id), ``when`` is a moment or a day, ``who`` a name."""

    title: str
    snippet: str
    link: str
    ref: str
    when: str
    who: str = ""

    def to_json(self) -> dict[str, str]:
        return {
            "title": self.title,
            "snippet": self.snippet,
            "link": self.link,
            "ref": self.ref,
            "when": self.when,
            "who": self.who,
        }


@dataclass(frozen=True)
class Source:
    """One kind of text a domain can search. ``label`` is an i18n key. ``action`` is the read
    action that guards it. Without ``scoped`` core checks that action on everything before it
    asks; a ``scoped`` source checks it itself per object (a board, a conversation).
    ``find`` returns at most ``question.limit`` hits, best first, all readable for the caller."""

    kind: str
    label: str
    action: str
    find: Callable[[Principal, Question], Sequence[Hit]]
    scoped: bool = False


def all_words(words: Sequence[str], *columns: str) -> tuple[str, list[str]]:
    """The SQL condition that every word occurs in one of ``columns`` (fixed names, never a
    caller's text), with its parameters."""
    one = "(" + " OR ".join(f"instr(mvd_fold({c}), ?)" for c in columns) + ")"
    return " AND ".join([one] * len(words)), [w.casefold() for w in words for _ in columns]


def snippet(text: str, words: Sequence[str]) -> str:
    """The part of ``text`` around the first word it holds, on one line."""
    lower = text.lower()
    found = [i for i in (lower.find(w.lower()) for w in words) if i >= 0]
    at = min(found, default=0)
    start = max(0, at - AROUND)
    end = at + 2 * AROUND
    part = " ".join(text[start:end].split())
    return ("… " if start else "") + part + (" …" if end < len(text) else "")


def _day(value: object, what: str) -> date | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise SearchError(f"{what} is a day like 2026-12-31", "date")


def _person(core: Core, who: Principal, value: object) -> str | None:
    """The principal id of ``me``, a name or an id. An unknown name finds nothing, the same
    answer as for someone without results, so the search never tells who exists."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise SearchError("person is a name", "person")
    value = value.strip().removeprefix("@")
    if value == "me":
        return who.id
    found = core.identities.get(value) or core.identities.by_name(value.lower())
    return found.id if found else "nobody"


def ask(
    core: Core,
    who: Principal,
    text: object,
    *,
    kind: object = None,
    person: object = None,
    first: object = None,
    last: object = None,
    limit: int = LIMIT,
) -> dict[str, Any]:
    """Every source the caller may read, with its hits for this question. ``more`` says that
    a source holds more hits than ``limit``. A source that fails does not hide the others:
    ``failed`` names its kind, so nobody takes a missing answer for "nothing there"."""
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise SearchError(f"q is a text of at most {MAX_TEXT} characters", "text")
    words = tuple(dict.fromkeys(re.findall(r"\w(?:[\w\-./]*\w)?", text)))[:MAX_WORDS]
    if not words:
        raise SearchError("give one or more words", "no_words")
    start, end = _day(first, "from"), _day(last, "to")
    zone = ZoneInfo(core.settings.text(TIMEZONE))

    def moment(day: date) -> str:
        at = datetime.combine(day, time(), tzinfo=zone).astimezone(UTC)
        return at.isoformat(timespec="microseconds")

    limit = max(1, min(limit, MAX_LIMIT))
    try:
        until = moment(end + timedelta(days=1)) if end else None
        since = moment(start) if start else None
    except OverflowError:
        raise SearchError("the days are out of range", "date") from None
    question = Question(
        words=words,
        person=_person(core, who, person),
        since=since,
        until=until,
        first=start.isoformat() if start else None,
        last=end.isoformat() if end else None,
        limit=limit + 1,
    )
    available = readable(core, who)
    if kind and kind not in [s.kind for s in available]:
        # The same answer for a kind that does not exist and one the caller may not read.
        raise SearchError("no such kind to search", "kind")
    groups = []
    failed = []
    for source in available:
        if kind and source.kind != kind:
            continue
        try:
            hits = list(source.find(who, question))
        except Exception:
            log.exception("searching %s failed", source.kind)
            failed.append(source.kind)
            continue
        groups.append(
            {
                "kind": source.kind,
                "label": source.label,
                "hits": [h.to_json() for h in hits[:limit]],
                "more": len(hits) > limit,
            }
        )
    return {
        "kinds": [{"kind": s.kind, "label": s.label} for s in available],
        "results": groups,
        "failed": failed,
    }


def sources(core: Core) -> list[Source]:
    """The sources of every domain, in the order of the menu; a kind is offered once."""
    found: dict[str, Source] = {}
    for domain in core.domains:
        for source in domain.search(core) if domain.search else ():
            if source.kind in found:
                raise ValueError(f"search kind {source.kind} is offered twice")
            core.actions.get(source.action)  # an unknown action is a mistake in the domain
            found[source.kind] = source
    return list(found.values())


def readable(core: Core, who: Principal) -> list[Source]:
    """The sources the caller may read something of."""
    held = set(core.permissions.allowed_actions(who))
    return [
        s
        for s in sources(core)
        if s.action in held
        and (s.scoped or core.permissions.allowed(who, s.action))
        # One chosen tool of a part is not that part.
        and (who.chosen is None or choices.whole(who.chosen, s.action))
    ]
