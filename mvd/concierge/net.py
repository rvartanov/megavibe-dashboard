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
from zoneinfo import ZoneInfo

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
    Act,
    Care,
    End,
    agents_first,
    by_person,
    due_at,
    ended,
    since,
)
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal
from mvd.core.letter import FIX, LAST, TODO, Item, Mail, Tale, blocks, render_html, render_text
from mvd.core.push import both
from mvd.core.settings import LANGUAGE, TIMEZONE

log = logging.getLogger(__name__)

SEVERITY = 2
# A case that ended longer ago than this is no news.
NEWS = timedelta(days=2)
PAGE = "#/concierge"
SOLVED = "mail.story.solved"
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
    ended: datetime | None = None


def news_of(
    case: Case,
    care: Care,
    told: Callable[[str], bool],
    heard: bool,
    on_since: datetime,
    now: datetime,
) -> News | None:
    """``heard``: this person knows of the problem and not yet of its end; only then is the end
    news. ``on_since``: when the agents came first. People heard of an older case when it opened."""
    opened, anew = datetime.fromisoformat(case.opened_at), ""
    older = opened < on_since
    if care.again is not None:
        # Opened again after it was closed: from here it is as a new case.
        opened, anew = care.again, f":{care.again.isoformat()}"
        care = since(care, opened)
    if care.done is not None:
        done_at = care.done.at
        seen = next((s for s in care.signals if s > done_at), None)
        if seen is not None:
            # The same when it was seen again after the work was done, from the first time on.
            opened, anew = seen, f":{seen.isoformat()}"
            care = since(care, opened)
    late = f"case:{case.id}:late{anew}"
    if (done := care.work_done) is not None and not older:
        # The case can stay open for a while, until its signal clears or somebody closes it.
        ref = f"case:{case.id}:done:{done.at.isoformat()}"
        news = News(ref, "push.event.solved", "mail.head.solved", SOLVED, care.acts, done.at)
        if case.closed_at is None:
            return news if heard and now - done.at >= LAST_WORD else None
        if heard and told(ref):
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
    if older or by_person(by) or not heard:
        return None
    over = datetime.fromisoformat(case.closed_at)
    end = ended(care, over, by != ACTOR, now)
    ref = f"case:{case.id}:over{anew}"
    if end is End.SOLVED:
        return News(ref, "push.event.solved", "mail.head.solved", SOLVED, care.acts, over)
    if end is End.PASSED:
        line = "mail.story.passed"
        return News(ref, "push.event.recovered", "mail.head.one_ok", line, care.acts, over)
    return None


def _heard(core: Core, person: Principal, case: Case) -> bool:
    """Whether the last this person was told of the case was the problem, not how it ended."""
    begin = f"case:{case.id}:"
    last = core.push.last_told(person.id, begin)
    return last is not None and not last.startswith((f"{begin}done:", f"{begin}over"))


def _mail(core: Core, case: Case, title: str, news: News, now: datetime) -> tuple[str, str, str]:
    """The subject, and the mail as text and as HTML."""
    language = core.settings.text(LANGUAGE) or "nl"
    zone = core.settings.text(TIMEZONE) or "UTC"
    mark, rest = {
        "mail.story.needs_you": ("you", TODO),
        "mail.story.solved": ("ok", FIX),
        "mail.story.passed": ("ok", LAST),
    }.get(news.line, ("bad", LAST))
    head = translate(news.head, language, name=title)
    began = datetime.fromisoformat(case.opened_at)
    told = blocks(Tale(news.acts, rest, "", began, news.ended, zone), language)
    base = core.origins.consent or next(iter(core.origins.all()), "")
    mail = Mail(
        translate("mail.subject", language, head=head),
        head,
        now.astimezone(ZoneInfo(zone)).strftime("%d-%m-%Y %H:%M"),
        [Item(mark, translate(news.line, language), [], None, told)],
        f"{base}/{PAGE}?case={case.id}" if base else None,
        translate("mail.footer.agents_first", language),
        language,
        brand="mail.brand.mvd",
        button="mail.link.case",
        address="mail.text.case",
    )
    return mail.subject, render_text(mail), render_html(mail)


def _tell(core: Core, person: Principal, case: Case, about: str, news: News, now: datetime) -> None:
    language = core.settings.text(LANGUAGE) or "nl"
    # A role may be told of cases without reading them: then only what is wrong.
    name = about if core.permissions.allowed(person, CASE_READ) else ""
    push, mail = core.push.ways(person.id, "case")
    # What somebody did, or what to do, does not fit in a push: who wants any news gets that by
    # mail too.
    mail = mail or (push and news.line in (SOLVED, "mail.story.needs_you"))
    address = core.credentials.notice_address(person) if mail else None
    sender = core.credentials.sender
    if address is not None and sender is not None:
        sender(address, *_mail(core, case, case_title(case.kind, name, language), news, now))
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
                heard = _heard(core, person, case)
                news = news_of(case, care, core.push.told, heard, on_since, moment)
                if news is None or core.push.told(news.ref, person.id):
                    continue
                if not core.push.quiet_now(person.id, moment):
                    _tell(core, person, case, about(case.subject), news, moment)
            except Exception as exc:  # noqa: BLE001 (the next person still hears of it)
                log.warning("news of a case not told: %s", type(exc).__name__)
