"""Messages that were not read in time (ADR 0023 decision 6): in a conversation where a person
turned this on, a message that names a member and that they did not read after so many hours
becomes a task for them. No AI takes part: this looks at who was named and what was read.

It hands on and reports, and never does anything that a message says. The task and the case hold
no word of it. Who reads no board gets no task: then it is a case, for who follows cases. A missed
message that holds a key or a token is a case of its own, as somebody has to replace that key."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from mvd.communication import muting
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


def look(core: Core, now: datetime | None = None) -> int:
    """One round: hand on what was missed, and end what was read since. How many were new."""
    _end_read(core)
    found = _due(core.store, now or datetime.now(UTC))
    done = 0
    for one in found:
        try:
            with core.store.unit():
                done += _hand_on(core, one)
        except Exception:  # one message never keeps the others from their reader
            log.exception("handing on a missed message failed")
    _tell_cases(core)
    return done


def _due(store: Store, now: datetime) -> list[dict[str, Any]]:
    with store.reading() as conn:
        rows = conn.execute(
            "SELECT m.id, m.conversation, c.space, m.author, m.body, b.principal, m.created_at,"
            " w.hours FROM comm_watch w JOIN comm_conversation c ON c.id = w.conversation"
            " JOIN comm_message m ON m.conversation = c.id AND m.seq > w.after"
            " JOIN json_each(m.mentions) n"
            " JOIN comm_member b ON b.conversation = c.id AND b.principal = n.value"
            " AND b.read_upto < m.seq JOIN principal p ON p.id = b.principal AND p.active = 1"
            " WHERE b.principal <> m.author AND m.assignee IS NOT b.principal AND m.created_at < ?"
            # A request waits for its answer on a list of its own.
            " AND NOT EXISTS (SELECT 1 FROM comm_request r WHERE r.message = m.id)"
            " AND NOT EXISTS (SELECT 1 FROM comm_missed d WHERE d.message = m.id"
            " AND d.principal = b.principal)"
            " AND NOT EXISTS (SELECT 1 FROM comm_stopped s WHERE s.sender = m.author)"
            " ORDER BY m.seq LIMIT ?",
            ((now - timedelta(hours=min(HOURS))).isoformat(timespec="seconds"), MOST * 10),
        ).fetchall()
        quiet = {str(r[5]): muting.muted_by(conn, str(r[5])) for r in rows}
    names = ("message", "conversation", "space", "author", "body", "receiver")
    return [
        dict(zip(names, map(str, r[:6]), strict=True))
        for r in rows
        if datetime.fromisoformat(str(r[6])) <= now - timedelta(hours=int(r[7]))
        and not quiet[str(r[5])].quiets(str(r[3]), str(r[0]))
    ][:MOST]


def _hand_on(core: Core, one: dict[str, Any]) -> bool:
    store = core.store
    sender, receiver = (core.identities.get(one[k]) for k in ("author", "receiver"))
    if sender is None or receiver is None or not receiver.active:
        return False
    with store.unit() as conn:
        # One task at a time for somebody in a conversation, however much they missed there.
        row = conn.execute(
            "SELECT d.task FROM comm_missed d JOIN comm_message m ON m.id = d.message"
            " WHERE d.principal = ? AND m.conversation = ? AND d.ended_at IS NULL"
            " ORDER BY d.task IS NULL LIMIT 1",
            (receiver.id, one["conversation"]),
        ).fetchone()
        task = None if row is None else row[0]
        if row is None and core.tasks.port is not None:
            text = translate(
                "communication.missed.task", language_of(store, receiver) or DEFAULT_LANGUAGE
            )
            try:
                task = core.tasks.port.message_missed(
                    sender, one["message"], one["space"], receiver.id, text
                )
            except TaskPortError as exc:  # such as a full board
                log.warning("no task for a missed message: %s", exc)
        kept = conn.execute(
            "INSERT OR IGNORE INTO comm_missed (message, principal, task, at) VALUES (?, ?, ?, ?)",
            (one["message"], receiver.id, task, utc_now()),
        ).rowcount
        secret = bool(kept) and holds_secret(one["body"])
        if kept:
            core.audit.append(
                ACTOR,
                ACTION,
                f"message={one['message']} for={receiver.id} task={task or '-'}"
                + (" secret" if secret else ""),
                "ok",
            )
        if secret:
            core.events.publish(
                "communication.message.secret", ACTOR, {"conversation": one["conversation"]}
            )
    return bool(kept)


def _end_read(core: Core) -> None:
    """Who read it, left, or was removed has nothing to do with it any more."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT d.message, d.principal, d.task, COALESCE(b.read_upto >= m.seq, 1)"
            " FROM comm_missed d JOIN comm_message m ON m.id = d.message"
            " LEFT JOIN comm_member b ON b.conversation = m.conversation"
            " AND b.principal = d.principal WHERE d.ended_at IS NULL"
        ).fetchall()
    still = {(str(r[1]), r[2]) for r in rows if not r[3]}
    for message, principal, task, over in rows:
        if not over:
            continue
        try:
            with core.store.unit() as conn:
                conn.execute(
                    "UPDATE comm_missed SET ended_at = ? WHERE message = ? AND principal = ?",
                    (utc_now(), message, principal),
                )
                who, port = core.identities.get(str(principal)), core.tasks.port
                last = (str(principal), task) not in still
                if last and task is not None and who is not None and port is not None:
                    port.missed_settled(who, str(task))
        except Exception:  # a task that cannot change now: the next round tries again
            log.exception("ending a missed message failed")


def _tell_cases(core: Core) -> None:
    """Every round all of them, so a case that was missed still comes, and one that is over ends."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT m.conversation, json_group_array(DISTINCT p.name) FROM comm_missed d"
            " JOIN comm_message m ON m.id = d.message JOIN principal p ON p.id = d.principal"
            " WHERE d.ended_at IS NULL AND d.task IS NULL GROUP BY m.conversation"
        ).fetchall()
    for conversation, names in rows:
        core.events.publish(
            ACTION,
            ACTOR,
            {"conversation": str(conversation), "names": ", ".join(sorted(json.loads(names)))},
        )
    core.events.publish(
        "communication.missed.checked", ACTOR, {"open": sorted(str(r[0]) for r in rows)}
    )
