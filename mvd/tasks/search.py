"""What the one search finds in tasks: title, text, note and what a task waits on, on the
boards the caller may read; closed tasks too, however old. ``person`` is the owner or the
one who made the task."""

from __future__ import annotations

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.search import Hit, Question, Source, all_words, snippet
from mvd.tasks.store import board_scope


def tasks_source(core: Core, action: str) -> Source:
    def find(who: Principal, q: Question) -> list[Hit]:
        where, words = all_words(
            q.words, "t.title", "t.text", "t.note", "t.waiting_on", "'T-' || t.number"
        )
        with core.store.reading() as conn:
            named = [str(r[0]) for r in conn.execute("SELECT name FROM task_board")]
        boards = [b for b in named if core.permissions.allowed(who, action, board_scope(b))]
        if not boards:
            return []
        # Fixed text and placeholders only.
        query = (
            "SELECT t.number, t.title, t.text, t.note, t.waiting_on, t.updated_at,"  # noqa: S608
            " CASE WHEN o.task IS NULL THEN p.name ELSE 'MVD' END"
            " FROM task t JOIN principal p ON p.id = t.created_by"
            " LEFT JOIN task_missed o ON o.task = t.number"
            f" WHERE t.board IN ({','.join('?' * len(boards))}) AND {where}"
            " AND (? IS NULL OR t.created_by = ? OR (t.owner_kind = 'principal' AND t.owner = ?))"
            " AND (? IS NULL OR t.updated_at >= ?) AND (? IS NULL OR t.updated_at < ?)"
            " ORDER BY instr(mvd_fold(t.title), ?) > 0 DESC, t.updated_at DESC LIMIT ?"
        )
        limits = (q.person, q.person, q.person, q.since, q.since, q.until, q.until)
        with core.store.reading() as conn:
            rows = conn.execute(
                query, (*boards, *words, *limits, q.words[0].casefold(), q.limit)
            ).fetchall()
        return [
            Hit(
                title=f"T-{r[0]} {r[1]}",
                snippet=snippet("\n".join(str(x) for x in r[2:5] if x), q.words),
                link=f"#/tasks?id=T-{r[0]}",
                ref=f"T-{r[0]}",
                when=str(r[5]),
                who=str(r[6]),
            )
            for r in rows
        ]

    return Source("task", "search.kind.task", action, find, scoped=True)
