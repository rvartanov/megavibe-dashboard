"""The AI layer (ADR 0029): one form of a conversation, whichever provider answers."""

from __future__ import annotations

from pathlib import Path

import pytest

from mvd.ai.layer import Layer
from mvd.app import build_core
from mvd.core.aiport import Answer, Choice, as_given

OWN = [{"type": "thinking", "signature": "made-up"}, {"type": "text", "text": "I look."}]
SAID = Answer("tool_use", OWN, "I look.", (("c1", "tasks", {"q": "x"}),), 5, 1, 1, "a/one")


def test_only_the_model_that_said_it_gets_its_own_words_back() -> None:
    result = {"type": "tool_result", "tool_use_id": "c1", "content": "none", "is_error": False}
    talk = [
        {"role": "user", "content": "hi"},
        SAID.message(),
        {"role": "user", "content": [result]},
    ]
    assert as_given(talk, "a/one")[1] == {"role": "assistant", "content": OWN}
    blocks = [
        {"type": "text", "text": "I look."},
        {"type": "tool_use", "id": "c1", "name": "tasks", "input": {"q": "x"}},
    ]
    for other in ("a/two", "b/one", ""):
        given = as_given(talk, other)
        assert given[1] == {"role": "assistant", "content": blocks}
        assert given[2] == talk[2]  # what the tool did is told to every model


def test_no_key_no_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = build_core(tmp_path / "data")
    layer = Layer(core.settings)
    choice = Choice("anthropic", "some-model")
    assert layer.source(choice) is None
    assert layer.source(Choice("nobody", "some-model")) is None
    core.store.close()

    key = tmp_path / "ai.key"
    key.write_text("made-up-key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setenv("MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE", str(key))
    core = build_core(tmp_path / "data")
    source = Layer(core.settings).source(choice)
    assert source is not None
    assert source.name == "anthropic/some-model"
    assert "made-up-key" not in repr(source)
    core.store.close()
