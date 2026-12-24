"""The menu model of the shell (``mvd/ui/static/menu.js``), run in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.core
import mvd.ui

NODE = shutil.which("node")
MODULE = Path(mvd.ui.__file__).parent / "static" / "menu.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def _model(tmp_path: Path, *items: tuple[str, str]) -> Any:
    """The model for one domain with these (path, group) entries."""
    menu = [
        {
            "domain": "sample",
            "items": [
                {"path": path, "label": f"nav{path}", "icon": "circle", "group": group}
                for path, group in items
            ],
        }
    ]
    module = tmp_path / "menu.mjs"
    module.write_text(MODULE.read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"import {{ menuModel }} from {json.dumps(module.as_uri())};"
        f"console.log(JSON.stringify(menuModel({json.dumps(menu)})));"
    )
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _ids(model: Any) -> dict[str, list[str]]:
    return {g["id"]: [d["id"] for d in g["domains"]] for g in model["groups"]}


def test_entries_sit_in_their_group_in_the_order_of_the_design(tmp_path: Path) -> None:
    model = _model(
        tmp_path,
        ("/reception", "none"),
        ("/docs", "estate"),
        ("/machines", "estate"),
        ("/monitoring", "estate"),
        ("/tasks", "ai"),
        ("/concierge", "ai"),
        ("/roles", "access"),
        ("/people", "access"),
        ("/settings", "none"),
    )
    assert model["reception"]["id"] == "reception"
    assert _ids(model) == {
        "estate": ["monitoring", "machines", "docs"],
        "ai": ["concierge", "tasks"],
        "access": ["people", "roles"],
    }
    assert [d["id"] for d in model["manage"]["domains"]] == ["settings"]
    assert model["pinned"] == ["monitoring", "machines", "concierge"]


def test_an_unknown_page_comes_last_and_is_never_lost(tmp_path: Path) -> None:
    model = _model(tmp_path, ("/new", "estate"), ("/monitoring", "estate"), ("/odd", "elsewhere"))
    assert _ids(model)["estate"] == ["monitoring", "new"]
    assert [d["id"] for d in model["manage"]["domains"]] == ["odd"]


def test_someone_who_sees_nothing_gets_an_empty_menu(tmp_path: Path) -> None:
    model = _model(tmp_path)
    assert model["reception"] is None
    assert not any(_ids(model).values())


def test_no_page_says_estate() -> None:
    """A person does not know the word; the commands on the server still use it."""
    i18n = Path(mvd.core.__file__).parent / "i18n"
    for language in ("en", "nl"):
        texts = json.loads((i18n / f"{language}.json").read_text(encoding="utf-8"))
        assert [
            key
            for key, text in texts.items()
            if "estate" in text.lower() and not key.startswith("cli.")
        ] == []
