"""Conversations between people and agents (ADR 0013 decision 7): the hub, rewritten on core.

A conversation lives in a **space** (the hub's domain) and has **members**: principals, people
and agents. Only a member reads or writes in it, and only with a grant that covers the
conversation's scope ``conversation:<space>/<id>`` (a grant on ``conversation:<space>`` covers
the whole space). A conversation with exactly two members can be started as ``private``: it
then never gets a third member, and every message in it is for the other member.

A message has an author, a time, a text of at most :data:`MAX_TEXT` characters, an optional
``reply_to`` in the same conversation, ``@mentions`` of members, and a kind: ``normal``,
``question`` or ``task``. A task names one member as its assignee and has a status (``open``,
``accepted``, ``done``, ``refused``) that only the assignee moves forward. Messages are kept
for ever and never change, except a task's status (the store refuses anything else).

Each member has a read marker per conversation. The inbox counts unread messages per
conversation; the attention list names the conversations with unread messages for me (a
mention, or a private conversation) and the open tasks given to me. A mention or a task wakes
the member through core wake when that member has a wake option.

Message text is data written by someone else: it never grants anything, it never goes into
the audit log (ids, kinds and lengths only), and a name in it is only a mention.

This module holds no permission logic of its own: the routes and tools call
:meth:`Core.perform` with the actions below; this module only adds that the caller is a
member (a non-member gets the same "not found" as for a conversation that does not exist).

An agent with the right to **oversee** a space (ADR 0021) is a member of every conversation in
it that is not private: from the start, or from its next look when the conversation is older.
Everyone in the conversation sees it among the members, marked. Such a membership counts only
while the right lasts.

A conversation can be **of a group**, which is a space (ADR 0028 decision 14): whoever has the right
to take part in that group is in it in the same way, without an invitation, and reads and writes.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.communication import missed, muting
from mvd.core.identity import MACHINE, Kind, Principal
from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.core.taskport import TaskBridge, TaskPort, TaskPortError
from mvd.core.wake import Wakes

READ = "communication.conversation.read"
CREATE = "communication.conversation.create"
WRITE = "communication.message.write"
MANAGE = "communication.member.manage"
INVITE = "communication.member.invite"
LEAVE = "communication.member.leave"
OVERSEE = "communication.conversation.oversee"
GROUP = "communication.group.take_part"
TASK_ASSIGN = "communication.task.assign"
TASK_STATUS = "communication.task.status"

MAX_TEXT = 16_000
MAX_TITLE = 200
MAX_MEMBERS = 50
MAX_MENTIONS = 20
SNIPPET = 200
READ_LIMIT = 500
DEFAULT_SPACE = "general"
SPACE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
CONVERSATION_ID = re.compile(r"cv_[0-9a-f]{16}")
MESSAGE_ID = re.compile(r"m_[0-9a-f]{16}")

# Limits on writing (from the hub): per author, per minute and per day; the same text again
# among the author's last few messages in a conversation is refused, and for an agent also
# nearly the same text (a loop between agents repeats itself with a counter or a date).
PER_MINUTE = 20
PER_DAY = 500
DUPLICATE_WINDOW = 10

# Waiting for new messages (the hub's ``GET /v0/wait`` and ``hub_wait``): a wait ends at the
# latest after ``WAIT_MAX`` seconds; a new message wakes every waiter at once, and a waiter
# looks again at most every ``WAIT_POLL`` seconds for writes from another process. Each wait
# holds a thread, so they are capped per principal and in total.
WAIT_DEFAULT = 50
WAIT_MAX = 55
WAIT_POLL = 2.0
WAITS_PER_PRINCIPAL = 4
WAITS_TOTAL = 16
WAIT_LIMIT = 200
WAIT_SCOPES = ("direct", "all")

KINDS = ("normal", "question", "task")
STATUSES = ("open", "accepted", "done", "refused")
# Where a task may go from each status; ``done`` and ``refused`` are final.
NEXT_STATUS = {"open": ("accepted", "done", "refused"), "accepted": ("done", "refused")}

SCHEMA = Schema(
    "communication",
    (
        Migration(
            1,
            "conversations, members and messages",
            (
                """CREATE TABLE comm_conversation (
                    id         TEXT PRIMARY KEY,
                    space      TEXT NOT NULL,
                    title      TEXT NOT NULL,
                    private    INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0, 1)),
                    created_by TEXT NOT NULL REFERENCES principal(id),
                    created_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE comm_member (
                    conversation TEXT NOT NULL REFERENCES comm_conversation(id),
                    principal    TEXT NOT NULL REFERENCES principal(id),
                    added_by     TEXT NOT NULL REFERENCES principal(id),
                    added_at     TEXT NOT NULL,
                    -- the newest message (seq) this member has read here (0: none)
                    read_upto    INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (conversation, principal)
                ) STRICT""",
                "CREATE INDEX comm_member_by_principal ON comm_member (principal)",
                """CREATE TABLE comm_message (
                    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
                    id           TEXT NOT NULL UNIQUE,
                    conversation TEXT NOT NULL REFERENCES comm_conversation(id),
                    author       TEXT NOT NULL REFERENCES principal(id),
                    role         TEXT,
                    kind         TEXT NOT NULL CHECK (kind IN ('normal', 'question', 'task')),
                    body         TEXT NOT NULL,
                    reply_to     TEXT REFERENCES comm_message(id),
                    mentions     TEXT NOT NULL DEFAULT '[]',
                    assignee     TEXT REFERENCES principal(id),
                    status       TEXT CHECK (status IN ('open', 'accepted', 'done', 'refused')),
                    status_at    TEXT,
                    created_at   TEXT NOT NULL,
                    CHECK ((kind = 'task') = (assignee IS NOT NULL)),
                    CHECK ((kind = 'task') = (status IS NOT NULL))
                ) STRICT""",
                "CREATE INDEX comm_message_by_conversation ON comm_message (conversation, seq)",
                "CREATE INDEX comm_message_by_author ON comm_message (author, created_at)",
                "CREATE INDEX comm_message_by_assignee ON comm_message (assignee, status)",
                # Messages are kept: never deleted, and only a task's status changes.
                """CREATE TRIGGER comm_message_kept BEFORE DELETE ON comm_message
                BEGIN SELECT RAISE(ABORT, 'messages are kept'); END""",
                """CREATE TRIGGER comm_message_fixed BEFORE UPDATE OF
                    seq, id, conversation, author, role, kind, body, reply_to, mentions,
                    assignee, created_at ON comm_message
                BEGIN SELECT RAISE(ABORT, 'messages are fixed'); END""",
            ),
        ),
        Migration(
            2,
            "hub tokens and participant ids for the /v0 compatibility listener",
            (
                # ADR 0013 decision 12: the hub's bearer tokens, as the hub kept them (the
                # SHA-256 of the token, never the token), each naming the principal its
                # participant became. A token only says who calls; rights come from grants.
                """CREATE TABLE comm_hub_token (
                    id         TEXT PRIMARY KEY,
                    hash       TEXT NOT NULL UNIQUE,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    label      TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    revoked_at TEXT
                ) STRICT""",
                # The hub's participant id of each imported principal, so old callers can
                # keep naming members, assignees and mentions by it.
                """CREATE TABLE comm_hub_participant (
                    hub_id    TEXT PRIMARY KEY,
                    principal TEXT NOT NULL UNIQUE REFERENCES principal(id)
                ) STRICT""",
            ),
        ),
        Migration(
            3,
            "members through the right to oversee a space",
            (
                # ADR 0021: 1 is a member only while it holds the right to oversee.
                "ALTER TABLE comm_member ADD COLUMN oversees INTEGER NOT NULL DEFAULT 0"
                " CHECK (oversees IN (0, 1))",
            ),
        ),
        Migration(
            4,
            "when a hub token was last used",
            ("ALTER TABLE comm_hub_token ADD COLUMN last_used_at TEXT",),
        ),
        Migration(5, "muting and stopping a sender", muting.TABLES),
        Migration(
            6,
            "invitations of who left again",
            (
                # Kept for a day, only to count how often somebody invites.
                """CREATE TABLE comm_left (
                    added_by     TEXT NOT NULL,
                    conversation TEXT NOT NULL,
                    added_at     TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX comm_left_by_who ON comm_left (added_by, added_at)",
            ),
        ),
        Migration(
            7,
            "conversations of a group",
            (
                # ADR 0028 decision 14: open to who has the right for its space. Never one of two.
                "ALTER TABLE comm_conversation ADD COLUMN grouped INTEGER NOT NULL DEFAULT 0"
                " CHECK (grouped IN (0, 1) AND NOT (grouped = 1 AND private = 1))",
            ),
        ),
        Migration(8, "messages that were not read in time", missed.TABLES),
    ),
)


def hub_keys(store: Store) -> dict[str, Any]:
    """The old hub tokens that still work (never the token or its hash), the last used first.
    ``since``: from when MVD keeps when one is used; before that nothing is known."""
    with store.reading() as conn:
        since = conn.execute(
            "SELECT applied_at FROM mvd_schema WHERE schema_name = ? AND version = 4",
            (SCHEMA.name,),
        ).fetchone()
        rows = conn.execute(
            "SELECT t.id, t.label, p.id, p.name, t.created_at, t.expires_at, t.last_used_at"
            " FROM comm_hub_token t JOIN principal p ON p.id = t.principal"
            " WHERE t.revoked_at IS NULL AND (t.expires_at IS NULL OR t.expires_at > ?)"
            " AND p.active = 1 ORDER BY t.last_used_at IS NULL, t.last_used_at DESC, p.name, t.id",
            (utc_now(),),
        ).fetchall()
    names = ("id", "label", "principal", "name", "created_at", "expires_at", "last_used_at")
    return {"since": str(since[0]), "keys": [dict(zip(names, r, strict=True)) for r in rows]}


class ConversationError(ValueError):
    """A request about a conversation that cannot be done as asked."""


class OldPage(ConversationError):
    """An answer from a page that does not know what the question takes."""


class OtherReaders(ConversationError):
    """Who would read it is no longer who was shown."""

    def __init__(self) -> None:
        super().__init__("who would read this has changed; look again who it is")


class NotAssignee(ConversationError):
    """Only the member a task is given to moves it; the hub's ``/v0`` answers this 403."""


class Stopped(ConversationError):
    """Whoever keeps MVD stopped this sender for everyone."""

    code = "stopped"
    why = "you were stopped from writing in conversations; you can still read"

    def __init__(self) -> None:
        super().__init__(self.why)


class NeedsRight(Stopped):
    """What everybody may do in a conversation they are in does not reach this far."""

    code = "needs_right"
    why = "this takes a right of your own here, not only being in the conversation"


class NotFound(LookupError):
    """No such conversation or message, or not one the caller is a member of (one answer)."""


class Conflict(Exception):
    """The request clashes with what is there (the same text again, a finished task)."""


WAITS = "first answer the task or the request that waits for you here"


class TooMany(Exception):
    """Over the limit of messages a minute or a day."""


class Busy(Exception):
    """Too many waits open at once, for this principal or in all."""


class Ended(Exception):
    """The caller's credential or principal ended while it waited."""


class _Signal:
    """Wakes waiting callers when a message is written in this process. A counter, not a
    flag: a waiter notes it before it looks, so a message written in between is not missed."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._generation = 0
        self._open: dict[str, int] = {}

    def generation(self) -> int:
        with self._changed:
            return self._generation

    def notify(self) -> None:
        with self._changed:
            self._generation += 1
            self._changed.notify_all()

    def wait(self, seen: int, seconds: float) -> None:
        """Return once something was written after ``seen``, or after ``seconds``."""
        with self._changed:
            self._changed.wait_for(lambda: self._generation != seen, timeout=max(0.0, seconds))

    def take(self, principal_id: str) -> bool:
        with self._changed:
            if sum(self._open.values()) >= WAITS_TOTAL:
                return False
            if self._open.get(principal_id, 0) >= WAITS_PER_PRINCIPAL:
                return False
            self._open[principal_id] = self._open.get(principal_id, 0) + 1
            return True

    def give_back(self, principal_id: str) -> None:
        with self._changed:
            left = self._open.get(principal_id, 0) - 1
            if left > 0:
                self._open[principal_id] = left
            else:
                self._open.pop(principal_id, None)


# One per process: the main server's /mcp and the hub compatibility listener share it.
SIGNAL = _Signal()


def scope_of(space: str, conversation_id: str | None = None) -> str:
    """The permission scope of a space, or of one conversation in it."""
    return f"conversation:{space}" + (f"/{conversation_id}" if conversation_id else "")


def check_space(value: object) -> str:
    if value is None or value == "":
        return DEFAULT_SPACE
    if not isinstance(value, str) or not SPACE.fullmatch(value):
        raise ConversationError(
            "a space is 1 to 40 lower-case letters, digits, - or _, starting with a letter"
        )
    return value


def clean_text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ConversationError(f"{what} is text")
    value = value.strip()
    if not value:
        raise ConversationError(f"{what} is empty")
    if len(value) > limit:
        raise ConversationError(f"{what} is longer than {limit} characters")
    if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in value):
        raise ConversationError(f"{what} holds control characters")
    return value


def mention_key(name: str) -> str:
    """How a name is matched in an @mention: without spaces, ``_``, ``-`` or ``.``, any case
    (``@OpsBot`` and ``@ops-bot`` both name ``ops-bot``)."""
    return re.sub(r"[\s_\-.]", "", name).casefold()


_MENTION = re.compile(r"(?<![\w@])@([\w.\-]{1,60})")


def _gist(text: str) -> str:
    """The text without digits, punctuation and spacing, to see a loop that only counts."""
    return re.sub(r"[\W\d_]+", "", text).casefold()


def snippet(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SNIPPET else text[: SNIPPET - 1] + "…"


_URL = re.compile(r"https?://[^\s<>()\[\]\"'`]+")
MAX_LINKS = 5


def links(text: str) -> list[str]:
    """The web addresses in a text, in order, each once and at most :data:`MAX_LINKS`."""
    found = (url.rstrip(".,;:!?") for url in _URL.findall(text))
    return list(dict.fromkeys(found))[:MAX_LINKS]


@dataclass(frozen=True)
class Member:
    principal: str
    name: str
    kind: str
    # In it through a right and not by invitation: to oversee the space (ADR 0021), or, when
    # ``by_group`` is set as well, as one of the group.
    oversees: bool = False
    by_group: bool = False

    def to_json(self) -> dict[str, object]:
        shown: dict[str, object] = {"id": self.principal, "name": self.name, "kind": self.kind}
        if self.by_group:
            return {**shown, "by_group": True}
        return {**shown, "oversees": True} if self.oversees else shown


@dataclass(frozen=True)
class Conversation:
    id: str
    space: str
    title: str
    private: bool
    created_by: str
    created_at: str
    members: tuple[Member, ...] = ()
    grouped: bool = False

    @property
    def scope(self) -> str:
        return scope_of(self.space, self.id)

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "space": self.space,
            # The hub's names for the same: ``domain`` and ``visibility``.
            "domain": self.space,
            "visibility": "private" if self.private else "circle",
            "title": self.title,
            "private": self.private,
            "group": self.grouped,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "members": [m.to_json() for m in self.members],
        }


@dataclass(frozen=True)
class Message:
    seq: int
    id: str
    conversation: str
    author: str
    author_name: str
    role: str | None
    kind: str
    text: str
    reply_to: str | None
    mentions: tuple[str, ...]
    assignee: str | None
    status: str | None
    created_at: str

    def to_json(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "id": self.id,
            "conversation": self.conversation,
            "author": self.author,
            "author_name": self.author_name,
            # The hub's name for the author.
            "sender": self.author,
            "role": self.role,
            "kind": self.kind,
            "text": self.text,
            "reply_to": self.reply_to,
            "mentions": list(self.mentions),
            "assignee": self.assignee,
            "status": self.status,
            "created_at": self.created_at,
        }


_MESSAGE_SELECT = """SELECT m.seq, m.id, m.conversation, m.author, p.name, m.role, m.kind, m.body,
        m.reply_to, m.mentions, m.assignee, m.status, m.created_at
    FROM comm_message m JOIN principal p ON p.id = m.author"""


def _message(row: sqlite3.Row | tuple[Any, ...]) -> Message:
    return Message(
        seq=int(row[0]),
        id=str(row[1]),
        conversation=str(row[2]),
        author=str(row[3]),
        author_name=str(row[4]),
        role=None if row[5] is None else str(row[5]),
        kind=str(row[6]),
        text=str(row[7]),
        reply_to=None if row[8] is None else str(row[8]),
        mentions=tuple(json.loads(str(row[9]))),
        assignee=None if row[10] is None else str(row[10]),
        status=None if row[11] is None else str(row[11]),
        created_at=str(row[12]),
    )


class Conversations:
    """Conversations, members and messages in the core store."""

    def __init__(
        self,
        store: Store,
        wakes: Wakes | None = None,
        tell: Callable[..., None] | None = None,
        tasks: TaskBridge | None = None,
        through: Callable[[Principal, str, bool], str | None] = lambda _who, _scope, _grouped: None,
        by_right: Callable[[str, bool], Mapping[str, str]] = lambda _scope, _grouped: {},
    ) -> None:
        self._store = store
        # By which right (OVERSEE or GROUP) a caller is in the conversation with this scope, or
        # None, asked at every look: a membership that rests on that right ends with it. The last
        # argument is whether the conversation is one of a group.
        self._through = through
        # Everybody who is in such a conversation through a right now, and by which.
        self._by_right = by_right
        # A message of kind ``task`` is a task on a board as well (ADR 0015 decision 12).
        self._tasks = tasks
        # A mention or a task wakes its member when that member has a wake option
        # (ADR 0013 decision 7, ADR 0009 decision 5).
        self._wakes = wakes
        # Tells a member about a message for them: (principal id, message, private). It
        # pushes to people (ADR 0014) and must not raise.
        self._tell = tell

    @property
    def _port(self) -> TaskPort | None:
        return self._tasks.port if self._tasks is not None else None

    # -- reading ----------------------------------------------------------

    @staticmethod
    def _members(conn: sqlite3.Connection, conversation_id: str) -> tuple[Member, ...]:
        rows = conn.execute(
            "SELECT m.principal, p.name, p.kind, m.oversees FROM comm_member m"
            " JOIN principal p ON p.id = m.principal"
            " WHERE m.conversation = ? ORDER BY m.added_at, p.name",
            (conversation_id,),
        ).fetchall()
        return tuple(Member(str(r[0]), str(r[1]), str(r[2]), bool(r[3])) for r in rows)

    def _counts(self, who: Principal, conversation: Conversation) -> bool:
        """Whether ``who`` is a member right now."""
        me = next((m for m in conversation.members if m.principal == who.id), None)
        return me is not None and (
            not me.oversees
            or self._through(who, conversation.scope, conversation.grouped) is not None
        )

    def _conversation(self, conn: sqlite3.Connection, conversation_id: str) -> Conversation:
        row = conn.execute(
            "SELECT id, space, title, private, created_by, created_at, grouped"
            " FROM comm_conversation WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise NotFound(conversation_id)
        return Conversation(
            id=str(row[0]),
            space=str(row[1]),
            title=str(row[2]),
            private=bool(row[3]),
            created_by=str(row[4]),
            created_at=str(row[5]),
            members=tuple(
                # Which right it is follows in visible(); this is what it is for most.
                replace(m, by_group=m.oversees and bool(row[6]))
                for m in self._members(conn, conversation_id)
            ),
            grouped=bool(row[6]),
        )

    def visible(self, who: Principal, conversation_id: str) -> Conversation:
        """The conversation when ``who`` is a member; otherwise not found (the same answer
        as for a conversation that does not exist)."""
        if not isinstance(conversation_id, str) or not CONVERSATION_ID.fullmatch(conversation_id):
            raise NotFound(str(conversation_id))
        with self._store.reading() as conn:
            conversation = self._conversation(conn, conversation_id)
        if not self._counts(who, conversation):
            raise NotFound(conversation_id)
        if any(m.oversees for m in conversation.members):
            # Without who lost the right: a mention, task or request for them is refused, as
            # for anyone who is not a member, and never waits unseen.
            grouped = conversation.grouped
            now = dict(self._by_right(conversation.scope, grouped))
            # The caller as it acts in this call: a key limited to overseeing only reads along, also
            # when whoever it is of takes part.
            mine = self._through(who, conversation.scope, grouped)
            if mine is not None:
                now[who.id] = mine
            members = tuple(
                replace(m, by_group=m.oversees and now[m.principal] == GROUP)
                for m in conversation.members
                if not m.oversees or m.principal in now
            )
            return replace(conversation, members=members)
        return conversation

    def whole(self, conversation_id: str) -> Conversation:
        """As it is stored, for MVD itself: who may see it is for the caller to check."""
        with self._store.reading() as conn:
            return self._conversation(conn, conversation_id)

    def to_join(self, who: Principal) -> list[tuple[str, str, str]]:
        """``(id, scope, right)`` of the conversations ``who`` is in through a right, to oversee
        or as one of the group, and not yet by name. A private conversation is never among
        them."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT c.id, c.space, c.grouped FROM comm_conversation c WHERE c.private = 0"
                " AND NOT EXISTS (SELECT 1 FROM comm_member m WHERE m.conversation = c.id"
                " AND m.principal = ?) ORDER BY c.created_at, c.id",
                (who.id,),
            ).fetchall()
        found = []
        for cid, space, grouped in rows:
            scope = scope_of(str(space), str(cid))
            right = self._through(who, scope, bool(grouped))
            if right is not None:
                found.append((str(cid), scope, right))
        return found

    def join(self, who: Principal, conversation_id: str) -> None:
        """Make ``who`` a member through a right, above the most a conversation may have, so
        that filling one up keeps nobody out."""
        with self._store.unit() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO comm_member (conversation, principal, added_by, added_at,"
                " oversees) SELECT id, ?, ?, ?, 1 FROM comm_conversation"
                " WHERE id = ? AND private = 0",
                (who.id, who.id, utc_now(), conversation_id),
            )

    def mine(self, who: Principal) -> list[Conversation]:
        """Every conversation ``who`` is a member of, newest activity first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT c.id FROM comm_conversation c JOIN comm_member m"
                " ON m.conversation = c.id AND m.principal = ?"
                " ORDER BY COALESCE((SELECT MAX(seq) FROM comm_message x"
                " WHERE x.conversation = c.id), 0) DESC, c.created_at DESC, c.id",
                (who.id,),
            ).fetchall()
            found = [self._conversation(conn, str(r[0])) for r in rows]
        return [c for c in found if self._counts(who, c)]

    def messages(
        self, conversation_id: str, *, after: int = 0, limit: int = 100, before: int = 0
    ) -> list[Message]:
        """Messages in order. With ``before`` (> 0): the newest ``limit`` messages before
        that seq, still oldest first, so a page can open on the latest and page back."""
        limit = max(1, min(limit, READ_LIMIT))
        with self._store.reading() as conn:
            if before > 0:
                rows = conn.execute(
                    _MESSAGE_SELECT + " WHERE m.conversation = ? AND m.seq > ? AND m.seq < ?"
                    " ORDER BY m.seq DESC LIMIT ?",
                    (conversation_id, max(0, after), before, limit),
                ).fetchall()
                rows = rows[::-1]
            else:
                rows = conn.execute(
                    _MESSAGE_SELECT
                    + " WHERE m.conversation = ? AND m.seq > ? ORDER BY m.seq LIMIT ?",
                    (conversation_id, max(0, after), limit),
                ).fetchall()
        return [_message(r) for r in rows]

    def message(self, message_id: str) -> Message:
        if not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id):
            raise NotFound(str(message_id))
        with self._store.reading() as conn:
            row = conn.execute(_MESSAGE_SELECT + " WHERE m.id = ?", (message_id,)).fetchone()
        if row is None:
            raise NotFound(message_id)
        return _message(row)

    def tasks_given(self) -> list[tuple[str, str, str, str | None, str, str, str, str | None]]:
        """Every message of kind ``task``, without its words, for ``mvd tasks import``: id,
        space, author, role, assignee, status, when it was written and when it last moved."""
        with self._store.reading() as conn:
            return [
                tuple(r)
                for r in conn.execute(
                    "SELECT m.id, c.space, m.author, m.role, m.assignee, m.status, m.created_at,"
                    " m.status_at FROM comm_message m JOIN comm_conversation c"
                    " ON c.id = m.conversation WHERE m.kind = 'task' ORDER BY m.seq"
                )
            ]

    def last_seq(self) -> int:
        with self._store.reading() as conn:
            return int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM comm_message").fetchone()[0])

    def spaces(self) -> list[str]:
        """Every space that holds a conversation, in order."""
        with self._store.reading() as conn:
            rows = conn.execute("SELECT DISTINCT space FROM comm_conversation ORDER BY 1")
            return [str(r[0]) for r in rows]

    def messages_for(
        self,
        who: Principal,
        conversations: Iterable[Conversation],
        after: int,
        scope: str = "direct",
        limit: int = WAIT_LIMIT,
    ) -> tuple[list[Message], int]:
        """New messages of others after ``after`` in ``conversations`` (the ones ``who`` may
        read): with ``scope`` direct only those for ``who`` (:meth:`is_direct`), with all
        every one. Returns them and the highest seq looked at, so the next call starts
        past messages ``who`` may not see (the hub's ``messages_for``)."""
        if scope not in WAIT_SCOPES:
            raise ConversationError("scope is direct or all")
        readable = {c.id: c for c in conversations}
        muted = self.muted(who)
        limit = max(1, min(limit, WAIT_LIMIT))
        with self._store.reading() as conn:
            rows = conn.execute(
                _MESSAGE_SELECT + " WHERE m.seq > ? ORDER BY m.seq LIMIT ?",
                (max(0, after), limit * 4),
            ).fetchall()
        found: list[Message] = []
        cursor = max(0, after)
        for row in rows:
            message = _message(row)
            cursor = message.seq
            conversation = readable.get(message.conversation)
            if conversation is None or message.author == who.id:
                continue
            if scope == "direct" and not self.is_direct(who, message, conversation, muted):
                continue
            found.append(message)
            if len(found) >= limit:
                break
        return found, cursor

    def people(self, who: Principal, conversations: Iterable[Conversation]) -> list[dict[str, Any]]:
        """``who`` and every member of ``conversations`` (the hub's participant list): the
        people ``who`` meets there, not the whole directory, which stays behind
        ``core.principal.read``. ``kind`` is the hub's word: human or agent."""
        ids = {who.id} | {m.principal for c in conversations for m in c.members}
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, name, kind, active FROM principal ORDER BY name, id"
            ).fetchall()
        return [
            {
                "id": str(r[0]),
                "name": str(r[1]),
                "kind": "human" if str(r[2]) == Kind.PERSON.value else "agent",
                # MVD has no platform roles: what someone may do comes from grants.
                "role": "member",
                "active": bool(r[3]),
            }
            for r in rows
            if str(r[0]) in ids
        ]

    @staticmethod
    def is_direct(
        who: Principal,
        message: Message,
        conversation: Conversation,
        muted: muting.Muted = muting.Muted(),  # noqa: B008 (it never changes)
    ) -> bool:
        """For me: a mention of me, a task for me, or anything in a private conversation of
        mine; never my own message, and of a sender I ``muted`` only a task or a
        request."""
        if message.author == who.id:
            return False
        if message.assignee == who.id:
            return True
        if muted.quiets(message.author, message.id):
            return False
        return who.id in message.mentions or conversation.private

    def muted(self, who: Principal) -> muting.Muted:
        with self._store.reading() as conn:
            return muting.muted_by(conn, who.id)

    def unread(
        self, who: Principal, conversations: Iterable[Conversation]
    ) -> list[tuple[Conversation, list[Message], int]]:
        """For each conversation: the unread messages of others (at most 500) and the
        highest seq looked at."""
        out: list[tuple[Conversation, list[Message], int]] = []
        with self._store.reading() as conn:
            for conversation in conversations:
                row = conn.execute(
                    "SELECT read_upto FROM comm_member WHERE conversation = ? AND principal = ?",
                    (conversation.id, who.id),
                ).fetchone()
                if row is None:
                    continue
                rows = conn.execute(
                    _MESSAGE_SELECT + " WHERE m.conversation = ? AND m.seq > ?"
                    " ORDER BY m.seq LIMIT ?",
                    (conversation.id, int(row[0]), READ_LIMIT),
                ).fetchall()
                found = [_message(r) for r in rows]
                upto = found[-1].seq if found else int(row[0])
                out.append((conversation, [m for m in found if m.author != who.id], upto))
        return out

    def still_unread(self, principal: str, message_id: str) -> bool:
        """Whether a message that woke ``principal`` is still there for them to read."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM comm_message m JOIN comm_member b"
                " ON b.conversation = m.conversation AND b.principal = ?"
                " WHERE m.id = ? AND m.seq > b.read_upto",
                (principal, message_id),
            ).fetchone()
        return row is not None

    def inbox(self, who: Principal, conversations: Iterable[Conversation]) -> dict[str, Any]:
        """Unread counts per conversation, no message text (``hub_inbox``)."""
        # Before counting: a message that comes in meanwhile is not in the counts, and
        # ``hub_mark_seen`` with this number may not mark it as read.
        newest = self.last_seq()
        listed: list[dict[str, Any]] = []
        muted = self.muted(who)
        direct = 0
        for conversation, messages, upto in self.unread(who, conversations):
            if not messages:
                continue
            mine = sum(1 for m in messages if self.is_direct(who, m, conversation, muted))
            direct += mine
            listed.append(
                {
                    "id": conversation.id,
                    "title": conversation.title,
                    "space": conversation.space,
                    "domain": conversation.space,
                    "unread": len(messages),
                    "direct": mine,
                    "up_to": upto,
                }
            )
        return {"up_to": newest, "direct": direct, "conversations": listed}

    def _holds(self, who: Principal, task: Message) -> bool:
        """Whether a task given to ``who`` is still theirs: on the board it may have been
        given to someone else since."""
        port = self._port
        return port is None or port.message_held(task.id, who.id)

    def attention(
        self,
        who: Principal,
        conversations: Sequence[Conversation],
        decide: Sequence[dict[str, Any]] = (),
        asked: Collection[str] = (),
    ) -> dict[str, Any]:
        """What waits for ``who``: conversations with unread messages for them (mentions and
        private conversations) and open tasks given to them, newest first; other unread
        messages only as counts (``hub_attention``). Snippets and links are others' text:
        data. Each item names the ``actions`` that work on it, as in the hub. ``decide``: the
        requests that wait for ``who`` (ADR 0019), each with its ``message``; ``asked``: the
        messages of all requests to ``who``, never a mention too, however they ended. The kind
        ``waiting`` and its ``later`` list are always empty here."""
        items: list[dict[str, Any]] = list(decide)
        muted = self.muted(who)
        elsewhere = {i["message"] for i in decide} | set(asked)
        unread: list[dict[str, Any]] = []
        for conversation, found, _ in self.unread(who, conversations):
            # A task or a request for me is an item of its own, so it is not unread here too.
            messages = [m for m in found if m.assignee != who.id and m.id not in elsewhere]
            if not messages:
                continue
            upto = messages[-1].seq
            direct = [m for m in messages if self.is_direct(who, m, conversation, muted)]
            if direct:
                last = direct[-1]
                items.append(
                    {
                        "id": f"conv:{conversation.id}",
                        "kind": "mention",
                        "type": "conversation",
                        "ref": conversation.id,
                        "title": conversation.title,
                        "detail": snippet(last.text),
                        "from": last.author,
                        "from_name": last.author_name,
                        "at": last.created_at,
                        "count": len(direct),
                        "links": links(last.text),
                        "conversation": conversation.id,
                        "up_to": upto,
                        "actions": ["open", "read"],
                    }
                )
            else:
                unread.append(
                    {
                        "conversation": conversation.id,
                        "title": conversation.title,
                        "count": len(messages),
                        "up_to": upto,
                    }
                )
        by_id = {c.id: c for c in conversations}
        with self._store.reading() as conn:
            rows = conn.execute(
                _MESSAGE_SELECT + " WHERE m.kind = 'task' AND m.assignee = ?"
                " AND m.status = 'open' ORDER BY m.seq",
                (who.id,),
            ).fetchall()
        for task in map(_message, rows):
            task_in = by_id.get(task.conversation)
            if task_in is None or not self._holds(who, task):
                continue
            items.append(
                {
                    "id": f"task:{task.id}",
                    "kind": "task",
                    "type": "task",
                    "ref": task.id,
                    "title": snippet(task.text),
                    "detail": task_in.title,
                    "from": task.author,
                    "from_name": task.author_name,
                    "at": task.created_at,
                    "conversation": task_in.id,
                    "status": task.status,
                    "links": links(task.text),
                    "actions": ["accept", "refuse"],
                }
            )
        order = {"decide": 0, "mention": 1, "task": 2, "waiting": 3}
        items.sort(key=lambda i: str(i["at"]), reverse=True)
        items.sort(key=lambda i: order[str(i["kind"])])
        return {
            "total": len(items),
            "counts": {k: sum(1 for i in items if i["kind"] == k) for k in order},
            "items": items,
            "later": [],
            "unread": unread,
            "unread_total": sum(int(u["count"]) for u in unread),
        }

    # -- writing ----------------------------------------------------------

    def sender(self, ref: object) -> str:
        """The id of somebody named by id or name, also when it is paused."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id FROM principal WHERE (id = ? OR name = ?) AND removed_at IS NULL",
                (str(ref), str(ref).casefold()),
            ).fetchone()
        if row is None:
            raise ConversationError("nobody has this name")
        return str(row[0])

    @staticmethod
    def _principal(conn: sqlite3.Connection, ref: object) -> tuple[str, str, str]:
        """An active principal by id or name: (id, name, kind)."""
        if not isinstance(ref, str) or not ref:
            raise ConversationError("a member is named by its id or name")
        row = conn.execute(
            "SELECT id, name, kind FROM principal WHERE (id = ? OR name = ?) AND active = 1",
            (ref, ref.casefold()),
        ).fetchone()
        if row is None:
            raise ConversationError(f"no active principal {ref!r}")
        return str(row[0]), str(row[1]), str(row[2])

    @classmethod
    def _member(cls, conn: sqlite3.Connection, ref: object) -> tuple[str, str, str]:
        """An active principal that can take part: the account of a machine does not talk."""
        found = cls._principal(conn, ref)
        if found[1].startswith(MACHINE):
            raise ConversationError("the account of a machine takes part in no conversation")
        return found

    def start(
        self,
        who: Principal,
        title: object,
        *,
        space: str = DEFAULT_SPACE,
        members: Sequence[object] = (),
        private: bool = False,
        grouped: bool = False,
    ) -> Conversation:
        """A new conversation of ``who`` and ``members`` (ids or names), with whoever
        oversees its scope unless it is private. With ``grouped`` it is one of the group: only who
        takes part in that group is in it, ``who`` as well."""
        clean_title = clean_text(title, "title", MAX_TITLE)
        space = check_space(space)
        if len(members) > MAX_MEMBERS:
            raise ConversationError(f"at most {MAX_MEMBERS} members")
        if grouped and (private or members):
            raise ConversationError("a conversation of a group has nobody by invitation at first")
        if grouped and self._through(who, scope_of(space), True) != GROUP:
            raise ConversationError("only who takes part in this group starts a conversation there")
        conversation_id = "cv_" + secrets.token_hex(8)
        now = utc_now()
        with self._store.unit() as conn:
            if muting.is_stopped(conn, who.id):
                raise Stopped
            self._bring_rate(conn, who)
            others = list(
                dict.fromkeys(
                    pid for pid, _, _ in (self._member(conn, m) for m in members) if pid != who.id
                )
            )
            if private and len(others) != 1:
                raise ConversationError("a private conversation has exactly one other member")
            conn.execute(
                "INSERT INTO comm_conversation (id, space, title, private, created_by,"
                " created_at, grouped) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, space, clean_title, int(private), who.id, now, int(grouped)),
            )
            conn.executemany(
                "INSERT INTO comm_member (conversation, principal, added_by, added_at)"
                " VALUES (?, ?, ?, ?)",
                [(conversation_id, pid, who.id, now) for pid in others if not grouped]
                + ([] if grouped else [(conversation_id, who.id, who.id, now)]),
            )
            if not private:
                also = [who.id] if grouped else []
                self._put_in(conn, conversation_id, scope_of(space, conversation_id), grouped, also)
            return self._conversation(conn, conversation_id)

    def _put_in(
        self,
        conn: sqlite3.Connection,
        conversation_id: str,
        scope: str,
        grouped: bool,
        also: Iterable[str] = (),
    ) -> None:
        """Everybody who is in it through a right, so that a message can already name them."""
        now = utc_now()
        conn.executemany(
            "INSERT OR IGNORE INTO comm_member (conversation, principal, added_by,"
            " added_at, oversees) VALUES (?, ?, ?, ?, 1)",
            [
                (conversation_id, pid, pid, now)
                for pid in dict.fromkeys([*also, *self._by_right(scope, grouped)])
            ],
        )

    def mark(self, who: Principal, conversation_id: str, grouped: bool) -> Conversation:
        """Make a conversation one of its group, with its whole history, or by invitation again:
        then who was in it only through the group is out at once."""
        conversation = self.visible(who, conversation_id)
        if conversation.private:
            raise ConversationError("a private conversation is never one of a group")
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE comm_conversation SET grouped = ? WHERE id = ? AND private = 0",
                (int(grouped), conversation_id),
            )
            if grouped:
                self._put_in(conn, conversation_id, conversation.scope, True)
            return self._conversation(conn, conversation_id)

    def add_member(self, who: Principal, conversation_id: str, ref: object) -> Member:
        """Add a principal to a conversation ``who`` is a member of; it then reads the whole
        history. A private conversation keeps its two members. Who only oversees adds nobody:
        not itself, which would outlive the right, and not others all over the space."""
        conversation = self.visible(who, conversation_id)
        if any(m.oversees and m.principal == who.id for m in conversation.members):
            raise ConversationError("who only oversees a conversation adds no members")
        if conversation.private:
            raise ConversationError("a private conversation keeps its two members")
        with self._store.unit() as conn:
            if muting.is_stopped(conn, who.id):
                raise Stopped
            self._bring_rate(conn, who)
            pid, name, kind = self._member(conn, ref)
            count = conn.execute(
                "SELECT COUNT(*) FROM comm_member WHERE conversation = ? AND oversees = 0",
                (conversation_id,),
            ).fetchone()[0]
            exists = conn.execute(
                "SELECT 1 FROM comm_member WHERE conversation = ? AND principal = ?"
                " AND oversees = 0",
                (conversation_id, pid),
            ).fetchone()
            if exists is None:
                if int(count) >= MAX_MEMBERS:
                    raise ConversationError(f"at most {MAX_MEMBERS} members")
                # Someone who oversaw it is now a member like the others, also without the right.
                conn.execute(
                    "INSERT INTO comm_member (conversation, principal, added_by, added_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (conversation, principal) DO UPDATE SET"
                    " added_by = excluded.added_by, added_at = excluded.added_at, oversees = 0",
                    (conversation_id, pid, who.id, utc_now()),
                )
        return Member(pid, name, kind)

    @staticmethod
    def reads_along(who: Principal, conversation: Conversation) -> bool:
        """Whether ``who`` is only there because it oversees the space."""
        return any(
            m.oversees and not m.by_group and m.principal == who.id for m in conversation.members
        )

    @staticmethod
    def _bring_rate(conn: sqlite3.Connection, who: Principal) -> None:
        """How often ``who`` starts a conversation or invites somebody has the limits of writing:
        it needs no right, and it puts something in front of others."""
        now = datetime.now(UTC)
        for delta, most, when in (
            (timedelta(minutes=1), PER_MINUTE, "invitations this minute"),
            (timedelta(days=1), PER_DAY, "invitations today"),
        ):
            # A new conversation puts all its members in at one moment, and counts once, also when
            # whoever started it left it again.
            since = (now - delta).isoformat(timespec="microseconds")
            count = conn.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT conversation, added_at FROM comm_member"
                " WHERE added_by = ?1 AND oversees = 0 AND added_at > ?2"
                " UNION SELECT conversation, added_at FROM comm_left"
                " WHERE added_by = ?1 AND added_at > ?2"
                " UNION SELECT id, created_at FROM comm_conversation"
                " WHERE created_by = ?1 AND created_at > ?2)",
                (who.id, since),
            ).fetchone()[0]
            if int(count) >= most:
                raise TooMany(when)

    def leave(self, who: Principal, conversation_id: str) -> None:
        """``who`` takes part no longer, and reads it no longer. What still waits for them there is
        answered first, or it would wait for nobody."""
        conversation = self.visible(who, conversation_id)
        # Also who was invited and has such a right: the next look would put them back in.
        if (
            not conversation.private
            and self._through(who, conversation.scope, conversation.grouped) is not None
        ):
            raise ConversationError(
                "who is in a conversation through a right leaves it with that right"
            )
        with self._store.unit() as conn:
            tasks = conn.execute(
                _MESSAGE_SELECT + " WHERE m.kind = 'task' AND m.assignee = ?"
                " AND m.conversation = ? AND m.status IN ('open', 'accepted')",
                (who.id, conversation_id),
            ).fetchall()
            if any(self._holds(who, _message(t)) for t in tasks):
                raise ConversationError(WAITS)
            # The invitation still counts for who sent it, or inviting would have no limit.
            day = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="microseconds")
            conn.execute("DELETE FROM comm_left WHERE added_at <= ?", (day,))
            conn.execute(
                "INSERT INTO comm_left SELECT added_by, conversation, added_at FROM comm_member"
                " WHERE conversation = ? AND principal = ? AND added_at > ?",
                (conversation_id, who.id, day),
            )
            conn.execute(
                "DELETE FROM comm_member WHERE conversation = ? AND principal = ?",
                (conversation_id, who.id),
            )

    def _mentions(
        self, text: str, explicit: Sequence[object], conversation: Conversation
    ) -> list[str]:
        """Member ids named in ``explicit`` (ids or names) or as ``@name`` in the text. A
        mention must reach its reader: naming an active principal who is not a member is
        refused, instead of a message that silently never arrives (as in the hub)."""
        if len(explicit) > MAX_MENTIONS:
            raise ConversationError(f"at most {MAX_MENTIONS} mentions")
        members = {m.principal: m for m in conversation.members}
        by_key: dict[str, str | None] = {}
        for m in conversation.members:
            key = mention_key(m.name)
            by_key[key] = None if key in by_key and by_key[key] != m.principal else m.principal
        found: list[str] = []
        for item in explicit:
            if not isinstance(item, str) or not item:
                raise ConversationError("a mention is a member's id or name")
            pid = item if item in members else by_key.get(mention_key(item))
            if pid is None:
                raise ConversationError(f"{item!r} is not a member of this conversation")
            found.append(pid)
        with self._store.reading() as conn:
            for word in _MENTION.findall(text):
                key = mention_key(word)
                if not key:
                    continue
                if key in by_key:
                    pid = by_key[key]
                    if pid is not None:
                        found.append(pid)
                    continue
                outside = conn.execute(
                    "SELECT name FROM principal WHERE name = ? AND active = 1",
                    (word.rstrip(".").casefold(),),
                ).fetchone()
                if outside is not None:
                    raise ConversationError(
                        f"{outside[0]} is not a member of this conversation; add them first"
                    )
        return list(dict.fromkeys(found))[:MAX_MENTIONS]

    @staticmethod
    def _rate(
        conn: sqlite3.Connection, who: Principal, conversation_id: str, text: str | None
    ) -> None:
        now = datetime.now(UTC)

        def since(delta: timedelta) -> int:
            cutoff = (now - delta).isoformat(timespec="microseconds")
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM comm_message WHERE author = ? AND created_at > ?",
                    (who.id, cutoff),
                ).fetchone()[0]
            )

        if since(timedelta(minutes=1)) >= PER_MINUTE:
            raise TooMany("messages this minute")
        if since(timedelta(days=1)) >= PER_DAY:
            raise TooMany("messages today")
        if text is None:
            return
        recent = [
            str(r[0])
            for r in conn.execute(
                "SELECT body FROM comm_message WHERE author = ? AND conversation = ?"
                " ORDER BY seq DESC LIMIT ?",
                (who.id, conversation_id, DUPLICATE_WINDOW),
            ).fetchall()
        ]
        norm = " ".join(text.split()).casefold()
        if any(" ".join(r.split()).casefold() == norm for r in recent):
            raise Conflict("you sent the same text here recently")
        if who.kind is Kind.AGENT:
            gist = _gist(text)
            if len(gist) >= 8 and any(_gist(r) == gist for r in recent):
                raise Conflict(
                    "you sent nearly the same text here recently; this looks like a loop,"
                    " so it was not posted"
                )

    def post(
        self,
        who: Principal,
        conversation: Conversation,
        text: object,
        *,
        kind: str = "normal",
        reply_to: object = None,
        assignee: object = None,
        mentions: Sequence[object] = (),
        generated: bool = False,
        with_files: bool = False,
        repeats: bool = False,
        told_elsewhere: Sequence[str] = (),
        request_for: Sequence[str] = (),
        answers: tuple[str, Collection[str]] | None = None,
    ) -> Message:
        """A message by ``who``, a member (``conversation`` comes from :meth:`visible`).
        ``generated``: MVD writes it for what ``who`` just did (a decision on a request),
        so the limits on writing and the @names in the text do not count. ``with_files``:
        files go along, so a person may send the same words again. ``repeats``: anybody may, within
        the limits on how much. ``answers``: the request
        this is the answer to, and who waits for that. ``request_for``: who has something
        to do for the request in this message, so it reaches them also when they muted ``who``."""
        body = clean_text(text, "text", MAX_TEXT)
        if kind not in KINDS:
            raise ConversationError("kind is normal, question or task")
        members = {m.principal for m in conversation.members}
        if who.id not in members:
            raise NotFound(conversation.id)
        task_for: str | None = None
        if kind == "task":
            if assignee is None:
                raise ConversationError("a task needs an assignee")
            names = {m.name: m.principal for m in conversation.members}
            ref = assignee.casefold() if isinstance(assignee, str) else ""
            task_for = assignee if assignee in members else names.get(ref)
            if task_for is None:
                raise ConversationError("the assignee is not a member of this conversation")
        elif assignee is not None:
            raise ConversationError("only a task has an assignee")
        mentioned = self._mentions("" if generated else body, mentions, conversation)
        message_id = "m_" + secrets.token_hex(8)
        with self._store.unit() as conn:
            # Somebody can have left since the conversation was read: nothing may wait for them.
            here = {
                str(row[0])
                for row in conn.execute(
                    "SELECT principal FROM comm_member WHERE conversation = ?", (conversation.id,)
                )
            }
            if who.id not in here:
                raise NotFound(conversation.id)
            if {*mentioned, *([task_for] if task_for else []), *request_for} - here:
                raise ConversationError("somebody you name here left this conversation just now")
            members &= here
            if reply_to is not None:
                row = conn.execute(
                    "SELECT conversation FROM comm_message WHERE id = ?", (reply_to,)
                ).fetchone()
                if row is None or str(row[0]) != conversation.id:
                    raise ConversationError("reply_to is not a message in this conversation")
            if not generated:
                if muting.is_stopped(conn, who.id):
                    raise Stopped
                again = repeats or (with_files and who.kind is Kind.PERSON)
                self._rate(conn, who, conversation.id, None if again else body)
            now = utc_now()
            cursor = conn.execute(
                "INSERT INTO comm_message (id, conversation, author, role, kind, body, reply_to,"
                " mentions, assignee, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    conversation.id,
                    who.id,
                    who.role,
                    kind,
                    body,
                    reply_to,
                    json.dumps(mentioned),
                    task_for,
                    "open" if task_for else None,
                    now,
                ),
            )
            seq = int(cursor.lastrowid or 0)
            # Writing means having read what came before.
            conn.execute(
                "UPDATE comm_member SET read_upto = MAX(read_upto, ?)"
                " WHERE conversation = ? AND principal = ?",
                (seq, conversation.id, who.id),
            )
            message = Message(
                seq=seq,
                id=message_id,
                conversation=conversation.id,
                author=who.id,
                author_name=who.name,
                role=who.role,
                kind=kind,
                text=body,
                reply_to=None if reply_to is None else str(reply_to),
                mentions=tuple(mentioned),
                assignee=task_for,
                status="open" if task_for else None,
                created_at=now,
            )
            port = self._port
            quiet = muting.who_muted(conn, who.id) - {task_for, *request_for}
            if port is not None and task_for is not None:
                try:
                    # Joins this transaction. The tasks domain tells the assignee.
                    port.message_posted(who, message_id, conversation.space, task_for)
                except TaskPortError as exc:
                    raise Conflict(str(exc)) from None
            if self._wakes is not None:
                woken = {*mentioned, *([task_for] if task_for and port is None else [])}
                if conversation.private:
                    woken |= members
                # Joins this transaction: the wake is marked only when the message is kept.
                woken.discard(who.id)
                asked, waiting = answers or ("", ())
                self._wakes.wake(woken & set(waiting), "answer", asked)
                self._wakes.wake(woken - set(waiting) - quiet, "message", message_id)
            if self._tell is not None:
                told = {*mentioned, *([task_for] if task_for else [])}
                if conversation.private:
                    told |= members
                told -= set(told_elsewhere)
                if port is not None and task_for is not None:
                    told.discard(task_for)  # by the tasks domain, once
                for principal_id in sorted(told - quiet - {who.id}):
                    self._tell(principal_id, message, conversation.private)
            # Waiters look again; one that comes before the commit waits for the store.
            SIGNAL.notify()
        return message

    def set_task_status(self, who: Principal, message_id: str, status: object) -> Message:
        """Move a task given to ``who`` forward: open to accepted, done or refused; accepted
        to done or refused. Only the assignee does, and only as a member."""
        task = self.message(message_id)
        self.visible(who, task.conversation)
        if task.kind != "task" or task.assignee is None:
            raise ConversationError("this message is not a task")
        if task.assignee != who.id:
            raise NotAssignee("only the assignee sets the status")
        if not self._holds(who, task):
            raise NotAssignee("this task was given to someone else since")
        if status not in ("accepted", "done", "refused"):
            raise ConversationError("status is accepted, done or refused")
        if status not in NEXT_STATUS.get(str(task.status), ()):
            raise Conflict(f"this task is {task.status} already")
        with self._store.unit() as conn:
            changed = conn.execute(
                "UPDATE comm_message SET status = ?, status_at = ? WHERE id = ? AND status = ?",
                (status, utc_now(), message_id, task.status),
            ).rowcount
            if not changed:
                raise Conflict("the task changed meanwhile")
            port = self._port
            if port is not None:
                try:
                    port.message_moved(who, message_id, str(status))
                except TaskPortError as exc:
                    raise Conflict(str(exc)) from None
        return self.message(message_id)

    def mirror_status(self, who: Principal, message_id: str, status: str, task: str) -> None:
        """The task on the board changed: write its status on the message too, so this
        domain's own column always holds the present state."""
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE comm_message SET status = ?, status_at = ?"
                " WHERE id = ? AND kind = 'task' AND status <> ?",
                (status, utc_now(), message_id, status),
            )

    def mark_read(self, who: Principal, conversation_id: str, upto: int | None = None) -> int:
        """Mark a conversation of ``who`` read up to ``upto`` (default: its newest message).
        The mark never moves back. Returns the mark."""
        self.visible(who, conversation_id)
        if upto is not None and (not isinstance(upto, int) or isinstance(upto, bool) or upto < 0):
            raise ConversationError("up_to is a whole number, 0 or more")
        with self._store.transaction() as conn:
            newest = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM comm_message WHERE conversation = ?",
                    (conversation_id,),
                ).fetchone()[0]
            )
            mark = newest if upto is None else min(upto, newest)
            conn.execute(
                "UPDATE comm_member SET read_upto = MAX(read_upto, ?)"
                " WHERE conversation = ? AND principal = ?",
                (mark, conversation_id, who.id),
            )
            return int(
                conn.execute(
                    "SELECT read_upto FROM comm_member WHERE conversation = ? AND principal = ?",
                    (conversation_id, who.id),
                ).fetchone()[0]
            )

    def mark_seen(self, who: Principal, conversations: Iterable[Conversation], upto: int) -> None:
        """Mark everything up to ``upto`` (a seq from the inbox) read in these conversations
        of ``who`` (``hub_mark_seen``)."""
        if not isinstance(upto, int) or isinstance(upto, bool) or upto < 0:
            raise ConversationError("up_to is a whole number, 0 or more")
        ids = [c.id for c in conversations]
        with self._store.transaction() as conn:
            conn.executemany(
                "UPDATE comm_member SET read_upto = MAX(read_upto, MIN(?, COALESCE((SELECT"
                " MAX(seq) FROM comm_message WHERE conversation = ?), 0)))"
                " WHERE conversation = ? AND principal = ?",
                [(upto, cid, cid, who.id) for cid in ids],
            )
