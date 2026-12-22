"""A link's spoken name holds its visible text, so voice control finds it (WCAG 2.5.3)."""

import json
from pathlib import Path

import pytest

CATALOGUES = Path(__file__).parent.parent / "mvd" / "core" / "i18n"


@pytest.mark.parametrize("language", ["en", "nl"])
def test_the_make_a_task_link_is_named_after_its_text(language: str) -> None:
    texts = json.loads((CATALOGUES / f"{language}.json").read_text(encoding="utf-8"))
    assert texts["cases.make_task"] in texts["cases.make_task_named"]


@pytest.mark.parametrize("language", ["en", "nl"])
def test_every_named_label_holds_its_visible_text(language: str) -> None:
    texts = json.loads((CATALOGUES / f"{language}.json").read_text(encoding="utf-8"))
    pairs = [(key.replace("_named", ""), key) for key in texts if key.endswith("_named")]
    pairs = [(shown, named) for shown, named in pairs if shown in texts]
    assert len(pairs) > 10
    assert [n for s, n in pairs if texts[s].casefold() not in texts[n].casefold()] == []
