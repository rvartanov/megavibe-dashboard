"""The decision log: short lines about what was done or decided, kept forever.

A line has a kind (``note``, ``change``, ``incident``, ``decision``), the day it happened
(default today), the text, the page it is about, where it comes from (``source``: the
decider's own words and where they said them, a request, an incident) and its author. The
database refuses to change or delete a line. Recording a decision is its own action, so a
role can log its work without recording decisions.

Rewritten from the hub's handbook log; this module holds no permission logic.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from mvd.core.identity import Principal
from mvd.core.storage import Store, utc_now
from mvd.docs.pages import MAX_NOTE, PageError, check_path, clean
from mvd.docs.privacy import findings

LOG_READ = "docs.log.read"
LOG_WRITE = "docs.log.write"
LOG_DECIDE = "docs.log.decide"

KINDS = ("note", "change", "decision", "incident")
MAX_TEXT = 4000
MAX_LIMIT = 200


class LogError(PageError):
    """A log line that cannot be written or read as asked."""


@dataclass(frozen=True)
class Line:
    seq: int
    kind: str
    day: str
    text: str
    page: str | None
    source: str
    author: str
    author_name: str
    created_at: str

    def to_json(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "kind": self.kind,
            "date": self.day,
            "text": self.text,
            "page": self.page,
            "source": self.source,
            "author": self.author,
            "author_name": self.author_name,
            "created_at": self.created_at,
        }


def check_kind(kind: object) -> str:
    if kind not in KINDS:
        raise LogError("kind is one of " + ", ".join(KINDS), code="kind")
    return str(kind)


def action_for(kind: str) -> str:
    """The action a line of this kind needs: a decision has its own."""
    return LOG_DECIDE if check_kind(kind) == "decision" else LOG_WRITE


def check_line(
    kind: object, text: object, page: object = None, source: object = "", day: object = None
) -> tuple[str, str, str | None, str, str]:
    """A line's kind, text, page, source and day, cleaned; refuses private data."""
    kind = check_kind(kind)
    text = clean(text, MAX_TEXT, "text").strip()
    source = clean(source, MAX_NOTE, "source").strip()
    if not text:
        raise LogError("a log line needs text", code="empty")
    page = None if page in (None, "") else check_path(page)
    if day in (None, ""):
        day = utc_now()[:10]
    if not isinstance(day, str) or len(day) != 10:
        raise LogError("date is a day like 2026-12-31", code="date")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise LogError("date is a day like 2026-12-31", code="date") from None
    found = findings(text) + findings(source)
    if found:
        raise LogError(
            "the text seems to hold "
            + ", ".join(sorted(set(found)))
            + "; write a placeholder like {{name}} instead",
            code="private",
        )
    return kind, text, page, source, day


_SELECT = """SELECT l.seq, l.kind, l.day, l.text, l.page, l.source, l.author, p.name,
        l.created_at
    FROM docs_log l JOIN principal p ON p.id = l.author"""


def _line(row: sqlite3.Row | tuple[object, ...]) -> Line:
    return Line(
        seq=int(str(row[0])),
        kind=str(row[1]),
        day=str(row[2]),
        text=str(row[3]),
        page=None if row[4] is None else str(row[4]),
        source=str(row[5]),
        author=str(row[6]),
        author_name=str(row[7]),
        created_at=str(row[8]),
    )


class Log:
    """The decision log in the core store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def add(
        self,
        who: Principal,
        kind: str,
        text: str,
        *,
        page: str | None = None,
        source: str = "",
        day: str | None = None,
    ) -> Line:
        kind, text, page, source, day = check_line(kind, text, page, source, day)
        with self._store.unit() as conn:
            cur = conn.execute(
                "INSERT INTO docs_log (kind, day, text, page, source, author, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, day, text, page, source, who.id, who.actor[:900], utc_now()),
            )
            seq = int(cur.lastrowid or 0)
        return self.lines(before=seq + 1, limit=1)[0]

    def lines(
        self,
        *,
        author: str | None = None,
        kind: str | None = None,
        page: str | None = None,
        before: int = 0,
        limit: int = 50,
    ) -> list[Line]:
        """Newest first; ``author`` is a principal id or name, ``before`` pages back."""
        if kind is not None:
            check_kind(kind)
        if page is not None:
            check_path(page)
        who: str | None = None
        if author:
            with self._store.reading() as conn:
                row = conn.execute(
                    "SELECT id FROM principal WHERE id = ? UNION ALL"
                    " SELECT id FROM principal WHERE name = ? LIMIT 1",
                    (author, author),
                ).fetchone()
            if row is None:
                return []
            who = str(row[0])
        with self._store.reading() as conn:
            rows = conn.execute(
                _SELECT + " WHERE (?1 IS NULL OR l.author = ?1) AND (?2 IS NULL OR l.kind = ?2)"
                " AND (?3 IS NULL OR l.page = ?3) AND (?4 = 0 OR l.seq < ?4)"
                " ORDER BY l.seq DESC LIMIT ?5",
                (who, kind, page, max(0, before), max(1, min(limit, MAX_LIMIT))),
            ).fetchall()
        return [_line(r) for r in rows]

    def for_export(self, recent: int = 500) -> list[Line]:
        """Every decision and the last ``recent`` lines, newest first (the daily copy)."""
        # Fixed text only; no caller input in the query.
        query = (
            _SELECT  # noqa: S608
            + " WHERE l.kind = 'decision'"
            " OR l.seq > (SELECT coalesce(max(seq), 0) - ? FROM docs_log) ORDER BY l.seq DESC"
        )
        with self._store.reading() as conn:
            rows = conn.execute(query, (max(0, recent),)).fetchall()
        return [_line(r) for r in rows]
