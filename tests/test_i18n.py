"""Two languages: every text exists in English and Dutch, with the same placeholders."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mvd.core import i18n

CATALOGUES = Path(i18n.__file__).parent


def _load(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def translation_problems(en: dict[str, object], nl: dict[str, object]) -> list[str]:
    """Everything that keeps two catalogues from being equal in shape."""
    problems = []
    for key in sorted(set(en) - set(nl)):
        problems.append(f"{key}: missing in nl")
    for key in sorted(set(nl) - set(en)):
        problems.append(f"{key}: missing in en")
    for lang, texts in (("en", en), ("nl", nl)):
        for key, value in texts.items():
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{key}: empty or not a text in {lang}")
    for key in sorted(set(en) & set(nl)):
        a, b = en[key], nl[key]
        if isinstance(a, str) and isinstance(b, str):
            try:
                if i18n.placeholders(a) != i18n.placeholders(b):
                    problems.append(f"{key}: placeholders differ")
            except i18n.CatalogueError as exc:
                problems.append(f"{key}: {exc}")
    return problems


def test_the_catalogues_are_complete_and_equal() -> None:
    en = _load(CATALOGUES / "en.json")
    nl = _load(CATALOGUES / "nl.json")
    assert en, "the English catalogue is empty"
    assert translation_problems(en, nl) == []


def test_every_language_file_is_a_supported_language() -> None:
    assert {p.stem for p in CATALOGUES.glob("*.json")} == set(i18n.LANGUAGES)


@pytest.mark.parametrize(
    ("en", "nl", "expected"),
    [
        ({"a": "A", "b": "B"}, {"a": "A"}, "b: missing in nl"),
        ({"a": "A"}, {"a": "A", "c": "C"}, "c: missing in en"),
        ({"a": "A"}, {"a": ""}, "a: empty or not a text in nl"),
        ({"a": "A"}, {"a": "   "}, "a: empty or not a text in nl"),
        ({"a": "{n} items"}, {"a": "{aantal} dingen"}, "a: placeholders differ"),
        ({"a": "{n} items"}, {"a": "dingen"}, "a: placeholders differ"),
        ({"a": "{n.x}"}, {"a": "{n.x}"}, "a: placeholder"),
    ],
)
def test_a_missing_or_broken_translation_fails(
    en: dict[str, object], nl: dict[str, object], expected: str
) -> None:
    problems = translation_problems(en, nl)
    assert any(p.startswith(expected) for p in problems), problems


def test_translate_formats_placeholders() -> None:
    text = i18n.translate("audit.problem.missing_entry", "nl", seq=7)
    assert text == "Regel 7 ontbreekt."


def test_an_unsupported_language_falls_back_to_english() -> None:
    assert i18n.translate("audit.problem.missing_entry", "de", seq=7) == "Entry 7 is missing."
    assert i18n.resolve_language("nl_NL.UTF-8") == "nl"
    assert i18n.resolve_language("nl-BE") == "nl"
    assert i18n.resolve_language(None) == "en"


def test_a_missing_key_is_an_error_not_an_english_fallback() -> None:
    with pytest.raises(i18n.MissingTranslationError):
        i18n.translate("no.such.key", "nl")


def test_placeholders_must_match_the_text() -> None:
    with pytest.raises(ValueError, match="needs"):
        i18n.translate("audit.problem.missing_entry", "en")
    with pytest.raises(ValueError, match="needs"):
        i18n.translate("audit.problem.missing_entry", "en", seq=1, extra=2)


def test_placeholders_cannot_reach_attributes() -> None:
    with pytest.raises(i18n.CatalogueError):
        i18n.placeholders("{obj.__class__}")
    with pytest.raises(i18n.CatalogueError):
        i18n.placeholders("{items[0]}")
    with pytest.raises(i18n.CatalogueError):
        i18n.placeholders("{n!r}")


def test_every_literal_key_in_the_pages_exists() -> None:
    """A page that asks for a text by a literal key finds it in the catalogue, or in the one of
    the design system, which the page merges with it."""
    static = Path(__file__).parent.parent / "mvd" / "ui" / "static"
    en = {**_load(static / "ds" / "i18n" / "en.json"), **_load(CATALOGUES / "en.json")}
    missing = [
        f"{page.name}: {key}"
        for page in sorted(static.glob("*.js"))
        for key in sorted(set(re.findall(r'\bt\(\s*"([a-z0-9_.]+)"', page.read_text("utf-8"))))
        if key not in en
    ]
    assert missing == []


def test_every_built_key_in_the_pages_has_texts() -> None:
    """A page that builds a key (`agents.wake.state.${kind}`) finds texts under its start."""
    en = _load(CATALOGUES / "en.json")
    static = Path(__file__).parent.parent / "mvd" / "ui" / "static"
    missing = [
        f"{page.name}: {start}"
        for page in sorted(static.glob("*.js"))
        for start in sorted(
            set(re.findall(r"\bt\(\s*`([a-z0-9_]+\.[a-z0-9_.]*)\$\{", page.read_text("utf-8")))
        )
        if not any(key.startswith(start) for key in en)
    ]
    assert missing == []
