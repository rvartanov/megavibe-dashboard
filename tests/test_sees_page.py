"""What the page offers a connection to see (``mvd/ui/static/sees.js``), run in Node."""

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

pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node")

ALL = {
    "parts": [
        {
            "place": "part:tasks",
            "label": "domain.tasks",
            "tools": [
                {
                    "place": "part:tasks/task_list",
                    "name": "task_list",
                    "label": "<b>",
                    "actions": ["tasks.task.read"],
                    "everyone": False,
                }
            ],
        }
    ],
    "services": [],
    "roles": [{"place": "role:a", "name": "a", "actions": ["x.y.read"]}],
}


def run(tmp_path: Path, call: str) -> Any:
    source = (STATIC / "sees.js").read_text(encoding="utf-8")
    module = tmp_path / "sees.mjs"
    module.write_text(
        "const esc = (s) => String(s).replaceAll('<', '&lt;');\n"
        + re.sub(r"^import .*$", "", source, flags=re.MULTILINE)
        + f"\nconsole.log(JSON.stringify({call}));",
        encoding="utf-8",
    )
    done = subprocess.run(
        [str(NODE), str(module)], capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(done.stdout)


def test_everything_unless_somebody_picks(tmp_path: Path) -> None:
    form = "(said) => { const d = new FormData(); said.forEach(([k, v]) => d.append(k, v)); "
    places = form + "return placesOf(d); }"
    told = run(
        tmp_path,
        f"""[[], [["sees", "all"], ["place", "part:x"]], [["sees", "only"]],
             [["sees", "only"], ["place", "part:x"]]].map({places})""",
    )
    # A page without the block says nothing; picking nothing is a choice.
    assert told == [{}, {"places": None}, {"places": []}, {"places": ["part:x"]}]


def test_what_was_chosen_is_ticked_and_a_name_is_text(tmp_path: Path) -> None:
    html = run(
        tmp_path,
        f"seesField((k) => k, {json.dumps(ALL)}, new Set(['part:tasks/task_list', 'role:a']))",
    )
    assert 'value="only" checked' in html
    assert 'value="part:tasks/task_list" checked' in html
    assert 'value="role:a" checked' in html
    assert 'value="part:tasks" data-whole' in html
    assert "<b>" not in html
