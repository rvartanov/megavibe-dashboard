"""A link's spoken name holds its visible text, so voice control finds it (WCAG 2.5.3)."""

import json
from pathlib import Path

import pytest

CATALOGUES = Path(__file__).parent.parent / "mvd" / "core" / "i18n"


@pytest.mark.parametrize("language", ["en", "nl"])
def test_the_make_a_task_link_is_named_after_its_text(language: str) -> None:
    texts = json.loads((CATALOGUES / f"{language}.json").read_text(encoding="utf-8"))
    assert texts["cases.make_task"] in texts["cases.make_task_named"]
