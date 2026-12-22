"""The search port in core (#155), with made-up sources: whom it asks, what it passes on and
what a fault in one domain does. What each domain finds is in ``test_search.py``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mvd.app import build_core
from mvd.core import search
from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.web import DOMAIN as CORE

OPEN = "alpha.note.read"
OBJECT = "alpha.box.read"
ASKED: list[search.Question] = []


def _notes(_: Principal, question: search.Question) -> list[search.Hit]:
    ASKED.append(question)
    return [search.Hit(f"Note {n}", "", "#/alpha", str(n), "2026-01-01") for n in range(3)]


def _broken(_: Principal, __: search.Question) -> list[search.Hit]:
    raise RuntimeError("synthetic fault")


ALPHA = Domain(
    "alpha",
    "domain.docs",
    "box",
    actions=(
        Action(OPEN, Risk.READ, "action.docs.page.read"),
        Action(OBJECT, Risk.READ, "action.docs.page.read"),
    ),
    search=lambda core: [
        search.Source("note", "search.note", OPEN, _notes),
        search.Source("box", "search.box", OBJECT, _broken, scoped=True),
    ],
)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    ASKED.clear()
    built = build_core(tmp_path / "data", domains=(CORE, ALPHA))
    yield built
    built.store.close()


def _reader(core: Core, name: str, *grants: tuple[str, str | None]) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    for action, scope in grants:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action, scope=scope)
    return who


def test_only_a_source_the_caller_may_read_is_asked_and_named(core: Core) -> None:
    nobody = _reader(core, "nobody")
    assert search.ask(core, nobody, "walnut") == {"kinds": [], "results": [], "failed": []}
    # A right on one object is not a right on everything; a scoped source checks it itself.
    one = _reader(core, "one", (OPEN, "note:1"), (OBJECT, "box:1"))
    assert [k["kind"] for k in search.ask(core, one, "walnut")["kinds"]] == ["box"]
    assert ASKED == []


def test_a_fault_in_one_source_hides_nothing_else(core: Core) -> None:
    who = _reader(core, "reader", (OPEN, None), (OBJECT, None))
    answer = search.ask(core, who, "walnut", limit=2)
    assert [(g["kind"], len(g["hits"]), g["more"]) for g in answer["results"]] == [
        ("note", 2, True)
    ]
    assert answer["failed"] == ["box"]


def test_days_are_days_in_the_time_zone_of_the_server(core: Core) -> None:
    who = _reader(core, "reader", (OPEN, None))
    search.ask(core, who, "walnut", first="2026-07-01", last="2026-07-01", person="me")
    asked = ASKED[0]
    assert (asked.since, asked.until, asked.person) == (
        "2026-06-30T22:00:00.000000+00:00",
        "2026-07-01T22:00:00.000000+00:00",
        who.id,
    )


def test_what_cannot_be_searched_is_refused(core: Core) -> None:
    who = _reader(core, "reader", (OPEN, None))
    asked: tuple[tuple[str, dict[str, Any]], ...] = (
        ("", {}),
        ("%", {}),
        ("x" * 201, {}),
        ("a", {"first": "soon"}),
        ("a", {"last": "9999-12-31"}),
        ("a", {"kind": "box"}),
    )
    for text, more in asked:
        with pytest.raises(search.SearchError):
            search.ask(core, who, text, **more)


def test_text_is_folded_and_cut_around_the_word(core: Core) -> None:
    where, words = search.all_words(("ÉÉN", "a_b"), "x")
    with core.store.reading() as conn:
        query = f"SELECT count(*) FROM (SELECT ? AS x) WHERE {where}"
        assert conn.execute(query, ("één a_b", *words)).fetchone()[0] == 1
        assert conn.execute(query, ("één acb", *words)).fetchone()[0] == 0
    cut = search.snippet("x" * 200 + " walnut " + "y" * 400, ("walnut",))
    assert cut.startswith("… x")
    assert " walnut " in cut
    assert cut.endswith("y …")
