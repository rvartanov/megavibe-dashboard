"""Conversations with the Concierge (ADR 0004 decisions 2, 3, 9 and 10).

A thread belongs to one principal (a person, or an entity; when the entity acts as a role the
role is recorded on each message). The principal writes in its own threads; the ``concierge``
role reads every thread and replies in it, never as someone else. Messages are kept in order
and never deleted; their text never goes into the audit log, only ids and lengths. When nobody
fills the role, a message simply waits, marked as not yet read by the Concierge.

This module holds no permission logic of its own: the routes and tools call
:meth:`Core.perform` with the actions below, and only check in addition that the caller is the
thread's own principal or acts as the ``concierge`` role.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from mvd.concierge.ai_schema import MIGRATIONS as AI_MIGRATIONS
from mvd.concierge.cases import MIGRATION as CASES_MIGRATION
from mvd.core.audit import AuditChain
from mvd.core.i18n import LANGUAGES
from mvd.core.identity import Principal
from mvd.core.proposals import CONCIERGE, is_concierge
from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.core.wake import Wakes

ASK = "concierge.chat.ask"
THREAD_READ = "concierge.thread.read"
THREAD_REPLY = "concierge.thread.reply"

MAX_TEXT = 16_000
MAX_OPEN_THREADS = 20
MESSAGES_PER_HOUR = 60

SCHEMA = Schema(
    "concierge",
    (
        Migration(
            1,
            "threads and messages with the Concierge",
            (
                """CREATE TABLE concierge_thread (
                    id         TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    closed_at  TEXT,
                    -- the newest message the Concierge has read (0: none yet)
                    read_upto  INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                "CREATE INDEX concierge_thread_by_principal ON concierge_thread (principal)",
                """CREATE TABLE concierge_message (
                    thread     TEXT NOT NULL REFERENCES concierge_thread(id),
                    seq        INTEGER NOT NULL,
                    author     TEXT NOT NULL REFERENCES principal(id),
                    role       TEXT,
                    concierge  INTEGER NOT NULL CHECK (concierge IN (0, 1)),
                    created_at TEXT NOT NULL,
                    body       TEXT NOT NULL,
                    PRIMARY KEY (thread, seq)
                ) STRICT""",
                "CREATE INDEX concierge_message_by_author"
                " ON concierge_message (author, created_at)",
            ),
        ),
        CASES_MIGRATION,
        Migration(
            3,
            "a person's own instruction to the Concierge",
            (
                # Set by MVD only, when a person wrote the message in a passkey session in
                # their own thread (ADR 0004 decision 6); nobody can set or change it later.
                "ALTER TABLE concierge_message ADD COLUMN instruction INTEGER NOT NULL"
                " DEFAULT 0 CHECK (instruction IN (0, 1))",
            ),
        ),
        Migration(
            4,
            "how far a thread's own principal has read it",
            (
                "ALTER TABLE concierge_thread ADD COLUMN seen_upto INTEGER NOT NULL DEFAULT 0",
                # What was there before counts as read: no flood of old answers.
                "UPDATE concierge_thread SET seen_upto = (SELECT COALESCE(MAX(m.seq), 0)"
                " FROM concierge_message m WHERE m.thread = concierge_thread.id)",
            ),
        ),
        *AI_MIGRATIONS,
    ),
)

# How long a person's instruction may be carried out: while it is their newest message in an
# open thread, and at most this long (as long as an approval it may need stays open).
INSTRUCTION_LIFETIME = timedelta(hours=24)
INSTRUCTION_REF = re.compile(r"concierge:(th_[0-9a-f]{16})#([1-9][0-9]{0,8})")


class ThreadError(ValueError):
    """A request about a thread that cannot be done as asked."""


class ThreadNotFound(LookupError):
    """No such thread, or not one the caller may see (the same answer for both)."""


class TooMany(Exception):
    """Over the limit of open threads or messages an hour."""


@dataclass(frozen=True)
class Message:
    seq: int
    author: str
    role: str | None
    concierge: bool
    created_at: str
    body: str
    # The person's own instruction (ADR 0004 decision 6); see ``Threads.instruction``.
    instruction: bool = False
    # Written by the person in their own browser session, also one that is only remembered on
    # the device: enough to look something up for them (ADR 0023), not to act for them.
    own: bool = False
    # Of an answer by the AI in MVD: the provider and model that gave it, and when a fallback
    # did, who could not and why (ADR 0029).
    made_by: str = ""
    moved: str = ""

    def ref(self, thread_id: str) -> str:
        return f"concierge:{thread_id}#{self.seq}"

    def to_json(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "author": self.author,
            "role": self.role,
            "from_concierge": self.concierge,
            "created_at": self.created_at,
            "text": self.body,
            "instruction": self.instruction,
            "made_by": self.made_by,
            "moved": self.moved,
        }


@dataclass(frozen=True)
class Thread:
    id: str
    principal: str
    principal_name: str
    created_at: str
    updated_at: str
    closed_at: str | None
    messages: int
    unread: int  # messages not yet read by the Concierge
    answers: int = 0  # answers of the Concierge its principal has not read yet

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "principal": self.principal,
            "principal_name": self.principal_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "closed": self.closed_at is not None,
            "messages": self.messages,
            "unread_by_concierge": self.unread,
            "unread_answers": self.answers,
        }


def check_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        raise ThreadError(f"a message is 1 to {MAX_TEXT} characters")
    return value


_THREAD_SELECT = """SELECT t.id, t.principal, p.name, t.created_at, t.updated_at, t.closed_at,
        (SELECT COUNT(*) FROM concierge_message m WHERE m.thread = t.id),
        (SELECT COUNT(*) FROM concierge_message m
            WHERE m.thread = t.id AND m.seq > t.read_upto AND m.concierge = 0),
        (SELECT COUNT(*) FROM concierge_message m
            WHERE m.thread = t.id AND m.seq > t.seen_upto AND m.concierge = 1)
    FROM concierge_thread t JOIN principal p ON p.id = t.principal"""


def _thread(row: sqlite3.Row | tuple[object, ...]) -> Thread:
    return Thread(
        id=str(row[0]),
        principal=str(row[1]),
        principal_name=str(row[2]),
        created_at=str(row[3]),
        updated_at=str(row[4]),
        closed_at=None if row[5] is None else str(row[5]),
        messages=int(str(row[6])),
        unread=int(str(row[7])),
        answers=int(str(row[8])),
    )


class Threads:
    """Threads and messages in the core store."""

    def __init__(self, store: Store, audit: AuditChain, wakes: Wakes | None = None) -> None:
        self._store = store
        self._audit = audit
        # A message to the Concierge wakes whoever fills the role; a reply wakes the
        # thread's principal when it is an agent with a webhook (ADR 0009 decision 5).
        self._wakes = wakes

    # -- reading ----------------------------------------------------------

    def mine(self, who: Principal) -> list[Thread]:
        with self._store.reading() as conn:
            rows = conn.execute(
                _THREAD_SELECT + " WHERE t.principal = ? ORDER BY t.updated_at DESC, t.id",
                (who.id,),
            ).fetchall()
        return [_thread(r) for r in rows]

    def queue(self, *, unread_only: bool = False, limit: int = 50) -> list[Thread]:
        """Every open thread for the Concierge, unread ones first, then the newest."""
        with self._store.reading() as conn:
            rows = conn.execute(
                _THREAD_SELECT  # noqa: S608 (fixed text, no user input)
                + " WHERE t.closed_at IS NULL"
                " ORDER BY (SELECT COUNT(*) FROM concierge_message m WHERE m.thread = t.id"
                " AND m.seq > t.read_upto AND m.concierge = 0) > 0 DESC, t.updated_at DESC, t.id"
            ).fetchall()
        found = [_thread(r) for r in rows]
        if unread_only:
            found = [t for t in found if t.unread]
        return found[:limit]

    def get(self, thread_id: str) -> Thread:
        with self._store.reading() as conn:
            row = conn.execute(_THREAD_SELECT + " WHERE t.id = ?", (thread_id,)).fetchone()
        if row is None:
            raise ThreadNotFound(thread_id)
        return _thread(row)

    def messages(self, thread_id: str, *, after: int = 0) -> list[Message]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT seq, author, role, concierge, created_at, body, instruction, own,"
                " made_by, moved"
                " FROM concierge_message WHERE thread = ? AND seq > ? ORDER BY seq",
                (thread_id, after),
            ).fetchall()
        return [
            Message(
                int(r[0]),
                str(r[1]),
                None if r[2] is None else str(r[2]),
                bool(r[3]),
                str(r[4]),
                str(r[5]),
                bool(r[6]),
                bool(r[7]),
                str(r[8]),
                str(r[9]),
            )
            for r in rows
        ]

    def unanswered(self, since: str) -> list[tuple[str, Message]]:
        """``(thread, message)`` for every open thread of a person whose newest message is their
        own and from after ``since``; the one that waits longest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT m.thread, m.seq, m.author, m.role, m.created_at, m.body, m.instruction,"
                " m.own FROM concierge_message m JOIN concierge_thread t ON t.id = m.thread"
                " JOIN principal p ON p.id = t.principal"
                " WHERE t.closed_at IS NULL AND p.kind = 'person' AND p.active = 1"
                " AND m.concierge = 0 AND m.author = t.principal AND m.created_at > ?"
                " AND m.seq = (SELECT MAX(n.seq) FROM concierge_message n WHERE n.thread = t.id)"
                " ORDER BY m.created_at, m.thread",
                (since,),
            ).fetchall()
        return [
            (
                str(r[0]),
                Message(
                    int(r[1]),
                    str(r[2]),
                    None if r[3] is None else str(r[3]),
                    False,
                    str(r[4]),
                    str(r[5]),
                    bool(r[6]),
                    bool(r[7]),
                ),
            )
            for r in rows
        ]

    def visible_to(self, who: Principal, thread_id: str) -> Thread:
        """The thread when ``who`` is its principal or the Concierge; otherwise not found."""
        thread = self.get(thread_id)
        if thread.principal != who.id and not is_concierge(who):
            raise ThreadNotFound(thread_id)
        return thread

    # -- writing ----------------------------------------------------------

    def _rate(self, conn: sqlite3.Connection, who: Principal) -> None:
        since = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
        count = conn.execute(
            "SELECT COUNT(*) FROM concierge_message WHERE author = ? AND created_at > ?",
            (who.id, since),
        ).fetchone()[0]
        if count >= MESSAGES_PER_HOUR:
            raise TooMany("messages")

    def _append(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        who: Principal,
        text: str,
        concierge: bool,
        instruction: bool = False,
        own: bool = False,
        made_by: str = "",
        moved: str = "",
    ) -> Message:
        now = utc_now()
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM concierge_message WHERE thread = ?",
            (thread_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO concierge_message (thread, seq, author, role, concierge, created_at,"
            " body, instruction, own, made_by, moved) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                thread_id,
                seq,
                who.id,
                who.role,
                int(concierge),
                now,
                text,
                int(instruction),
                int(own or instruction),
                made_by,
                moved,
            ),
        )
        # A reply leaves the read mark alone: only a read moves it, to what was returned.
        conn.execute("UPDATE concierge_thread SET updated_at = ? WHERE id = ?", (now, thread_id))
        own = own or instruction
        return Message(
            int(seq), who.id, who.role, concierge, now, text, instruction, own, made_by, moved
        )

    def open(
        self,
        who: Principal,
        text: str,
        *,
        instruction: bool = False,
        own: bool = False,
        language: str = "",
    ) -> tuple[Thread, Message]:
        """A new thread of ``who`` with its first message. ``instruction``: the caller (the
        web route) has checked that a person wrote it in a passkey session; ``own``: that they
        wrote it in their own browser session at all; ``language``: of the page they saw."""
        check_text(text)
        thread_id = "th_" + secrets.token_hex(8)
        # ``concierge.chat.ask`` is a read action, so core does not audit it; a new
        # message is still recorded (ids and length only, never the text: decision 10).
        with self._store.atomic() as conn:
            open_count = conn.execute(
                "SELECT COUNT(*) FROM concierge_thread WHERE principal = ? AND closed_at IS NULL",
                (who.id,),
            ).fetchone()[0]
            if open_count >= MAX_OPEN_THREADS:
                raise TooMany("threads")
            self._rate(conn, who)
            now = utc_now()
            conn.execute(
                "INSERT INTO concierge_thread (id, principal, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (thread_id, who.id, now, now),
            )
            message = self._append(
                conn, thread_id, who, text, concierge=False, instruction=instruction, own=own
            )
            self._reads(conn, thread_id, language)
            self._record(who, thread_id, message, "thread open")
        if self._wakes is not None:
            self._wakes.wake_role(CONCIERGE)
        return self.get(thread_id), message

    def write(
        self,
        who: Principal,
        thread_id: str,
        text: str,
        *,
        instruction: bool = False,
        own: bool = False,
        language: str = "",
    ) -> Message:
        """A message by the thread's own principal (the rest: as for ``open``)."""
        check_text(text)
        with self._store.atomic() as conn:
            row = conn.execute(
                "SELECT principal, closed_at FROM concierge_thread WHERE id = ?", (thread_id,)
            ).fetchone()
            if row is None or row[0] != who.id:
                raise ThreadNotFound(thread_id)
            if row[1] is not None:
                raise ThreadError("the thread is closed")
            self._rate(conn, who)
            message = self._append(
                conn, thread_id, who, text, concierge=False, instruction=instruction, own=own
            )
            self._reads(conn, thread_id, language)
            self._record(who, thread_id, message, "message")
        if self._wakes is not None:
            self._wakes.wake_role(CONCIERGE)
        return message

    @staticmethod
    def _reads(conn: sqlite3.Connection, thread_id: str, language: str) -> None:
        if language in LANGUAGES:
            conn.execute(
                "UPDATE concierge_thread SET language = ? WHERE id = ?", (language, thread_id)
            )

    def language(self, thread_id: str) -> str:
        """Of the page the newest message was written on; empty when that is not known."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT language FROM concierge_thread WHERE id = ?", (thread_id,)
            ).fetchone()
        return str(row[0]) if row is not None else ""

    def _record(self, who: Principal, thread_id: str, message: Message, what: str) -> None:
        mark = " instruction" if message.instruction else ""
        self._audit.append(
            who.actor,
            ASK,
            f"concierge:{thread_id} {what} seq={message.seq} len={len(message.body)}{mark}",
            "ok",
        )

    def instruction(self, ref: str) -> str | None:
        """The person whose instruction ``ref`` (``concierge:<thread>#<seq>``) is, while it
        may be carried out: a message MVD marked as an instruction, by the thread's own
        principal, in a thread that is open, still that principal's newest message there,
        and at most ``INSTRUCTION_LIFETIME`` old. Otherwise None."""
        return self._standing(ref, "instruction")

    def asked(self, ref: str) -> str | None:
        """As :meth:`instruction`, for a message its person wrote in their own browser session,
        with or without a strong sign-in: whose question it is, while it still stands."""
        return self._standing(ref, "own")

    def _standing(self, ref: str, mark: Literal["instruction", "own"]) -> str | None:
        found = INSTRUCTION_REF.fullmatch(ref)
        if found is None:
            return None
        thread_id, seq = found.group(1), int(found.group(2))
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT m.author, m.created_at FROM concierge_message m"  # noqa: S608 (constant)
                " JOIN concierge_thread t ON t.id = m.thread"
                f" WHERE m.thread = ? AND m.seq = ? AND m.{mark} = 1 AND m.concierge = 0"
                " AND m.author = t.principal AND t.closed_at IS NULL",
                (thread_id, seq),
            ).fetchone()
            if row is None:
                return None
            later = conn.execute(
                "SELECT 1 FROM concierge_message WHERE thread = ? AND seq > ? AND author = ?"
                " AND concierge = 0",
                (thread_id, seq, str(row[0])),
            ).fetchone()
        written = datetime.fromisoformat(str(row[1]))
        if later is not None or datetime.now(UTC) - written > INSTRUCTION_LIFETIME:
            return None
        return str(row[0])

    def reply(
        self, who: Principal, thread_id: str, text: str, *, made_by: str = "", moved: str = ""
    ) -> Message:
        """A message by the Concierge; it does not move the read mark."""
        check_text(text)
        if not is_concierge(who):
            raise ThreadNotFound(thread_id)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT closed_at FROM concierge_thread WHERE id = ?", (thread_id,)
            ).fetchone()
            if row is None:
                raise ThreadNotFound(thread_id)
            if row[0] is not None:
                raise ThreadError("the thread is closed")
            self._rate(conn, who)
            message = self._append(
                conn, thread_id, who, text, concierge=True, made_by=made_by, moved=moved
            )
            principal = conn.execute(
                "SELECT principal FROM concierge_thread WHERE id = ?", (thread_id,)
            ).fetchone()[0]
        if self._wakes is not None:
            self._wakes.wake([str(principal)])
        return message

    def mark_read(self, who: Principal, thread_id: str, upto: int) -> None:
        """Mark the thread read up to ``upto``, the last message the Concierge was given;
        a message that arrived after that stays unread. The mark never moves back."""
        if not is_concierge(who):
            return
        with self._store.transaction() as conn:
            conn.execute(
                # Nothing is written when there is nothing new: a write tells every open page.
                "UPDATE concierge_thread SET read_upto = ? WHERE id = ? AND read_upto < ?",
                (upto, thread_id, upto),
            )

    def mark_seen(self, who: Principal, thread_id: str, upto: int) -> None:
        """Mark ``who``'s own thread read by them up to ``upto``, the last message they were
        given. On anyone else's thread this does nothing. The mark never moves back."""
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE concierge_thread SET seen_upto = MAX(seen_upto, ?)"
                " WHERE id = ? AND principal = ? AND seen_upto < ?",
                (upto, thread_id, who.id, upto),
            )

    def close(self, who: Principal, thread_id: str) -> Thread:
        """Close a thread: its principal or the Concierge may; messages stay."""
        thread = self.visible_to(who, thread_id)
        if thread.closed_at is not None:
            return thread
        if thread.principal != who.id:
            # The Concierge closes under ``concierge.thread.reply``, a write action that
            # core already audits in the transaction it opened.
            with self._store.transaction() as conn:
                self._set_closed(conn, thread_id)
            return self.get(thread_id)
        # The owner closes under ``concierge.chat.ask`` (read risk): record it here.
        with self._store.atomic() as conn:
            self._set_closed(conn, thread_id)
            self._audit.append(who.actor, ASK, f"concierge:{thread_id} close", "ok")
        return self.get(thread_id)

    @staticmethod
    def _set_closed(conn: sqlite3.Connection, thread_id: str) -> None:
        conn.execute(
            "UPDATE concierge_thread SET closed_at = ? WHERE id = ? AND closed_at IS NULL",
            (utc_now(), thread_id),
        )
