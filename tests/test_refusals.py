"""The refusals of the server on the pages: every sentence that the pages for rights, connecting
and services show as it is has a text of its own in every language (mvd/ui/static/refusals.js)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent / "mvd"
HOLE = "\0"
# Where the sentences behind those pages are written, and how they are raised.
SOURCES = {
    "roles": {"RoleError"},
    "web_roles": {"RoleError"},
    "permissions": {"GrantError"},
    "builtin": {"GrantError", "IdentityError"},
    "identity": {"IdentityError"},
    "wake": {"WakeError", "WakeNoVault", "WakeTooSoon"},
    "oidc": {"ServiceError"},
    "web_principals": {"HTTPException"},
    "web_oauth": {"HTTPException"},
    "web_oidc": {"HTTPException"},
    "../modules/service": {"ModuleError"},
    "../modules/store": {"ModuleError"},
    "../modules/web": {"ModuleError"},
}
# A page never meets these: they are about a token or a program, not a person in a browser.
NOT_ON_A_PAGE = re.compile(
    r"a standing order |a narrowed key |a token digest |a token is presented |token times "
    r"|the grace period |HTTP \0|unknown \0$"  # "unknown role" and "unknown group" are listed
)


def _sentence(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else HOLE for v in node.values)
    if isinstance(node, ast.BinOp):  # "unknown field: " + ", ".join(...)
        return (_sentence(node.left) or HOLE) + (_sentence(node.right) or HOLE)
    return None


def _raised() -> set[str]:
    found: set[str] = set()
    for module, names in SOURCES.items():
        tree = ast.parse((ROOT / "core" / f"{module}.py").read_text("utf-8"))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or ast.unparse(call.func) not in names:
                continue
            args = call.args
            if ast.unparse(call.func) == "HTTPException":
                if "HTTP_400" not in ast.unparse(args[0]):
                    continue  # the pages have a text of their own for the other answers
                args = args[1:]
            elif len(args) > 1:
                continue  # it has a code, and the pages have a text for that
            said = _sentence(args[0]) if args else None
            if said is not None and not NOT_ON_A_PAGE.match(said):
                found.add(said)
    return found


def _known() -> list[tuple[str, str]]:
    source = (ROOT / "ui" / "static" / "refusals.js").read_text("utf-8")
    rows = re.findall(r'^  \[(".*"), "(\w+)"\],$', source, re.MULTILINE)
    return [(json.loads(sentence), key) for sentence, key in rows]


def _pattern(sentence: str) -> re.Pattern[str]:
    parts = re.split(r"\{\w+\}", sentence)
    return re.compile("(.+)".join(re.escape(part) for part in parts), re.DOTALL)


def test_every_refusal_a_page_shows_has_a_text() -> None:
    known = [_pattern(sentence) for sentence, _ in _known()]
    raised = _raised()
    assert len(raised) > 80  # the search still finds them
    assert sorted(s for s in raised if not any(k.fullmatch(s) for k in known)) == []


def test_every_text_has_the_values_of_its_sentence() -> None:
    known = {key: sentence for sentence, key in _known()}
    for language in ("en", "nl"):
        texts = json.loads((ROOT / "core" / "i18n" / f"{language}.json").read_text("utf-8"))
        mine = {k.removeprefix("refusal."): v for k, v in texts.items() if k.startswith("refusal.")}
        assert mine.keys() == known.keys()
        for key, text in mine.items():
            assert set(re.findall(r"\{\w+\}", text)) <= set(re.findall(r"\{\w+\}", known[key])), key


def test_a_wide_sentence_never_hides_a_later_one() -> None:
    known = _known()
    for place, (sentence, _) in enumerate(known):
        filled = re.sub(r"\{\w+\}", "x", sentence)
        assert not any(_pattern(before).fullmatch(filled) for before, _ in known[:place]), sentence


def test_no_page_shows_the_sentence_of_the_server_itself() -> None:
    raw = [
        page.name
        for page in sorted((ROOT / "ui" / "static").glob("*.js"))
        if re.search(r"reason: error\.detail\b", page.read_text("utf-8"))
    ]
    assert raw == []
