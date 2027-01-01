"""What the list of waiting things makes of what it reads (``mvd/ui/static/waiting_model.js``),
in Node."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import test_reception_model

import mvd.ui

MODULE = Path(mvd.ui.__file__).parent / "static" / "waiting_model.js"
pytestmark = test_reception_model.pytestmark
NOW = "Date.parse('2026-01-02T12:00:00Z')"


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setattr(test_reception_model, "MODULE", MODULE)
    return lambda expression: test_reception_model._run(tmp_path, expression)


@pytest.mark.parametrize(
    ("opened", "noted", "waits"),
    [
        ("2026-01-02T11:45:00Z", None, False),  # new: somebody can still pick it up
        ("2026-01-02T11:00:00Z", None, True),
        ("2026-01-01T09:00:00Z", "2026-01-02T09:00:00Z", False),
        ("2025-12-30T09:00:00Z", "2026-01-01T09:00:00Z", True),  # nothing written for a day
    ],
)
def test_a_case_waits_when_nobody_picks_it_up(
    run: Any, opened: str, noted: str | None, waits: bool
) -> None:
    noted_at = "null" if noted is None else f"'{noted}'"
    case = f"{{opened_at: '{opened}', noted_at: {noted_at}}}"
    assert run(f"m.caseWaits({case}, {NOW})") is waits


LISTS = """[
  {source: {id: 'tasks', rank: 1, key: (i) => i.id, at: (i) => i.at}, items: [{id: 1, at: 'a'}]},
  {source: {id: 'asks', rank: 0, key: (i) => i.id, at: (i) => i.at},
   items: [{id: 3, at: 'c'}, {id: 2, at: 'b'}]},
  {source: {id: 'cases', rank: 1, key: (i) => i.id, at: (i) => i.at, waits: (i) => i.mine},
   items: [{id: 4, at: '0', mine: false}, {id: 5, at: '0', mine: true}]},
  {source: {id: 'broken', rank: 0}, items: null},
]"""


def test_one_list_decisions_first_then_the_oldest(run: Any) -> None:
    keys = "{waits: r.waits.map((e) => e.key), running: r.running.map((e) => e.key)}"
    assert run(f"((r) => ({keys}))(m.arrange({LISTS}, 0))") == {
        "waits": ["asks:2", "asks:3", "cases:5", "tasks:1"],
        "running": ["cases:4"],
    }


CHOICES = """[{when: 'tomorrow', until: '2026-01-03T07:00:00+00:00'},
  {when: 'week', until: '2026-01-09T07:00:00+00:00'}]"""


def test_what_was_set_aside_is_away_until_its_time(run: Any) -> None:
    # Each item, and what is marked on it; ``of`` is the item as it was set aside.
    cases = """[
      {item: {id: 'away'}, mark: {away: true, until: '2026-01-03T07:00:00+00:00', choices: []}},
      {item: {id: 'first'}, mark: {away: true, until: '2026-01-02T18:00:00+00:00', choices: []}},
      {item: {id: 'back'}, mark: {away: false, until: '2026-01-02T07:00:00+00:00',
        choices: CHOICES.slice(0, 1)}},
      {item: {id: 'news', text: 'new'}, of: {id: 'news', text: 'old'},
        mark: {away: true, until: '2026-01-09T07:00:00+00:00', choices: []}},
      {item: {id: 'over'}, mark: {away: false, until: '2026-01-02T07:00:00+00:00', choices: []}},
      {item: {id: 'ends', expires_at: '2026-01-04T00:00:00+00:00'}},
      {item: {id: 'due', due: '2026-01-03T00:00:00+00:00'},
        mark: {away: true, until: '2026-01-09T07:00:00+00:00', choices: []}},
      {item: {id: 'other'}},
    ]""".replace("CHOICES", CHOICES)
    got = run(f"""((cases) => {{
      const source = {{id: 'x', rank: 0, key: (i) => i.id, at: () => 'a',
        ends: (i) => i.due || i.expires_at}};
      const items = cases.filter((c) => c.mark).map((c) =>
        ({{item: 'x:' + c.item.id, state: m.stateOf(c.of || c.item), ...c.mark}}));
      const later = {{choices: {CHOICES}, items}};
      const r = m.arrange([{{source, later, items: cases.map((c) => c.item)}}], {NOW});
      return {{aside: r.aside.map((e) => e.item.id), waits: Object.fromEntries(r.waits.map((e) =>
        [e.item.id, [e.later.choices.map((c) => c.when).join(), e.later.over]]))}};
    }})({cases})""")
    assert got == {
        "aside": ["first", "away"],
        "waits": {
            "back": ["tomorrow", False],
            "news": ["tomorrow,week", False],  # it changed since
            "over": ["", True],
            "ends": ["tomorrow", False],  # only what is back before it ends
            "due": ["", True],  # never away past the day it is due
            "other": ["tomorrow,week", False],
        },
    }


def test_days_that_count_down_are_no_news_of_a_case(run: Any) -> None:
    def news(last: str, rest: str = "") -> Any:
        return run(f"m.stateOf(m.caseNews({{id: 'c', {rest} last: {last}}}))")

    was = news("{seq: 1, at: 'a', key: 'k', data: {host: 'h', days: 12}}", "entries: 1,")
    assert was == news("{seq: 2, at: 'b', key: 'k', data: {host: 'h', days: 11}}", "entries: 2,")
    assert was != news("{seq: 2, at: 'b', key: 'other', data: {host: 'h', days: 11}}")
    assert was != news("{seq: 1, at: 'a', key: 'k', data: {host: 'h'}}", "noted_at: 'b',")


def test_a_case_ends_when_what_it_is_about_ends(run: Any) -> None:
    said = (
        "[{ends_at: 'a'}, {not_after: 'b'}, {host: 'h'}].map((data) => m.caseEnds({last: {data}}))"
    )
    assert run(said) == ["a", "b", None]
    assert run("m.caseEnds({last: null})") is None


def test_a_list_that_cannot_be_read_again_hides_nothing_past_its_time(run: Any) -> None:
    items = "['2026-01-02T11:00:00Z', '2026-01-03T07:00:00Z'].map((until) => ({until, away: true}))"
    assert run(f"m.keptLater({{items: {items}}}, {NOW}).items.map((i) => i.away)") == [False, True]
    assert run(f"m.keptLater(null, {NOW})") is None


def test_the_mark_of_an_item_is_one_the_server_takes(run: Any) -> None:
    marks = run("[{a: 1}, {a: 2}, {a: 'é😀'}, {a: 1}].map(m.stateOf)")
    assert all(re.fullmatch(r"[0-9a-f]{16}", mark) for mark in marks)
    assert marks[0] == marks[3]
    assert len(set(marks)) == 3


def test_without_the_list_of_later_everything_waits(run: Any) -> None:
    lists = (
        "[{source: {id: 'x', rank: 0, key: (i) => i.id, at: (i) => i.at}, later: null,"
        " items: [{id: 1, at: 'a'}]}]"
    )
    assert run(f"m.arrange({lists}, 0).waits.map((e) => e.later)") == [None]


def test_only_what_changed_is_drawn_again(run: Any) -> None:
    shown = "new Map([['a', '{\"n\":1}'], ['b', '{\"n\":1}'], ['c', '{\"n\":1}']])"
    now = "[{key: 'a', item: {n: 1}}, {key: 'b', item: {n: 2}}, {key: 'd', item: {n: 1}}]"
    assert run(f"m.changes({shown}, {now})") == {"gone": ["c"], "draw": ["b", "d"]}
