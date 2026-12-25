"""Cases with the agents first: when people hear of a case after all, and how it ended.

A monitoring problem has its own notices, with the same rules (``mvd.monitoring.first``); unusual
reads of the vault go to their own people at once. Every other case counts as severity 2. Nothing
is kept here but who was told what (``push_told``), so a round can be done again at any time. No
AI is needed for any of it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mvd.concierge.cases import (
    ACTOR,
    CASE_READ,
    INCIDENT,
    VAULT_READS,
    Case,
    Cases,
    case_title,
)
from mvd.core.care import (
    FIRST,
    LAST_WORD,
    MOST_ACTS,
    Act,
    Care,
    End,
    agents_first,
    by_person,
    due_at,
    ended,
    said,
    since,
)
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal
from mvd.core.push import both
from mvd.core.settings import LANGUAGE

log = logging.getLogger(__name__)

SEVERITY = 2
# A case that ended longer ago than this is no news.
NEWS = timedelta(days=2)
PAGE = "#/concierge"
OWN = (INCIDENT, VAULT_READS)  # these tell their own people

# Who is on a case, with the words for who may read them.
OnIt = Callable[[Core, str, list[Principal]], Care]


@dataclass(frozen=True)
class News:
    """What people are told of a case. ``ref`` makes it once."""

    ref: str
    title: str  # of the push
    head: str  # of the mail
    line: str  # what it means, in the mail
    acts: tuple[Act, ...] = ()


def news_of(
    case: Case, care: Care, told: Callable[[str], bool], on_since: datetime, now: datetime
) -> News | None:
    """``on_since``: when the agents came first. People heard of an older case when it opened."""
    late, opened = f"case:{case.id}:late", datetime.fromisoformat(case.opened_at)
    older = opened < on_since
    if care.done and care.signal_at and care.signal_at > care.done.at:
        # Seen again after the work was done: from here it is as a new case.
        opened = care.signal_at
        care, late = since(care, opened), f"{late}:{opened.isoformat()}"
    if (done := care.work_done) is not None and not older:
        # The case can stay open for a while, until its signal clears or somebody closes it.
        ref = f"case:{case.id}:done:{done.at.isoformat()}"
        news = News(ref, "push.event.solved", "mail.head.solved", "mail.story.said", care.acts)
        if case.closed_at is None:
            return news if now - done.at >= LAST_WORD else None
        if told(ref):
            return news  # for who did not hear it yet, and no second one about the end
    if case.closed_at is None:
        if care.needs is not None:
            ref = f"case:{case.id}:person:{care.needs.at.isoformat()}"
            line = "mail.story.needs_you"
            return News(ref, "push.event.needs_you", "mail.head.needs_you", line, (care.needs,))
        if older or now < due_at(care, opened, SEVERITY):
            return None
        line = "mail.story.untaken" if care.taken_at is None else "mail.story.silent"
        return News(late, "push.event.case", "mail.head.case", line, care.acts)
    by = case.closed_by or ACTOR
    if older or by_person(by):
        return None
    end = ended(care, datetime.fromisoformat(case.closed_at), by != ACTOR, told(late), now)
    ref = f"case:{case.id}:over"
    if end is End.SOLVED:
        line = "mail.story.said" if care.acts else "mail.story.no_words"
        return News(ref, "push.event.solved", "mail.head.solved", line, care.acts)
    if end is End.PASSED:
        line = "mail.story.passed"
        return News(ref, "push.event.recovered", "mail.head.one_ok", line, care.acts)
    return None


def _mail(core: Core, title: str, news: News) -> tuple[str, str]:
    language = core.settings.text(LANGUAGE) or "nl"

    def t(key: str, **params: object) -> str:
        return translate(key, language, **params)

    lines = [title, "", t(news.line)]
    lines += [line for act in news.acts[-MOST_ACTS:] for line in said(act, language)]
    base = core.origins.consent or next(iter(core.origins.all()), "")
    lines += ["", f"{base}/{PAGE}"] if base else []
    lines += ["", t("mail.footer.agents_first")]
    return t("mail.subject", head=t(news.head, name=title)), "\n".join(lines)


def _tell(core: Core, person: Principal, case: Case, about: str, news: News, now: datetime) -> None:
    language = core.settings.text(LANGUAGE) or "nl"
    # A role may be told of cases without reading them: then only what is wrong.
    name = about if core.permissions.allowed(person, CASE_READ) else ""
    push, mail = core.push.ways(person.id, "case")
    # What somebody did, or what to do, does not fit in a push: who wants any news gets that by
    # mail too.
    mail = mail or (push and news.line in ("mail.story.said", "mail.story.needs_you"))
    address = core.credentials.notice_address(person) if mail else None
    sender = core.credentials.sender
    if address is not None and sender is not None:
        sender(address, *_mail(core, case_title(case.kind, name, language), news))
        core.push.mark_told(person.id, news.ref, now)
        push = push and news.title != "push.event.solved"  # that goes by mail alone
    if push:
        wrong = both(f"case.kind.{case.kind}")
        core.push.event(
            person, "case", news.title, PAGE, f"{wrong}: {name}" if name else wrong, mailed=True
        )
    core.push.mark_told(person.id, news.ref, now)


def tell(
    core: Core,
    on_it: OnIt,
    watchers: Callable[[], list[Principal]],
    about: Callable[[str], str],
    now: datetime | None = None,
) -> None:
    """One round over the cases. What cannot be told now is tried in the next one."""
    if not agents_first(core.settings):
        return
    moment = now or datetime.now(UTC)
    set_at = core.settings.resolved(FIRST).set_at
    on_since = datetime.fromisoformat(set_at) if set_at else datetime.min.replace(tzinfo=UTC)
    cases = Cases(core.store)
    people: list[Principal] | None = None
    for case in [*cases.all(open_only=True), *cases.closed_since(moment - NEWS)]:
        if case.kind in OWN:
            continue
        people = watchers() if people is None else people
        for person in people:
            try:
                try:
                    care = on_it(core, case.id, [person])
                except Exception as exc:  # noqa: BLE001 (the net must not depend on it)
                    log.warning("who is on a case is not known: %s", type(exc).__name__)
                    care = Care()
                care = since(care, datetime.fromisoformat(case.opened_at))
                news = news_of(case, care, core.push.told, on_since, moment)
                if news is None or core.push.told(news.ref, person.id):
                    continue
                if not core.push.quiet_now(person.id, moment):
                    _tell(core, person, case, about(case.subject), news, moment)
            except Exception as exc:  # noqa: BLE001 (the next person still hears of it)
                log.warning("news of a case not told: %s", type(exc).__name__)
