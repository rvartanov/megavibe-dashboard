"""What the list of waiting things makes of what it reads (``mvd/ui/static/waiting_model.js``),
in Node."""

from __future__ import annotations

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


def test_only_what_changed_is_drawn_again(run: Any) -> None:
    shown = "new Map([['a', '{\"n\":1}'], ['b', '{\"n\":1}'], ['c', '{\"n\":1}']])"
    now = "[{key: 'a', item: {n: 1}}, {key: 'b', item: {n: 2}}, {key: 'd', item: {n: 1}}]"
    assert run(f"m.changes({shown}, {now})") == {"gone": ["c"], "draw": ["b", "d"]}
