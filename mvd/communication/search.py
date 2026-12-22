"""What the one search finds in conversations: the messages and titles of the conversations
the caller is a member of and has a reading grant for, nothing of any other."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from mvd.communication.conversations import READ, Conversation
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.search import Hit, Question, Source, all_words, snippet


def conversations_source(
    core: Core, readable: Callable[[Principal], Sequence[Conversation]]
) -> Source:
    def find(who: Principal, q: Question) -> list[Hit]:
        mine = {c.id: c for c in readable(who)}
        if not mine:
            return []
        found = [
            Hit(c.title, "", f"#/conversations?c={c.id}", c.id, c.created_at)
            for c in mine.values()
            if all(w.casefold() in c.title.casefold() for w in q.words)
            and q.person in (None, c.created_by)
            and (q.since is None or c.created_at >= q.since)
            and (q.until is None or c.created_at < q.until)
        ]
        where, words = all_words(q.words, "m.body")
        # Fixed text and placeholders only.
        query = (
            "SELECT m.seq, m.id, m.conversation, m.body, m.created_at, p.name"  # noqa: S608
            " FROM comm_message m JOIN principal p ON p.id = m.author"
            f" WHERE m.conversation IN ({','.join('?' * len(mine))}) AND {where}"
            " AND (? IS NULL OR m.author = ?) AND (? IS NULL OR m.created_at >= ?)"
            " AND (? IS NULL OR m.created_at < ?) ORDER BY m.seq DESC LIMIT ?"
        )
        limits = (q.person, q.person, q.since, q.since, q.until, q.until)
        with core.store.reading() as conn:
            rows = conn.execute(query, (*mine, *words, *limits, q.limit)).fetchall()
        found += [
            Hit(
                title=mine[str(r[2])].title,
                snippet=snippet(str(r[3]), q.words),
                # The page opens on the messages up to and with this one.
                link=f"#/conversations?c={r[2]}&before={int(r[0]) + 1}",
                ref=f"{r[2]}/{r[1]}",
                when=str(r[4]),
                who=str(r[5]),
            )
            for r in rows
        ]
        return found[: q.limit]

    return Source("conversation", "search.kind.conversation", READ, find, scoped=True)
