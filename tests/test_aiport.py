"""The one form in which functions and AI providers speak (ADR 0029)."""

from __future__ import annotations

from typing import Any

import pytest

from mvd.core.aiport import Answer, renumber
from mvd.core.settings import Kind, Setting, SettingError


def _round(*names: str) -> list[dict[str, Any]]:
    calls = [{"type": "tool_use", "id": "x:0", "name": n, "input": {}} for n in names]
    results = [{"type": "tool_result", "tool_use_id": "x:0", "content": n} for n in names]
    return [{"role": "assistant", "content": calls}, {"role": "user", "content": results}]


def test_each_call_gets_a_number_of_its_own_for_another_model() -> None:
    messages = [{"role": "user", "content": "hi"}, *_round("a", "b"), *_round("c")]
    renumber(messages)
    given = [b for m in messages[1:] for b in m["content"]]
    calls = {b["id"]: b["name"] for b in given if b["type"] == "tool_use"}
    assert list(calls.values()) == ["a", "b", "c"]
    assert {b["tool_use_id"]: b["content"] for b in given if b["type"] == "tool_result"} == calls


def test_arguments_that_are_no_object_go_on_as_one() -> None:
    said = Answer("tool_use", None, "", (("1", "a", ["x"]), ("2", "b", {"c": 1})), 0, 0, 0)
    assert [b["input"] for b in said.message()["content"]] == [{"text": "['x']"}, {"c": 1}]


def test_the_name_of_a_model() -> None:
    setting = Setting("ai.test.model", Kind.MODEL, "x", "ai", only="somewhere")
    for name in ("claude-opus-5-6", "org/item:tag/high", "a@b+c"):
        assert setting.normalise(name) == name
    for name in ("two words", "a\nb", "x" * 201, "<b>"):
        with pytest.raises(SettingError):
            setting.normalise(name)
