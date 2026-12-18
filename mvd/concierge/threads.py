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

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mvd.core.audit import AuditChain
from mvd.core.identity import Principal
from mvd.core.proposals import is_concierge
from mvd.core.storage import Migration, Schema, Store, utc_now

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
    ),
)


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

    def to_json(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "author": self.author,
            "role": self.role,
            "from_concierge": self.concierge,
            "created_at": self.created_at,
            "text": self.body,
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
        }


def check_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        raise ThreadError(f"a message is 1 to {MAX_TEXT} characters")
    return value


_THREAD_SELECT = """SELECT t.id, t.principal, p.name, t.created_at, t.updated_at, t.closed_at,
        (SELECT COUNT(*) FROM concierge_message m WHERE m.thread = t.id),
        (SELECT COUNT(*) FROM concierge_message m
            WHERE m.thread = t.id AND m.seq > t.read_upto AND m.concierge = 0)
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
    )


class Threads:
    """Threads and messages in the core store."""

    def __init__(self, store: Store, audit: AuditChain) -> None:
        self._store = store
        self._audit = audit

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
                "SELECT seq, author, role, concierge, created_at, body FROM concierge_message"
                " WHERE thread = ? AND seq > ? ORDER BY seq",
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
        self, conn: sqlite3.Connection, thread_id: str, who: Principal, text: str, concierge: bool
    ) -> Message:
        now = utc_now()
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM concierge_message WHERE thread = ?",
            (thread_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO concierge_message (thread, seq, author, role, concierge, created_at,"
            " body) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (thread_id, seq, who.id, who.role, int(concierge), now, text),
        )
        updates = "updated_at = ?" + (", read_upto = ?" if concierge else "")
        values: tuple[object, ...] = (now, seq, thread_id) if concierge else (now, thread_id)
        conn.execute(f"UPDATE concierge_thread SET {updates} WHERE id = ?", values)  # noqa: S608 (fixed columns)
        return Message(int(seq), who.id, who.role, concierge, now, text)

    def open(self, who: Principal, text: str) -> tuple[Thread, Message]:
        """A new thread of ``who`` with its first message."""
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
            message = self._append(conn, thread_id, who, text, concierge=False)
            self._record(who, thread_id, message, "thread open")
        return self.get(thread_id), message

    def write(self, who: Principal, thread_id: str, text: str) -> Message:
        """A message by the thread's own principal."""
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
            message = self._append(conn, thread_id, who, text, concierge=False)
            self._record(who, thread_id, message, "message")
            return message

    def _record(self, who: Principal, thread_id: str, message: Message, what: str) -> None:
        self._audit.append(
            who.actor,
            ASK,
            f"concierge:{thread_id} {what} seq={message.seq} len={len(message.body)}",
            "ok",
        )

    def reply(self, who: Principal, thread_id: str, text: str) -> Message:
        """A message by the Concierge; it also marks the thread read up to here."""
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
            return self._append(conn, thread_id, who, text, concierge=True)

    def mark_read(self, who: Principal, thread_id: str, upto: int) -> None:
        """Mark the thread read up to ``upto``, the last message the Concierge was given;
        a message that arrived after that stays unread. The mark never moves back."""
        if not is_concierge(who):
            return
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE concierge_thread SET read_upto = MAX(read_upto, ?) WHERE id = ?",
                (upto, thread_id),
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
