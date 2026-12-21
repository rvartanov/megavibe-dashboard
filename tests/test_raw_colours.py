"""No raw colours: stylesheets and templates use the design system's tokens.

Every stylesheet and template under ``mvd/`` is scanned for hex colours and
colour functions (``rgb()``, ``hsl()`` and their relatives). Only
``mvd/ui/static/ds/``, the vendored design system, and ``mvd/ui/static/icons/``, the copy of the
approved artwork in ``brand/`` (interface rule 46), may define raw colours; so may the
``theme-color`` of the page, which a browser only takes as a literal colour.

Known limit: a CSS id selector spelled like a hex colour (``#bad``) is
reported too; choose another id.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

MVD = Path(__file__).resolve().parent.parent / "mvd"
EXEMPT = (("ui", "static", "ds"), ("ui", "static", "icons"))
SUFFIXES = {".css", ".scss", ".sass", ".less", ".html", ".htm", ".jinja", ".jinja2", ".j2", ".svg"}

# Values of href, src and action may hold fragments such as "#add"; they are
# links, not colours, and are blanked before the scan.
_LINK_ATTRIBUTES = re.compile(r"""\b(?:href|src|action|xlink:href)\s*=\s*(?:"[^"]*"|'[^']*')""")
_THEME_COLOUR = re.compile(r"""<meta name="theme-color" content="#[0-9a-fA-F]{6}">""")
_HEX = re.compile(r"(?<![\w&])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])")
_FUNCTION = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(", re.IGNORECASE)


def raw_colours(text: str) -> list[str]:
    cleaned = _THEME_COLOUR.sub("", _LINK_ATTRIBUTES.sub("", text))
    return [m.group(0) for m in _HEX.finditer(cleaned)] + [
        m.group(0) for m in _FUNCTION.finditer(cleaned)
    ]


def colour_violations(root: Path) -> list[str]:
    violations = []
    for file in sorted(root.rglob("*")):
        if not file.is_file() or file.suffix.lower() not in SUFFIXES:
            continue
        if file.relative_to(root).parts[:3] in EXEMPT:
            continue
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            violations += [f"{file}:{number}: {found}" for found in raw_colours(line)]
    return violations


def test_no_stylesheet_or_template_under_led_has_a_raw_colour() -> None:
    assert colour_violations(MVD) == []


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("gateway/static/site.css", "a { color: #fff; }"),
        ("gateway/static/site.css", "a { color: #12ab9F; }"),
        ("gateway/static/site.css", "a { color: #12ab9f80; }"),
        ("gateway/static/site.css", "a { background: rgb(0 0 0 / 50%); }"),
        ("gateway/static/site.css", "a { background: RGBA(0, 0, 0, 0.5); }"),
        ("gateway/static/site.css", "a { color: hsl(120deg 50% 50%); }"),
        ("gateway/static/site.css", "a { color: oklch(70% 0.1 200); }"),
        ("gateway/static/site.scss", "$x: #abc;"),
        ("gateway/templates/page.html", '<p style="color:#c00">x</p>'),
        ("gateway/templates/page.html", '<rect fill="#00ff00"/>'),
        ("reception/templates/item.jinja", "<b style='color: rgb(1,2,3)'>{{ x }}</b>"),
    ],
)
def test_a_raw_colour_fails(tmp_path: Path, name: str, text: str) -> None:
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert len(colour_violations(tmp_path)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "a { color: var(--mvd-text); background: var(--mvd-surface); }",
        '<a href="#add">Add</a> <a href="#fed">Fed</a>',
        "<p>Ticket &#123; and &#x1F600;</p>",
        "a { color: currentColor; border-color: transparent; }",
        "/* the brand colour lives in the design system */",
        "a { color: color-mix(in srgb, var(--a), var(--b)); }",
    ],
)
def test_tokens_links_and_entities_pass(tmp_path: Path, text: str) -> None:
    path = tmp_path / "gateway" / "templates" / "page.html"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert colour_violations(tmp_path) == []


def test_the_vendored_design_system_may_hold_raw_colours(tmp_path: Path) -> None:
    path = tmp_path.joinpath(*EXEMPT[0], "tokens.css")
    path.parent.mkdir(parents=True)
    path.write_text(":root { --mvd-text: #1a1a1a; --mvd-ok: rgb(0 120 60); }", encoding="utf-8")
    assert colour_violations(tmp_path) == []
