"""What the one search finds in the wiki: pages, register entries and the decision log.

The current version of a page and of an entry only; values and older versions are left out.
Reading the wiki is not scoped, so core checks the read action before it asks."""

from __future__ import annotations

from collections.abc import Iterator

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.search import Hit, Question, Source, all_words, snippet
from mvd.docs.log import LOG_READ
from mvd.docs.pages import PAGE_READ
from mvd.docs.registers import REGISTER_READ, Registers

_RANGE = " AND (? IS NULL OR {who} = ?) AND (? IS NULL OR {at} >= ?) AND (? IS NULL OR {at} < ?)"


def _range(who: str, at: str) -> str:
    return _RANGE.format(who=who, at=at)


def _limits(q: Question) -> tuple[str | None, ...]:
    return (q.person, q.person, q.since, q.since, q.until, q.until)


def sources(core: Core) -> list[Source]:
    store = core.store
    registers = Registers(store)

    def pages(who: Principal, q: Question) -> list[Hit]:
        where, words = all_words(q.words, "v.title", "v.body", "d.path")
        # Fixed text only; every word is a parameter.
        query = (
            "SELECT d.path, v.title, v.body, v.created_at, p.name FROM docs_page d"  # noqa: S608
            " JOIN docs_version v ON v.path = d.path AND v.version = d.version"
            " JOIN principal p ON p.id = v.author"
            f" WHERE {where}{_range('v.author', 'v.created_at')}"
            " ORDER BY instr(mvd_fold(v.title), ?) > 0 DESC, v.created_at DESC, d.path LIMIT ?"
        )
        with store.reading() as conn:
            rows = conn.execute(
                query, (*words, *_limits(q), q.words[0].casefold(), q.limit)
            ).fetchall()
        return [
            Hit(
                title=str(r[1]),
                snippet=snippet(str(r[2]), q.words),
                link=f"#/docs?page={r[0]}",
                ref=str(r[0]),
                when=str(r[3]),
                who=str(r[4]),
            )
            for r in rows
        ]

    def entries(who: Principal, q: Question) -> list[Hit]:
        # In Python, on the values only: the stored text also holds the field names, and a
        # principal by its id. Registers are small lists.
        # The register itself shows only that id, so a name needs the right to read names;
        # without it such a field is left out.
        may_name = core.permissions.allowed(who, "core.principal.read")
        names = {p.id: p.name for p in core.identities.all(removed=True)} if may_name else {}
        words = [w.casefold() for w in q.words]
        found: list[Hit] = []
        for register in registers.registers():
            name = str(register["name"])
            fields = registers.register(name).fields
            kinds = {str(f["name"]): str(f.get("of") or f["type"]) for f in fields}

            def texts(data: dict[str, object], kinds: dict[str, str] = kinds) -> Iterator[str]:
                for field, value in data.items():
                    kind = kinds.get(field, "text")
                    for one in value if isinstance(value, list) else [value]:
                        text = names.get(str(one), "") if kind == "participant" else str(one or "")
                        if kind == "date":  # as every page shows it: dd-mm-yyyy
                            text = "-".join(reversed(text.split("-")))
                        if text:
                            yield text

            for entry in registers.entries(name):
                if q.person is not None and entry.author != q.person:
                    continue
                if (q.since and entry.created_at < q.since) or (
                    q.until and entry.created_at >= q.until
                ):
                    continue
                text = " · ".join(texts(entry.data))
                whole = f"{entry.key} {register['title']} {text}".casefold()
                if all(w in whole for w in words):
                    found.append(
                        Hit(
                            title=f"{register['title']}: {entry.key}",
                            snippet=snippet(text, q.words),
                            link=f"#/docs?view=register&name={name}",
                            ref=f"{name}/{entry.key}",
                            when=entry.created_at,
                            who=entry.author_name,
                        )
                    )
        found.sort(key=lambda h: h.when, reverse=True)
        return found[: q.limit]

    def log(who: Principal, q: Question) -> list[Hit]:
        where, words = all_words(q.words, "l.text", "l.source", "l.page")
        # The day a line is about, not when it was written down. Fixed text only.
        query = (
            "SELECT l.seq, l.kind, l.day, l.text, p.name FROM docs_log l"  # noqa: S608
            f" JOIN principal p ON p.id = l.author WHERE {where}"
            " AND (? IS NULL OR l.author = ?) AND (? IS NULL OR l.day >= ?)"
            " AND (? IS NULL OR l.day <= ?) ORDER BY l.day DESC, l.seq DESC LIMIT ?"
        )
        limits = (q.person, q.person, q.first, q.first, q.last, q.last)
        with store.reading() as conn:
            rows = conn.execute(query, (*words, *limits, q.limit)).fetchall()
        return [
            Hit(
                title=snippet(str(r[3]), ())[:120],
                snippet=snippet(str(r[3]), q.words),
                link=f"#/docs?view=log&before={int(r[0]) + 1}",
                ref=f"log/{r[0]}",
                when=str(r[2]),
                who=str(r[4]),
            )
            for r in rows
        ]

    return [
        Source("page", "search.kind.page", PAGE_READ, pages),
        Source("register", "search.kind.register", REGISTER_READ, entries),
        Source("log", "search.kind.log", LOG_READ, log),
    ]
