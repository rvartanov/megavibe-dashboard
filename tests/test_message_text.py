"""Only the address of a page of MVD in a message of the Concierge is a link (ADR 0023)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import mvd.ui

NODE = shutil.which("node")
MODULE = Path(mvd.ui.__file__).parent / "static" / "message_text.js"

CASES = [
    ("see #/approvals.", 'see <a href="#/approvals">#/approvals</a>.'),
    ("(#/a/b): x", '(<a href="#/a/b">#/a/b</a>): x'),
    ("https://example.test/#/approvals", "https://example.test/#/approvals"),
    ("#//example.test", "#//example.test"),
    ("#/new?url=x", "#/new?url=x"),
    ("<b> #/tasks", '&lt;b&gt; <a href="#/tasks">#/tasks</a>'),
]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_links_in_a_message(tmp_path: Path) -> None:
    source = MODULE.read_text(encoding="utf-8").replace(
        'import { esc } from "/static/ds/js/nav.js";',
        'const esc = (s) => s.replaceAll("&", "&amp;").replaceAll("<", "&lt;")'
        '.replaceAll(">", "&gt;");',
    )
    module = tmp_path / "text.mjs"
    module.write_text(source, encoding="utf-8")
    script = (
        f"import {{ conciergeText }} from {json.dumps(module.as_uri())};"
        f"console.log(JSON.stringify({json.dumps([c[0] for c in CASES])}.map(conciergeText)));"
    )
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(done.stdout) == [c[1] for c in CASES]
