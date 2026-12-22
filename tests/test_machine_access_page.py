"""The Access tab of a machine (``mvd/ui/static/machine_access.js``): every end an order can have
has a name and an icon, run in Node. Synthetic data only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.ui

NODE = shutil.which("node")
STATIC = Path(mvd.ui.__file__).parent / "static"
STATUSES = (
    "waiting", "running", "done", "refused", "failed", "timeout", "stopped", "lost", "expired",
    "ended",
)  # fmt: skip


def texts(language: str) -> dict[str, str]:
    path = Path(mvd.ui.__file__).parents[1] / "core" / "i18n" / f"{language}.json"
    return dict(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("language", ["en", "nl"])
def test_every_end_and_right_has_a_text(language: str) -> None:
    known = texts(language)
    for status in STATUSES:
        assert known[f"system.order.status.{status}"]
    for right in ("actions", "sudo", "ssh", "root"):
        assert known[f"system.access_page.right.{right}"]


def run(tmp_path: Path, script: str) -> Any:
    """The module with its two imports from the design system replaced by plain ones."""
    source = (STATIC / "machine_access.js").read_text(encoding="utf-8")
    source = source.replace(
        'import { esc } from "/static/ds/js/nav.js";',
        'const esc = (s) => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;");',
    ).replace(
        'import { formatDateTime } from "/static/ds/js/i18n.js";', "const formatDateTime = String;"
    )
    module = tmp_path / "access.mjs"
    module.write_text(source, encoding="utf-8")
    done = subprocess.run(
        [
            str(NODE),
            "--input-type=module",
            "-e",
            f"import * as page from {json.dumps(module.as_uri())};{script}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_command_that_ended_with_an_error_is_not_shown_as_done(tmp_path: Path) -> None:
    orders = [
        {"status": "done", "exit_code": 0},
        {"status": "done", "exit_code": 3},
        {"status": "timeout", "exit_code": None},
    ]
    found = run(
        tmp_path, f"console.log(JSON.stringify({json.dumps(orders)}.map(page.orderState)));"
    )
    assert found == ["done", "failed", "timeout"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_what_a_machine_tells_is_shown_as_text(tmp_path: Path) -> None:
    access = {
        "roles": {"director": {"allow": ["actions"]}},
        "actions": [
            {
                "name": "show",
                "right": "sudo",
                "parameters": {"unit": {"values": ["<img src=x onerror=1>"]}},
            }
        ],
    }
    script = f"""
      const box = {{ innerHTML: "", querySelector: () => null }};
      const stop = {{ insertAdjacentHTML() {{}}, querySelector: () => null }};
      box.querySelector = (s) => (s === "[data-stop]" ? stop : null);
      const ctx = {{ t: (key) => key, icons: new Map(),
        json: async (url) => (url.endsWith("/access")
          ? {{ access: {json.dumps(access)} }} : {{ stopped: null }}) }};
      await page.renderMachineAccess(ctx, box, "server-a", () => false);
      console.log(JSON.stringify(box.innerHTML));"""
    html = run(tmp_path, script)
    assert "<strong>director</strong>" in html
    assert "&lt;img" in html
    assert "<img" not in html


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_session_and_its_command_are_shown_as_text(tmp_path: Path) -> None:
    session = {
        "id": "ms_1", "right": "root", "role": "director", "reason": "<b>why</b>", "open": True,
        "opened_at": "2026-12-22T10:00:00Z", "ends_at": "2026-12-22T10:30:00Z", "closed_at": None,
    }  # fmt: skip
    order = {
        "id": "or_1", "session": "ms_1", "right": "system.machine.root", "role": "director",
        "status": "done", "exit_code": 0, "reason": "<b>why</b>", "action": "-",
        "parameters": {"command": "echo <img src=x>"}, "created_at": "2026-12-22T10:01:00Z",
    }  # fmt: skip
    script = f"""
      let shown = "";
      const part = () => ({{ children: [], remove() {{}}, addEventListener() {{}},
        insertAdjacentHTML(_, html) {{ shown += html; }}, querySelector: () => part(),
        set innerHTML(html) {{ shown += html; }} }});
      const box = part();
      const ctx = {{ t: (key) => key, icons: new Map(),
        json: async (url) => (url.endsWith("/access") ? {{ access: null }}
          : url.includes("/sessions") ? [{json.dumps(session)}]
          : url.includes("/orders") ? [{json.dumps(order)}] : {{ stopped: null }}) }};
      await page.renderMachineAccess(ctx, box, "server-a", () => true);
      console.log(JSON.stringify(shown));"""
    html = run(tmp_path, script)
    assert "system.session.as.root" in html
    assert "system.session.open" in html
    assert "echo &lt;img" in html
    assert "<b>" not in html
    assert "<img" not in html
