"""Messages that were not read in time (ADR 0023 decision 6): in a conversation where a person
turned this on, a message that names a member and that they did not read after so many hours
becomes a task for them. No AI takes part: this looks at who was named and what was read.

It hands on and reports, and never does anything that a message says. The task and the case hold
no word of it. Who reads no board gets no task: then it is a case, for who follows cases. A missed
message that holds a key or a token is a case of its own, as somebody has to replace that key."""

from __future__ import annotations

import functools
import hashlib
import logging
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from mvd.core.context import Core
from mvd.core.i18n import DEFAULT_LANGUAGE, translate
from mvd.core.language import language_of
from mvd.core.secret_text import holds_secret
from mvd.core.storage import Store, utc_now
from mvd.core.taskport import TaskPortError

log = logging.getLogger(__name__)

HOURS: Final = (4, 24, 72)
ACTOR: Final = "concierge:missed"
ACTION: Final = "communication.message.missed"
Present = Callable[[str], Collection[str]]

MOST: Final = 200  # messages in one round; the rest is for the next

TABLES: Final = (
    # Only what was written after it was turned on counts.
    """CREATE TABLE comm_watch (
        conversation TEXT PRIMARY KEY REFERENCES comm_conversation(id),
        hours        INTEGER NOT NULL,
        after        INTEGER NOT NULL,
        set_by       TEXT NOT NULL,
        set_at       TEXT NOT NULL
    ) STRICT""",
    # ``task``: empty when it is in a case instead.
    """CREATE TABLE comm_missed (
        message   TEXT NOT NULL REFERENCES comm_message(id),
        principal TEXT NOT NULL REFERENCES principal(id),
        task      TEXT,
        at        TEXT NOT NULL,
        ended_at  TEXT,
        PRIMARY KEY (message, principal)
    ) STRICT""",
    "CREATE INDEX comm_missed_open ON comm_missed (principal) WHERE ended_at IS NULL",
)


def hours_of(store: Store, conversation: str) -> int | None:
    with store.reading() as conn:
        row = conn.execute(
            "SELECT hours FROM comm_watch WHERE conversation = ?", (conversation,)
        ).fetchone()
    return None if row is None else int(row[0])


def watch(store: Store, conversation: str, hours: int | None, by: str) -> None:
    """Turn it on, with another number of hours, or off (None)."""
    with store.unit() as conn:
        if hours is None:
            conn.execute("DELETE FROM comm_watch WHERE conversation = ?", (conversation,))
            return
        conn.execute(
            "INSERT INTO comm_watch (conversation, hours, after, set_by, set_at)"
            " VALUES (?1, ?2, (SELECT COALESCE(MAX(seq), 0) FROM comm_message), ?3, ?4)"
            " ON CONFLICT (conversation) DO UPDATE SET hours = ?2, set_by = ?3, set_at = ?4",
            (conversation, hours, by, utc_now()),
        )


def look(core: Core, present: Present, now: datetime | None = None) -> int:
    """One round: hand on what was missed, and end what was read since. How many were new.
    ``present``: who is in a conversation right now, also through a right that can end."""
    present = functools.cache(present)
    end_read(core, present)
    done = 0
    for one in _due(core.store, now or datetime.now(UTC)):
        try:
            with core.store.unit():
                done += _hand_on(core, one, one["receiver"] in present(one["conversation"]))
        except Exception:  # one message never keeps the others from their reader
            log.exception("handing on a missed message failed")
    _tell_cases(core)
    return done


def _due(store: Store, now: datetime) -> list[dict[str, Any]]:
    """Everything is left out here and not afterwards: what is passed over every round would
    else fill the round, and nothing behind it would ever get its turn."""
    with store.reading() as conn:
        rows = conn.execute(
            # In this order, so that only what somebody did not read is looked at.
            "SELECT m.id, c.id, c.space, m.body, b.principal"
            " FROM comm_watch w CROSS JOIN comm_conversation c ON c.id = w.conversation"
            " CROSS JOIN comm_member b ON b.conversation = c.id"
            " CROSS JOIN principal p ON p.id = b.principal AND p.active = 1"
            " CROSS JOIN comm_message m ON m.conversation = c.id"
            " AND m.seq > MAX(w.after, b.read_upto)"
            # HOURS, in its order.
            " WHERE m.created_at <= CASE w.hours WHEN 4 THEN ? WHEN 24 THEN ? WHEN 72 THEN ? END"
            " AND EXISTS (SELECT 1 FROM json_each(m.mentions) n WHERE n.value = b.principal)"
            " AND m.author <> b.principal AND m.assignee IS NOT b.principal"
            # A request waits for its answer on a list of its own.
            " AND NOT EXISTS (SELECT 1 FROM comm_request r WHERE r.message = m.id)"
            " AND NOT EXISTS (SELECT 1 FROM comm_missed d WHERE d.message = m.id"
            " AND d.principal = b.principal)"
            " AND NOT EXISTS (SELECT 1 FROM comm_stopped s WHERE s.sender = m.author)"
            " AND NOT EXISTS (SELECT 1 FROM comm_mute q WHERE q.who = b.principal"
            " AND q.sender = m.author)"
            " ORDER BY m.seq LIMIT ?",
            (*((now - timedelta(hours=h)).isoformat(timespec="microseconds") for h in HOURS), MOST),
        ).fetchall()
    names = ("message", "conversation", "space", "body", "receiver")
    return [dict(zip(names, map(str, r), strict=True)) for r in rows]


def _hand_on(core: Core, one: dict[str, Any], here: bool) -> bool:
    receiver, port = core.identities.get(one["receiver"]), core.tasks.port
    with core.store.unit() as conn:
        known = conn.execute(
            "SELECT 1 FROM comm_missed WHERE message = ? AND principal = ?",
            (one["message"], one["receiver"]),
        ).fetchone()
        if known is not None or receiver is None:
            return False  # another process was first
        task = None
        if here and port is not None:
            # One task at a time for somebody in a conversation, however much they missed there.
            rows = conn.execute(
                "SELECT DISTINCT d.task FROM comm_missed d JOIN comm_message m ON m.id = d.message"
                " WHERE d.principal = ? AND m.conversation = ? AND d.ended_at IS NULL"
                " AND d.task IS NOT NULL",
                (receiver.id, one["conversation"]),
            ).fetchall()
            task = next((str(r[0]) for r in rows if port.missed_waits(receiver, str(r[0]))), None)
            if task is None:
                lang = language_of(core.store, receiver) or DEFAULT_LANGUAGE
                text = translate("communication.missed.task", lang)
                try:
                    task = port.message_missed(one["message"], one["space"], receiver, text)
                except TaskPortError as exc:
                    log.warning("no task for a missed message: %s", exc)
        # Who is in it no more has nothing to read there: over at once.
        now = utc_now()
        conn.execute(
            "INSERT INTO comm_missed (message, principal, task, at, ended_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (one["message"], receiver.id, task, now, None if here else now),
        )
        if not here:
            return False
        secret = holds_secret(one["body"])
        said = f"message={one['message']} for={receiver.id} task={task or '-'}"
        core.audit.append(ACTOR, ACTION, said + (" secret" if secret else ""), "ok")
        if secret:
            core.events.publish(
                "communication.message.secret",
                ACTOR,
                {"conversation": one["conversation"], "message": one["message"]},
            )
    return True


def end_read(core: Core, present: Present) -> None:
    """Who read it, left, or was removed has nothing to do with it any more."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT d.message, d.principal, d.task, m.conversation,"
            " COALESCE(b.read_upto >= m.seq, 0)"
            " FROM comm_missed d JOIN comm_message m ON m.id = d.message"
            " LEFT JOIN comm_member b ON b.conversation = m.conversation"
            " AND b.principal = d.principal WHERE d.ended_at IS NULL"
        ).fetchall()
    if not rows:
        return
    present = functools.cache(present)
    still = {(r[1], r[2]) for r in rows if not r[4] and r[1] in present(str(r[3]))}
    for message, principal, task, conversation, read in rows:
        if not read and principal in present(str(conversation)):
            continue
        try:
            with core.store.unit() as conn:
                conn.execute(
                    "UPDATE comm_missed SET ended_at = ? WHERE message = ? AND principal = ?",
                    (utc_now(), message, principal),
                )
                who, port = core.identities.get(str(principal)), core.tasks.port
                last = task is not None and (principal, task) not in still
                if last and who is not None and port is not None:
                    port.missed_settled(who, str(task), read=bool(read))
        except Exception:  # a task that cannot change now: the next round tries again
            log.exception("ending a missed message failed")


def _tell_cases(core: Core) -> None:
    """Every round all of them, so a case that was missed still comes, and one that is over ends."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT m.conversation, p.name, p.id, MIN(m.seq) FROM comm_missed d"
            " JOIN comm_message m ON m.id = d.message JOIN principal p ON p.id = d.principal"
            " WHERE d.ended_at IS NULL AND d.task IS NULL GROUP BY m.conversation, p.id"
            " ORDER BY m.conversation, p.name"
        ).fetchall()
    found: dict[str, list[tuple[str, str, int]]] = {}
    for conversation, name, pid, first in rows:
        found.setdefault(str(conversation), []).append((str(name), str(pid), int(first)))
    for conversation, people in found.items():
        # Since when for each: who reads it and misses something later is news again.
        since = hashlib.sha256(repr([p[1:] for p in people]).encode()).hexdigest()[:16]
        names = ", ".join(p[0] for p in people)
        data = {"conversation": conversation, "names": names, "since": since}
        core.events.publish(ACTION, ACTOR, data)
    core.events.publish("communication.missed.checked", ACTOR, {"open": sorted(found)})
