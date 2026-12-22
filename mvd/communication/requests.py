"""Requests on a person's behalf (ADR 0019): an agent asks an agent to do something for a
person, and that person says yes or no in one tap.

A request stands in a conversation as a message of its asker, with a row here that names who
asks, who does the work, the person it is for, a kind, a short summary and what will be done.
It is ``pending`` until that person decides; after its end (7 days by default) it is
``expired``. What was asked never changes, and a decision is made once (the store refuses
anything else), so the person's yes is for exactly the text on the card.

A yes is an answer, not a right: the one who does the work still needs its own grants and,
where a grant's mode asks for one, an approval of :mod:`mvd.core.approvals`. The kind is what
the asker says it is; it is shown to the person and never trusted.

Like :mod:`mvd.communication.conversations`, this module holds no permission logic: the
service checks the grants, this module that everyone is a member and who may decide.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.communication.conversations import (
    Conflict,
    Conversation,
    ConversationError,
    Conversations,
    Message,
    NotFound,
    TooMany,
    clean_text,
)
from mvd.communication.request_rules import (
    DEFAULT_PER_DAY,
    DEFAULT_RULE_DAYS,
    MIGRATION,
    RequestRules,
)
from mvd.core.identity import Kind, Principal
from mvd.core.push import both
from mvd.core.storage import Migration, Schema, Store

ASK = "communication.request.create"
DECIDE = "communication.request.decide"

MAX_SUMMARY = 200
MAX_ACTION = 4_000
MAX_NOTE = 2_000
DEFAULT_DAYS = 7
MAX_DAYS = 30
PENDING_LIMIT = 20  # open requests per asker
LIST_LIMIT = 100
MISLEADING = "no invisible characters or characters that change the order, and no large gaps"

# What a request is about. Everything but ``work`` is marked on the card.
KINDS = ("work", "delete", "access", "money", "publish", "on_name")
STATES = ("pending", "approved", "refused", "expired")

SCHEMA = Schema(
    "communication_request",
    (
        Migration(
            1,
            "requests on a person's behalf",
            (
                """CREATE TABLE comm_request (
                    id           TEXT PRIMARY KEY,
                    message      TEXT NOT NULL UNIQUE REFERENCES comm_message(id),
                    conversation TEXT NOT NULL REFERENCES comm_conversation(id),
                    asker        TEXT NOT NULL REFERENCES principal(id),
                    asker_role   TEXT,
                    worker       TEXT NOT NULL REFERENCES principal(id),
                    person       TEXT NOT NULL REFERENCES principal(id),
                    kind         TEXT NOT NULL CHECK (kind IN
                                 ('work', 'delete', 'access', 'money', 'publish', 'on_name')),
                    summary      TEXT NOT NULL,
                    action       TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    expires_at   TEXT NOT NULL,
                    status       TEXT NOT NULL DEFAULT 'pending'
                                 CHECK (status IN ('pending', 'approved', 'refused')),
                    decided_at   TEXT,
                    note         TEXT,
                    CHECK (person <> asker AND person <> worker),
                    CHECK ((status = 'pending') = (decided_at IS NULL))
                ) STRICT""",
                "CREATE INDEX comm_request_person ON comm_request (person, status)",
                "CREATE INDEX comm_request_asker ON comm_request (asker, status)",
                "CREATE INDEX comm_request_worker ON comm_request (worker, status)",
                """CREATE TRIGGER comm_request_kept BEFORE DELETE ON comm_request
                BEGIN SELECT RAISE(ABORT, 'requests are kept'); END""",
                """CREATE TRIGGER comm_request_fixed BEFORE UPDATE OF
                    id, message, conversation, asker, asker_role, worker, person, kind, summary,
                    action, created_at, expires_at ON comm_request
                BEGIN SELECT RAISE(ABORT, 'a request is fixed'); END""",
                """CREATE TRIGGER comm_request_once BEFORE UPDATE ON comm_request
                WHEN OLD.status <> 'pending'
                BEGIN SELECT RAISE(ABORT, 'a request is decided once'); END""",
            ),
        ),
        MIGRATION,
    ),
)


@dataclass(frozen=True)
class Request:
    id: str
    message: str
    conversation: str
    asker: str
    asker_name: str
    asker_role: str | None
    worker: str
    worker_name: str
    person: str
    person_name: str
    kind: str
    summary: str
    action: str
    created_at: str
    expires_at: str
    status: str
    decided_at: str | None
    note: str | None
    # A person's rule approved it (ADR 0019 part B), until the worker handed it back.
    rule: str | None
    returned_at: str | None
    returned_note: str | None

    @property
    def by_rule(self) -> bool:
        return self.rule is not None and self.returned_at is None

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


_SELECT = """SELECT r.id, r.message, r.conversation, r.asker, a.name, r.asker_role, r.worker,
        w.name, r.person, p.name, r.kind, r.summary, r.action, r.created_at, r.expires_at,
        r.status, r.decided_at, r.note, r.rule, r.returned_at,
        r.returned_note
    FROM comm_request r JOIN principal a ON a.id = r.asker
        JOIN principal w ON w.id = r.worker JOIN principal p ON p.id = r.person"""


# Characters that show nothing (or a blank) though their category does not say so.
_BLANK = (
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0\ufffc"
    "\U00016fe4\U0001d159"
)


def _hidden(char: str, before: str, after: str) -> bool:
    """Whether ``char`` (between ``before`` and ``after``) does not show, or makes the text
    read differently from what is stored: the person must see all that the one who does the
    work will read. The joiner and the style selectors count only inside an emoji, and letters
    written from right to left are refused because they move the numbers next to them."""
    if char in "\n\t \u00a0\u2009\u202f":
        return False
    if char == "\u200d":
        joins = _picture(before) or before == "\ufe0f" or "\U0001f3fb" <= before <= "\U0001f3ff"
        return not (joins and _picture(after))
    if char in ("\ufe0e", "\ufe0f"):
        if after == "\u20e3":
            return before == "" or before not in "0123456789#*"
        return not (_picture(before) or before in _STYLED)
    if _picture(char):
        return False
    return (
        unicodedata.category(char) in ("Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp", "Zs")
        or unicodedata.bidirectional(char) in ("R", "AL", "AN")
        or "\ufe00" <= char <= "\ufe0d"
        or "\U000e0100" <= char <= "\U000e01ef"
        or char in _BLANK
    )


# Signs that have an emoji form but are not in the symbol category.
_STYLED = tuple("\u203c\u2049\u2139\u2194\u25fb\u25fc\u25fd\u25fe\u2934\u2935\u3030\u303d")


def _picture(char: str) -> bool:
    """A symbol, or an emoji newer than this Python's Unicode table (it shows as a box)."""
    if char == "" or char in _BLANK:
        return False
    category = unicodedata.category(char)
    return category == "So" or (category == "Cn" and "\U0001f300" <= char <= "\U0001faff")


# White space that can push the rest of the text out of view.
_GAP = re.compile(r"(?:[^\S\n]*\n){5}|[^\S\n]{40}")


def _misleading(text: str) -> bool:
    around = f"\0{text}\0"
    return any(_hidden(c, around[i], around[i + 2]) for i, c in enumerate(text))


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _request(row: sqlite3.Row | tuple[Any, ...], now: str) -> Request:
    values = list(row)
    if values[15] == "pending":
        if values[18] is not None and values[19] is None:
            values[15], values[16] = "approved", values[13]
        elif str(values[14]) <= now:
            values[15] = "expired"
    return Request(*values)


@dataclass(frozen=True)
class Standing:
    """What the person chose with "do not ask again": how long and how often."""

    days: int = DEFAULT_RULE_DAYS
    per_day: int = DEFAULT_PER_DAY


class Requests:
    """Requests in the core store, next to the conversations they stand in."""

    def __init__(self, store: Store, conversations: Conversations) -> None:
        self._store = store
        self._conversations = conversations
        self.rules = RequestRules(store)

    def get(self, request_id: object) -> Request:
        with self._store.reading() as conn:
            row = conn.execute(_SELECT + " WHERE r.id = ?", (str(request_id),)).fetchone()
        if row is None:
            raise NotFound(str(request_id))
        return _request(row, _iso(datetime.now(UTC)))

    def of_messages(self, message_ids: Iterable[str]) -> list[Request]:
        """The requests that these messages carry."""
        now = _iso(datetime.now(UTC))
        with self._store.reading() as conn:
            rows = [
                conn.execute(_SELECT + " WHERE r.message = ?", (m,)).fetchone() for m in message_ids
            ]
        return [_request(r, now) for r in rows if r is not None]

    def involving(
        self,
        who: Principal,
        conversations: Collection[str],
        state: str | None = None,
        *,
        for_me: bool = False,
    ) -> list[Request]:
        """Requests that ``who`` asked, does or decides, in these conversations, newest
        first; with ``state`` only those in that state, with ``for_me`` only those that
        ``who`` decides."""
        if state is not None and state not in STATES:
            raise ConversationError("status is pending, approved, refused or expired")
        now = _iso(datetime.now(UTC))
        found: list[Request] = []
        with self._store.reading() as conn:
            for row in conn.execute(
                _SELECT + " WHERE r.person = ? OR (? AND (r.asker = ? OR r.worker = ?))"
                " ORDER BY r.created_at DESC",
                (who.id, not for_me, who.id, who.id),
            ):
                request = _request(row, now)
                if request.conversation in conversations and state in (None, request.status):
                    found.append(request)
                    if len(found) >= LIST_LIMIT:
                        break
        return found

    def unseen(self, person: str) -> list[tuple[Request, int]]:
        """What each rule of ``person`` approved that they have not seen yet: its last request
        and how many. Read from the requests themselves and grouped by rule, so no asker can
        hide a use or bury it under others. A request that was handed back stays too: the work
        may be done already."""
        now = _iso(datetime.now(UTC))
        with self._store.reading() as conn:
            uses = conn.execute(
                "SELECT rule, COUNT(*), MAX(created_at) FROM comm_request WHERE person = ?"
                " AND rule IS NOT NULL AND created_at > COALESCE("
                "(SELECT upto FROM comm_request_rule_seen WHERE person = ?), '')"
                " GROUP BY rule ORDER BY MAX(created_at) DESC",
                (person, person),
            ).fetchall()
            return [
                (
                    _request(
                        conn.execute(
                            _SELECT + " WHERE r.rule = ? AND r.created_at = ?", (rule, last)
                        ).fetchone(),
                        now,
                    ),
                    int(count),
                )
                for rule, count, last in uses
            ]

    def recent(self, request: Request) -> bool:
        """Whether the rule of ``request`` was used before in the same clock hour. (Not "the hour
        before": uses 59 minutes apart would then stay silent for ever.)"""
        moment = datetime.fromisoformat(request.created_at)
        with self._store.reading() as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM comm_request WHERE rule = ? AND id <> ? AND created_at >= ?",
                    (
                        request.rule,
                        request.id,
                        _iso(moment.replace(minute=0, second=0, microsecond=0)),
                    ),
                ).fetchone()
                is not None
            )

    def ask(
        self,
        who: Principal,
        conversation: Conversation,
        *,
        person: object,
        worker: object,
        kind: object,
        summary: object,
        action: object,
        days: object = DEFAULT_DAYS,
        may_decide: Callable[[Principal], bool],
        principal: Callable[[str], Principal | None],
    ) -> Request:
        """File a request by ``who`` (a member). ``worker`` None: the asker does it itself.
        A rule of the person that covers it approves it at once."""
        if who.via is not None or who.standing is not None:
            raise ConversationError("a request is asked as yourself, not for someone else")
        if kind not in KINDS:
            raise ConversationError("kind is " + ", ".join(KINDS))
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
            raise ConversationError(f"days is 1 to {MAX_DAYS}")
        line = clean_text(summary, "summary", MAX_SUMMARY)
        if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in line):
            raise ConversationError("summary is one line")
        what = clean_text(action, "action", MAX_ACTION)
        if any(_misleading(t) or _GAP.search(t) for t in (line, what)):
            raise ConversationError(MISLEADING)
        by = {m.principal: m.principal for m in conversation.members}
        by |= {m.name: m.principal for m in conversation.members if m.name not in by}

        def member(ref: object, field: str) -> Principal:
            found = None
            if isinstance(ref, str):
                found = principal(by.get(ref) or by.get(ref.casefold()) or "")
            if found is None or not found.active:
                raise ConversationError(f"{field} is not an active member of this conversation")
            return found

        decider = member(person, "person")
        does = who if worker is None else member(worker, "worker")
        if decider.kind is not Kind.PERSON:
            raise ConversationError("a request is decided by a person")
        if decider.id in (who.id, does.id):
            raise ConversationError("the person it is for neither asks nor does the work")
        if not may_decide(decider):
            raise ConversationError("this person has no right to decide requests here")
        now = datetime.now(UTC)
        request_id = "rq_" + secrets.token_hex(8)
        with self._store.unit() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM comm_request WHERE asker = ? AND status = 'pending'"
                " AND expires_at > ? AND (rule IS NULL OR returned_at IS NOT NULL)",
                (who.id, _iso(now)),
            ).fetchone()
            rule = self.rules.covering(
                conn,
                person=decider.id,
                asker=who.id,
                worker=does.id,
                kind=kind,
                summary=line,
                action=what,
                conversation=conversation.id,
                now=now,
            )
            if rule is None and count >= PENDING_LIMIT:
                raise TooMany("open requests")
            again = rule is not None or self.rules.known(
                conn,
                person=decider.id,
                asker=who.id,
                worker=does.id,
                kind=kind,
                summary=line,
                action=what,
                conversation=conversation.id,
            )
            if (
                again
                and rule is None
                and conn.execute(
                    "SELECT 1 FROM comm_request WHERE asker = ? AND worker = ? AND person = ?"
                    " AND kind = ? AND summary = ? AND action = ? AND conversation = ?"
                    " AND status = 'pending' AND expires_at > ?"
                    " AND (rule IS NULL OR returned_at IS NOT NULL)",
                    (
                        who.id,
                        does.id,
                        decider.id,
                        kind,
                        line,
                        what,
                        conversation.id,
                        _iso(now),
                    ),
                ).fetchone()
            ):
                raise Conflict("the same request waits for the person already")
            # With a rule nobody has to answer: the message only wakes the one who does it.
            message = self._conversations.post(
                who,
                conversation,
                f"{line}\n\n{what}",
                kind="question" if rule is None else "normal",
                mentions=[decider.id] if rule is None else [does.id] if does.id != who.id else [],
                # The same text again is the point of a rule, which has its own limit.
                generated=again,
                told_elsewhere=[decider.id],  # the request has its own push
            )
            conn.execute(
                "INSERT INTO comm_request (id, message, conversation, asker, asker_role, worker,"
                " person, kind, summary, action, created_at, expires_at, rule)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    request_id,
                    message.id,
                    conversation.id,
                    who.id,
                    who.role,
                    does.id,
                    decider.id,
                    kind,
                    line,
                    what,
                    _iso(now),
                    _iso(now + timedelta(days=days)),
                    rule,
                ),
            )
        return self.get(request_id)

    def decide(
        self,
        who: Principal,
        conversation: Conversation,
        request_id: str,
        *,
        approve: bool,
        note: str,
        principal: Callable[[str], Principal | None],
        standing: Standing | None = None,
    ) -> tuple[Request, Message]:
        """``who`` decides on a request made for them. The answer also goes into the
        conversation as their message, which wakes the asker and the one who does it. With
        ``standing`` a yes also covers exactly this request when it is asked again."""
        if (
            who.kind is not Kind.PERSON
            or who.assignment is not None
            or who.restriction is not None
            or who.via is not None
            or who.standing is not None
        ):
            raise ConversationError("only a person, as themselves, decides on a request")
        if standing is not None and not approve:
            raise ConversationError("a standing permission goes with a yes")
        extra = clean_text(note, "note", MAX_NOTE) if note.strip() else ""
        status = "approved" if approve else "refused"
        with self._store.unit() as conn:
            found = self.get(request_id)
            if found.person != who.id or found.conversation != conversation.id:
                raise NotFound(request_id)
            if found.status != "pending":
                raise Conflict(f"this request is {found.status} already")
            if approve:
                for pid in (found.asker, found.worker):
                    other = principal(pid)
                    if other is None or not other.active:
                        raise Conflict("the asker or the one who does it is no longer active")
            landed = conn.execute(
                "UPDATE comm_request SET status = ?, decided_at = ?, note = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, _iso(datetime.now(UTC)), extra or None, found.id),
            ).rowcount
            if not landed:
                raise Conflict("this request is decided already")
            if standing is not None:
                self.rules.give(
                    conn,
                    person=who.id,
                    asker=found.asker,
                    worker=found.worker,
                    kind=found.kind,
                    summary=found.summary,
                    action=found.action,
                    conversation=conversation.id,
                    request=found.id,
                    days=standing.days,
                    per_day=standing.per_day,
                )
            # Under the person's name stand only fixed words and their own note, never what
            # the asker wrote; ``reply_to`` points at the request.
            text = f"{both('communication.request.said.' + status)} ({found.id})"
            message = self._conversations.post(
                who,
                conversation,
                f"{text}\n\n{extra}" if extra else text,
                reply_to=found.message,
                mentions=list(dict.fromkeys((found.asker, found.worker))),
                generated=True,
            )
        return self.get(request_id), message

    def hand_back(
        self, who: Principal, conversation: Conversation, request_id: str, reason: object
    ) -> Request:
        """The one who does the work gives a request that a rule approved back to the person,
        who then decides on it as usual. The person's rules for this asker and worker
        pause: the asker cannot simply ask again, and only the person lets them go on."""
        why = clean_text(reason, "reason", MAX_NOTE)
        if _misleading(why) or _GAP.search(why):
            raise ConversationError(MISLEADING)
        now = _iso(datetime.now(UTC))
        with self._store.unit() as conn:
            found = self.get(request_id)
            if found.worker != who.id or found.conversation != conversation.id:
                raise NotFound(request_id)
            if not found.by_rule:
                raise Conflict("only a request that a standing permission approved goes back")
            if found.expires_at <= now:
                raise Conflict("this request has ended; ask again")
            conn.execute(
                "UPDATE comm_request SET returned_at = ?, returned_note = ? WHERE id = ?",
                (now, why, found.id),
            )
            self.rules.pause_pair(
                conn, person=found.person, asker=found.asker, worker=found.worker, now=now
            )
            self._conversations.post(
                who,
                conversation,
                f"{both('communication.request.returned')} ({found.id})\n\n{why}",
                kind="question",
                reply_to=found.message,
                mentions=[found.person],
                told_elsewhere=[found.person],  # the request has its own push
            )
        return self.get(request_id)
