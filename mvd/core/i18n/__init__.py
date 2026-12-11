"""Texts in English and Dutch.

The catalogues are ``en.json`` and ``nl.json`` next to this file: flat objects
from a dotted key to a text with optional ``{name}`` placeholders.

Fallback rule: a language MVD does not have falls back to the default,
English. A key that is missing in a language MVD does have is an error, not a
silent English text; the two-language test keeps the catalogues equal.
"""

from __future__ import annotations

import json
import string
from collections.abc import Mapping
from functools import cache
from importlib import resources

LANGUAGES = ("en", "nl")
DEFAULT_LANGUAGE = "en"

_FORMATTER = string.Formatter()


class MissingTranslationError(KeyError):
    """A key has no text in a language MVD supports."""


class CatalogueError(ValueError):
    """A catalogue file is not a flat object of non-empty texts."""


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CatalogueError(f"duplicate key {key!r}")
        result[key] = value
    return result


@cache
def catalogue(language: str) -> Mapping[str, str]:
    """The texts of one supported language."""
    if language not in LANGUAGES:
        raise ValueError(f"unsupported language {language!r}")
    raw = resources.files(__name__).joinpath(f"{language}.json").read_text(encoding="utf-8")
    data = json.loads(raw, object_pairs_hook=_no_duplicates)
    if not isinstance(data, dict):
        raise CatalogueError(f"{language}.json must hold one JSON object")
    texts: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(value, str) or not value.strip():
            raise CatalogueError(f"{language}.json: {key!r} must be a non-empty text")
        placeholders(value)  # refuses unsafe fields early
        texts[key] = value
    return texts


def placeholders(text: str) -> frozenset[str]:
    """The ``{name}`` placeholders in a text. Only plain names are allowed."""
    names = set()
    for _literal, field, spec, conversion in _FORMATTER.parse(text):
        if field is None:
            continue
        if not field.isidentifier() or spec or conversion:
            raise CatalogueError(f"placeholder {{{field}}} must be a plain name: {text!r}")
        names.add(field)
    return frozenset(names)


def resolve_language(preferred: str | None) -> str:
    """Pick a supported language from a value such as ``nl_NL.UTF-8``."""
    if preferred:
        code = preferred.split(".")[0].split("_")[0].split("-")[0].lower()
        if code in LANGUAGES:
            return code
    return DEFAULT_LANGUAGE


def translate(key: str, language: str = DEFAULT_LANGUAGE, **params: object) -> str:
    """The text for ``key`` in ``language`` with its placeholders filled in."""
    texts = catalogue(resolve_language(language))
    try:
        text = texts[key]
    except KeyError:
        raise MissingTranslationError(f"{key!r} has no text in {language!r}") from None
    needed = placeholders(text)
    if needed != set(params):
        raise ValueError(f"{key!r} needs {sorted(needed)}, got {sorted(params)}")
    return text.format_map(params)
