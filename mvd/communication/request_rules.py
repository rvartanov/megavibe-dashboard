"""Standing permission for requests (ADR 0019 part B): a person's rule that exactly the request
they approved is approved at once when it is asked again.

The asker writes the text and names the kind, and MVD can check neither. So a rule never covers
"requests of this kind": it covers one text, letter for letter, with the kind, the asker and the
one who does the work of the request the person had in front of them. Anything else asks.

A person makes a rule only while approving that request, in the same strong browser session. It
holds in the conversation of that request, until an end, with a limit per 24 hours. Deleting,
access and money are never covered: the store refuses them too. A rule never changes; it can be
paused and ended. As for any request, a yes by a rule gives no rights, and every use
stays in view on the Reception until the person has seen it.
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from mvd.communication.conversations import Conflict, ConversationError, NotFound
from mvd.core.storage import Migration, Store

# What a rule may cover; the maintainer decided the others always ask (22-12-2026).
COVERED = ("work", "publish", "on_name")
DEFAULT_RULE_DAYS = 90
MAX_RULE_DAYS = 365
DEFAULT_PER_DAY = 10
MAX_PER_DAY = 100

MIGRATION = Migration(
    2,
    "standing permission for requests",
    (
        """CREATE TABLE comm_request_rule (
            id           TEXT PRIMARY KEY,
            person       TEXT NOT NULL REFERENCES principal(id),
            asker        TEXT NOT NULL REFERENCES principal(id),
            worker       TEXT NOT NULL REFERENCES principal(id),
            kind         TEXT NOT NULL CHECK (kind IN ('work', 'publish', 'on_name')),
            summary      TEXT NOT NULL,
            action       TEXT NOT NULL,
            conversation TEXT NOT NULL REFERENCES comm_conversation(id),
            per_day      INTEGER NOT NULL CHECK (per_day BETWEEN 1 AND 100),
            request      TEXT NOT NULL REFERENCES comm_request(id),
            created_at   TEXT NOT NULL,
            ends_at      TEXT NOT NULL,
            paused_at    TEXT,
            ended_at     TEXT,
            CHECK (person <> asker AND person <> worker)
        ) STRICT""",
        "CREATE INDEX comm_request_rule_person ON comm_request_rule (person, asker, worker, kind)",
        """CREATE TRIGGER comm_request_rule_kept BEFORE DELETE ON comm_request_rule
        BEGIN SELECT RAISE(ABORT, 'rules are kept'); END""",
        """CREATE TRIGGER comm_request_rule_fixed BEFORE UPDATE OF
            id, person, asker, worker, kind, summary, action, conversation, per_day, request,
            created_at, ends_at
            ON comm_request_rule
        BEGIN SELECT RAISE(ABORT, 'a rule is fixed'); END""",
        # One rule at most covers a request, or their limits would add up.
        """CREATE TRIGGER comm_request_rule_one BEFORE INSERT ON comm_request_rule
        WHEN EXISTS (
            SELECT 1 FROM comm_request_rule u WHERE u.person = NEW.person AND u.asker = NEW.asker
                AND u.worker = NEW.worker AND u.kind = NEW.kind AND u.summary = NEW.summary
                AND u.action = NEW.action AND u.conversation = NEW.conversation
                AND u.ended_at IS NULL)
        BEGIN SELECT RAISE(ABORT, 'one rule covers a request'); END""",
        """CREATE TRIGGER comm_request_rule_ended BEFORE UPDATE ON comm_request_rule
        WHEN OLD.ended_at IS NOT NULL
        BEGIN SELECT RAISE(ABORT, 'a rule ends once'); END""",
        # Up to where a person has seen what their rules approved.
        """CREATE TABLE comm_request_rule_seen (
            person TEXT PRIMARY KEY REFERENCES principal(id),
            upto   TEXT NOT NULL
        ) STRICT""",
        "ALTER TABLE comm_request ADD COLUMN rule TEXT REFERENCES comm_request_rule(id)",
        "ALTER TABLE comm_request ADD COLUMN returned_at TEXT",
        "ALTER TABLE comm_request ADD COLUMN returned_note TEXT",
        "CREATE INDEX comm_request_by_rule ON comm_request (rule, created_at)",
        # The store itself refuses a yes by a rule that does not fit the request.
        """CREATE TRIGGER comm_request_rule_fits BEFORE INSERT ON comm_request
        WHEN NEW.rule IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM comm_request_rule u WHERE u.id = NEW.rule AND u.person = NEW.person
                AND u.asker = NEW.asker AND u.worker = NEW.worker AND u.kind = NEW.kind
                AND u.summary = NEW.summary AND u.action = NEW.action
                AND u.conversation = NEW.conversation
                AND u.ended_at IS NULL AND u.paused_at IS NULL AND u.ends_at > NEW.created_at)
        BEGIN SELECT RAISE(ABORT, 'the rule does not cover this request'); END""",
        """CREATE TRIGGER comm_request_rule_once BEFORE UPDATE OF rule ON comm_request
        BEGIN SELECT RAISE(ABORT, 'a request is fixed'); END""",
        """CREATE TRIGGER comm_request_returned BEFORE UPDATE OF returned_at, returned_note
            ON comm_request
        WHEN OLD.rule IS NULL OR OLD.returned_at IS NOT NULL OR NEW.returned_at IS NULL
        BEGIN SELECT RAISE(ABORT, 'a request is handed back once'); END""",
        """CREATE TRIGGER comm_request_by_rule_decided BEFORE UPDATE OF status, decided_at, note
            ON comm_request
        WHEN OLD.rule IS NOT NULL AND OLD.returned_at IS NULL
        BEGIN SELECT RAISE(ABORT, 'a rule approved this request'); END""",
    ),
)


Change = Literal["pause", "resume", "end"]


@dataclass(frozen=True)
class Rule:
    id: str
    person: str
    asker: str
    asker_name: str
    worker: str
    worker_name: str
    kind: str
    summary: str
    action: str
    conversation: str
    title: str
    per_day: int
    created_at: str
    ends_at: str
    paused_at: str | None
    ended_at: str | None
    used: int
    last_used_at: str | None

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


_SELECT = """SELECT u.id, u.person, u.asker, a.name, u.worker, w.name, u.kind, u.summary, u.action,
        u.conversation,
        c.title, u.per_day, u.created_at, u.ends_at, u.paused_at, u.ended_at,
        (SELECT COUNT(*) FROM comm_request r WHERE r.rule = u.id),
        (SELECT MAX(r.created_at) FROM comm_request r WHERE r.rule = u.id)
    FROM comm_request_rule u JOIN principal a ON a.id = u.asker
        JOIN principal w ON w.id = u.worker
        JOIN comm_conversation c ON c.id = u.conversation"""


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _whole(value: object, name: str, most: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= most:
        raise ConversationError(f"{name} is 1 to {most}")
    return value


class RequestRules:
    """The rules in the core store. Who may make one is checked by the caller."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def give(
        self,
        conn: sqlite3.Connection,
        *,
        person: str,
        asker: str,
        worker: str,
        kind: str,
        summary: str,
        action: str,
        conversation: str,
        request: str,
        days: object = DEFAULT_RULE_DAYS,
        per_day: object = DEFAULT_PER_DAY,
    ) -> str:
        """Make a rule from the request that ``person`` approves in this transaction."""
        if kind not in COVERED:
            raise ConversationError("deleting, access and money always ask the person")
        length = _whole(days, "days", MAX_RULE_DAYS)
        most = _whole(per_day, "per_day", MAX_PER_DAY)
        now = datetime.now(UTC)
        rule_id = "rr_" + secrets.token_hex(8)
        # One rule at most covers a request, or their limits would add up.
        conn.execute(
            "UPDATE comm_request_rule SET ended_at = ? WHERE person = ? AND asker = ?"
            " AND worker = ? AND kind = ? AND summary = ? AND action = ? AND ended_at IS NULL"
            " AND conversation = ?",
            (
                _iso(now),
                person,
                asker,
                worker,
                kind,
                summary,
                action,
                conversation,
            ),
        )
        conn.execute(
            "INSERT INTO comm_request_rule (id, person, asker, worker, kind, summary, action,"
            " conversation, per_day, request, created_at, ends_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rule_id,
                person,
                asker,
                worker,
                kind,
                summary,
                action,
                conversation,
                most,
                request,
                _iso(now),
                _iso(now + timedelta(days=length)),
            ),
        )
        return rule_id

    def covering(
        self,
        conn: sqlite3.Connection,
        *,
        person: str,
        asker: str,
        worker: str,
        kind: str,
        summary: str,
        action: str,
        conversation: str,
        now: datetime,
    ) -> str | None:
        """The rule that approves this request, if there is one with room left today."""
        if kind not in COVERED:
            return None
        row = conn.execute(
            "SELECT u.id FROM comm_request_rule u WHERE u.person = ? AND u.asker = ?"
            " AND u.worker = ? AND u.kind = ? AND u.summary = ? AND u.action = ?"
            " AND u.conversation = ?"
            " AND u.ended_at IS NULL AND u.paused_at IS NULL AND u.ends_at > ?"
            " AND (SELECT COUNT(*) FROM comm_request r WHERE r.rule = u.id AND r.created_at > ?)"
            " < u.per_day",
            (
                person,
                asker,
                worker,
                kind,
                summary,
                action,
                conversation,
                _iso(now),
                _iso(now - timedelta(days=1)),
            ),
        ).fetchone()
        return None if row is None else str(row[0])

    def known(
        self,
        conn: sqlite3.Connection,
        *,
        person: str,
        asker: str,
        worker: str,
        kind: str,
        summary: str,
        action: str,
        conversation: str,
    ) -> bool:
        """Whether the person has a rule for this request, also one that is paused or used up:
        then asking it again is no loop, and the person is asked as usual."""
        return (
            conn.execute(
                "SELECT 1 FROM comm_request_rule WHERE person = ? AND asker = ? AND worker = ?"
                " AND kind = ? AND summary = ? AND action = ? AND conversation = ?"
                " AND ended_at IS NULL AND ends_at > ?",
                (
                    person,
                    asker,
                    worker,
                    kind,
                    summary,
                    action,
                    conversation,
                    _iso(datetime.now(UTC)),
                ),
            ).fetchone()
            is not None
        )

    def pause_pair(
        self, conn: sqlite3.Connection, *, person: str, asker: str, worker: str, now: str
    ) -> None:
        """A request of this asker was handed back: every rule for it and this worker waits
        until the person lets it go on, also one of another kind or one given since."""
        conn.execute(
            "UPDATE comm_request_rule SET paused_at = ? WHERE person = ? AND asker = ?"
            " AND worker = ? AND paused_at IS NULL AND ended_at IS NULL",
            (now, person, asker, worker),
        )

    def seen(self, person: str, upto: object) -> None:
        """The person has seen what their rules approved up to this moment (never later than
        now, and never back)."""
        try:
            moment = datetime.fromisoformat(str(upto))
        except ValueError:
            raise ConversationError("upto is a moment") from None
        if moment.tzinfo is None:
            raise ConversationError("upto is a moment with a time zone")
        try:
            until = _iso(min(moment, datetime.now(UTC)))
        except OverflowError:  # in UTC it lies before the first year
            raise ConversationError("upto is a moment") from None
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO comm_request_rule_seen (person, upto) VALUES (?, ?)"
                " ON CONFLICT (person) DO UPDATE SET upto = MAX(upto, excluded.upto)",
                (person, until),
            )

    def of(self, person: str) -> list[Rule]:
        """The rules of ``person`` that have not ended, newest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                _SELECT + " WHERE u.person = ? AND u.ended_at IS NULL AND u.ends_at > ?"
                " ORDER BY u.created_at DESC, u.id",
                (person, _iso(datetime.now(UTC))),
            ).fetchall()
        return [Rule(*row) for row in rows]

    def change(self, person: str, rule_id: str, change: Change) -> Rule:
        """``pause``, ``resume`` or ``end`` a live rule of ``person``."""
        now = _iso(datetime.now(UTC))
        with self._store.unit() as conn:
            row = conn.execute(
                _SELECT + " WHERE u.id = ? AND u.person = ?", (rule_id, person)
            ).fetchone()
            if row is None:
                raise NotFound(rule_id)
            found = Rule(*row)
            if found.ended_at is not None or found.ends_at <= now:
                raise Conflict("this permission has ended already")
            paused, ended = found.paused_at, found.ended_at
            if change == "pause":
                paused = paused or now
            elif change == "resume":
                paused = None
            else:
                ended = now
            conn.execute(
                "UPDATE comm_request_rule SET paused_at = ?, ended_at = ? WHERE id = ?",
                (paused, ended, rule_id),
            )
            row = conn.execute(_SELECT + " WHERE u.id = ?", (rule_id,)).fetchone()
        return Rule(*row)
