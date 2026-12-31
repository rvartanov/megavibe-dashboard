"""Questions with options (ADR 0025): what a request can carry besides a yes or a no.

The asker gives two to four options, each with what happens when the person takes it, and may
say why it asks and which option it would take. ``source`` is the address where the question was
asked as well (a chat outside MVD). With ``answer_at_source`` the person can only answer there:
the card shows the question and a link, and MVD takes no answer.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from mvd.communication.conversations import ConversationError, clean_text
from mvd.core.storage import Migration

MIN_OPTIONS, MAX_OPTIONS = 2, 4
MAX_LABEL = 80
MAX_EFFECT = 300
MAX_REASON = 500
MAX_SOURCE = 500
# How the asker takes a request off the list.
CLOSED = ("elsewhere", "withdrawn")
HANDLED_HOURS = 24
# A name that every browser reads as one too.
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?", re.ASCII)
FIELDS = ("reason", "options", "recommended", "source", "answer_at_source")

QUESTION_MIGRATION = Migration(
    3,
    "questions with options",
    (
        "ALTER TABLE comm_request ADD COLUMN reason TEXT",
        "ALTER TABLE comm_request ADD COLUMN options TEXT",
        "ALTER TABLE comm_request ADD COLUMN recommended INTEGER",
        "ALTER TABLE comm_request ADD COLUMN source TEXT",
        "ALTER TABLE comm_request ADD COLUMN answer_at_source INTEGER NOT NULL DEFAULT 0"
        " CHECK (answer_at_source IN (0, 1))",
        "ALTER TABLE comm_request ADD COLUMN choice INTEGER",
        "ALTER TABLE comm_request ADD COLUMN closed_at TEXT",
        "ALTER TABLE comm_request ADD COLUMN closed_how TEXT"
        " CHECK (closed_how IN ('elsewhere', 'withdrawn'))",
        "ALTER TABLE comm_request ADD COLUMN closed_note TEXT",
        """CREATE TABLE comm_request_fetched (
            request   TEXT NOT NULL REFERENCES comm_request(id),
            principal TEXT NOT NULL REFERENCES principal(id),
            at        TEXT NOT NULL,
            PRIMARY KEY (request, principal)
        ) STRICT""",
        # What was decided before counts as read: nobody has to fetch old answers.
        "INSERT INTO comm_request_fetched (request, principal, at)"
        " SELECT id, asker, decided_at FROM comm_request WHERE decided_at IS NOT NULL"
        " UNION SELECT id, worker, decided_at FROM comm_request WHERE decided_at IS NOT NULL",
        """CREATE TRIGGER comm_request_question_fixed BEFORE UPDATE OF
            reason, options, recommended, source, answer_at_source ON comm_request
        BEGIN SELECT RAISE(ABORT, 'a request is fixed'); END""",
        """CREATE TRIGGER comm_request_choice BEFORE UPDATE OF choice ON comm_request
        WHEN NEW.choice IS NOT NULL AND (OLD.options IS NULL OR NEW.status <> 'approved')
        BEGIN SELECT RAISE(ABORT, 'an option is chosen with the answer'); END""",
        # Taken back is not answered: one or the other.
        """CREATE TRIGGER comm_request_closed BEFORE UPDATE ON comm_request
        WHEN (NEW.closed_at IS NULL) <> (NEW.closed_how IS NULL)
            OR (NEW.closed_at IS NOT NULL AND NEW.status <> 'pending')
        BEGIN SELECT RAISE(ABORT, 'a request is taken back or decided'); END""",
        """CREATE TRIGGER comm_request_at_source BEFORE UPDATE OF status ON comm_request
        WHEN NEW.status <> 'pending' AND OLD.answer_at_source = 1
        BEGIN SELECT RAISE(ABORT, 'answered where it was asked'); END""",
    ),
)


@dataclass(frozen=True)
class Question:
    reason: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    recommended: int | None = None
    source: str | None = None
    at_source: bool = False

    @property
    def plain(self) -> bool:
        """A yes or a no, to be answered in MVD, about nothing but the summary and the action:
        only that can have a standing permission. A reason or a source would be words that the
        person never read when they gave it (ADR 0019 decision 13)."""
        return not (self.options or self.at_source or self.reason or self.source)

    @property
    def stored(self) -> str | None:
        if not self.options:
            return None
        return json.dumps(
            [{"label": label, "effect": effect} for label, effect in self.options],
            ensure_ascii=False,
        )

    @property
    def lines(self) -> list[str]:
        """The question as text, for who reads the message and not the card."""
        found = [self.reason] if self.reason else []
        if self.options:
            found.append(
                "\n".join(
                    f"{number}. {label}" + (f": {effect}" if effect else "")
                    for number, (label, effect) in enumerate(self.options, 1)
                )
            )
        if self.source:
            found.append(self.source)
        return found

    @property
    def texts(self) -> list[str]:
        """Everything the asker wrote, to be checked for what a person would not see."""
        return [t for t in (self.reason, *(x for o in self.options for x in o)) if t]


def _line(value: object, name: str, most: int) -> str:
    text = clean_text(value, name, most)
    if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in text):
        raise ConversationError(f"{name} is one line")
    return text


def _options(value: object) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if (
        not isinstance(value, Sequence)
        or isinstance(value, str)
        or not MIN_OPTIONS <= len(value) <= MAX_OPTIONS
    ):
        raise ConversationError(f"options is a list of {MIN_OPTIONS} to {MAX_OPTIONS}")
    found = []
    for option in value:
        if not isinstance(option, Mapping) or not set(option) <= {"label", "effect"}:
            raise ConversationError("an option has a label and an effect")
        effect = option.get("effect")
        found.append(
            (
                _line(option.get("label"), "label", MAX_LABEL),
                _line(effect, "effect", MAX_EFFECT) if effect else "",
            )
        )
    if len({label.casefold() for label, _ in found}) != len(found):
        raise ConversationError("every option has its own label")
    return tuple(found)


def _source(value: object) -> str | None:
    if value is None:
        return None
    problem = ConversationError("source is an https address, without a name or password in it")
    if not isinstance(value, str) or len(value) > MAX_SOURCE:
        raise problem
    if not value.isascii() or not value.isprintable() or " " in value or "\\" in value:
        raise problem
    try:
        parts = urlsplit(value)
    except ValueError:
        raise problem from None
    if parts.scheme != "https" or not _HOST.fullmatch(parts.netloc.lower()):
        raise problem
    return value


def question_of(fields: Mapping[str, object]) -> Question:
    """The checked question fields of a request; none of them is needed."""
    reason = fields.get("reason")
    options = _options(fields.get("options"))
    recommended = fields.get("recommended")
    if recommended is not None and (
        not isinstance(recommended, int)
        or isinstance(recommended, bool)
        or not 0 <= recommended < len(options)
    ):
        raise ConversationError("recommended is the number of an option, from 0")
    source = _source(fields.get("source"))
    at_source = fields.get("answer_at_source") or False
    if not isinstance(at_source, bool):
        raise ConversationError("answer_at_source is true or false")
    if at_source and source is None:
        raise ConversationError("answer_at_source needs the source")
    return Question(
        clean_text(reason, "reason", MAX_REASON) if reason else None,
        options,
        recommended,
        source,
        at_source,
    )
