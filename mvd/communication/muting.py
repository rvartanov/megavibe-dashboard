"""Whom somebody does not want to hear from, and who may not write for now (ADR 0028 decision 14).

**Muting** is for oneself: messages of that sender still stand in the conversation, but give no
notice, wake nobody and are not in what waits for you. A task or a request keeps coming: each
needs a right of its own. **Stopping** is for everyone, by whoever may pause an account: the
sender starts no conversation, writes nothing in one and adds nobody, and still reads."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from mvd.core.storage import Store, utc_now

TABLES: Final = (
    """CREATE TABLE comm_mute (
        who    TEXT NOT NULL REFERENCES principal(id),
        sender TEXT NOT NULL REFERENCES principal(id),
        at     TEXT NOT NULL,
        PRIMARY KEY (who, sender),
        CHECK (who <> sender)
    ) STRICT""",
    "CREATE INDEX comm_mute_by_sender ON comm_mute (sender)",
    """CREATE TABLE comm_stopped (
        sender TEXT PRIMARY KEY REFERENCES principal(id),
        by     TEXT NOT NULL,
        at     TEXT NOT NULL
    ) STRICT""",
)


@dataclass(frozen=True)
class Muted:
    """The senders somebody muted, and the messages of theirs that come through all the same:
    each carries a request this person answers, or work a standing permission gave them."""

    senders: frozenset[str] = frozenset()
    requests: frozenset[str] = frozenset()

    def quiets(self, sender: str, message: str) -> bool:
        return sender in self.senders and message not in self.requests


def muted_by(conn: sqlite3.Connection, who: str) -> Muted:
    rows = conn.execute("SELECT sender FROM comm_mute WHERE who = ?", (who,)).fetchall()
    if not rows:
        return Muted()
    asked = conn.execute(
        "SELECT r.message FROM comm_request r JOIN comm_mute m ON m.sender = r.asker"
        " WHERE m.who = ?1 AND (r.person = ?1 OR (r.worker = ?1 AND r.rule IS NOT NULL))",
        (who,),
    ).fetchall()
    return Muted(frozenset(str(r[0]) for r in rows), frozenset(str(r[0]) for r in asked))


def who_muted(conn: sqlite3.Connection, sender: str) -> set[str]:
    rows = conn.execute("SELECT who FROM comm_mute WHERE sender = ?", (sender,)).fetchall()
    return {str(r[0]) for r in rows}


def is_stopped(conn: sqlite3.Connection, sender: str) -> bool:
    row = conn.execute("SELECT 1 FROM comm_stopped WHERE sender = ?", (sender,)).fetchone()
    return row is not None


def mute(store: Store, who: str, sender: str, on: bool) -> None:
    with store.unit() as conn:
        if on:
            conn.execute(
                "INSERT OR IGNORE INTO comm_mute (who, sender, at) VALUES (?, ?, ?)",
                (who, sender, utc_now()),
            )
        else:
            conn.execute("DELETE FROM comm_mute WHERE who = ? AND sender = ?", (who, sender))


def stop(store: Store, sender: str, on: bool, by: str) -> None:
    with store.unit() as conn:
        if on:
            conn.execute(
                "INSERT OR IGNORE INTO comm_stopped (sender, by, at) VALUES (?, ?, ?)",
                (sender, by, utc_now()),
            )
        else:
            conn.execute("DELETE FROM comm_stopped WHERE sender = ?", (sender,))


def lists(store: Store, who: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """``(muted by who, stopped for everyone)``, each with id and name."""
    with store.reading() as conn:
        muted = conn.execute(
            "SELECT p.id, p.name FROM comm_mute m JOIN principal p ON p.id = m.sender"
            " WHERE m.who = ? ORDER BY p.name",
            (who,),
        ).fetchall()
        stopped = conn.execute(
            "SELECT p.id, p.name FROM comm_stopped s JOIN principal p ON p.id = s.sender"
            " ORDER BY p.name"
        ).fetchall()
    first, second = ([{"id": str(r[0]), "name": str(r[1])} for r in x] for x in (muted, stopped))
    return first, second
