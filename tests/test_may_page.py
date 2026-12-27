"""The words of "May do" on the page of a person or agent (``mvd/ui/static/may.js``), run in Node.
Synthetic data only."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.ui

NODE = shutil.which("node")
STATIC = Path(mvd.ui.__file__).parent / "static"
TEXTS = json.loads((STATIC.parents[1] / "core" / "i18n" / "en.json").read_text(encoding="utf-8"))


def _action(name: str, level: str, mode: str = "free", risk: str = "safe") -> dict[str, str]:
    return {"name": name, "label": name, "level": level, "mode": mode, "risk": risk}


READ = _action("read", "look", risk="read")


def words(tmp_path: Path, call: str) -> Any:
    source = (STATIC / "may.js").read_text(encoding="utf-8")
    source = re.sub(r"^import .*$", "", source, flags=re.MULTILINE)
    module = tmp_path / "may.mjs"
    module.write_text(
        f"""const texts = {json.dumps(TEXTS)};
const ctx = {{ t: (key, args = {{}}) =>
  (texts[key] ?? key).replace(/\\{{(\\w+)\\}}/g, (_, k) => args[k]) }};
{source}
console.log(JSON.stringify({call}));""",
        encoding="utf-8",
    )
    done = subprocess.run(
        [str(NODE), str(module)], capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(done.stdout)


def _level(tmp_path: Path, level: str | None, *actions: dict[str, str], no: bool = False) -> str:
    line = {"level": level, "except": no, "actions": actions}
    return str(words(tmp_path, f"levelText(ctx, {json.dumps(line)})"))


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_a_line_says_the_level_and_what_comes_on_top(tmp_path: Path) -> None:
    work, name = _action("write", "work"), _action("value", "by_name", "approve", "risky")
    assert _level(tmp_path, "look", READ) == "Look"
    assert _level(tmp_path, "work", READ, work, name) == "Work + value (asks first)"
    # A start of a level is no level: it is named.
    assert _level(tmp_path, "look", READ, work) == "Look + write"
    assert _level(tmp_path, None, name) == "value (asks first)"
    many = [_action(f"a{n}", "by_name") for n in range(5)]
    assert _level(tmp_path, None, *many) == "a0, a1, a2, 2 more"
    assert _level(tmp_path, None, no=True) == "Nothing here"


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_a_level_that_asks_first_says_so(tmp_path: Path) -> None:
    asks, free = _action("write", "work", "approve"), _action("move", "work")
    assert _level(tmp_path, "work", READ, asks) == "Work (asks first)"
    assert _level(tmp_path, "work", READ, asks, free) == ("Work (asks first or reports for some)")


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_looking_in_conversations_is_taking_part(tmp_path: Path) -> None:
    line = {"part": "conversations", "level": "look", "except": False, "actions": [READ]}
    assert words(tmp_path, f"levelText(ctx, {json.dumps(line)})") == "Take part"


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_a_place_is_told_in_words(tmp_path: Path) -> None:
    told = words(
        tmp_path,
        '["vault:website", "vault:My%20folder/sub", "vault:website/%2F0123456789abcdef",'
        ' "board:home", "odd:x", "board:%", null].map((p) => placeText(ctx, p))',
    )
    assert told == [
        "folder website",
        "folder My folder/sub",
        "one item in folder website",
        "board home",
        "odd:x",
        "board %",
        "",
    ]
