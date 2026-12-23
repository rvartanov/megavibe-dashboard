"""What the Monitoring page makes of a check's name and of a sentence that names a place.
Runs the page's own module in Node. Synthetic data only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import mvd.ui

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_named_place_is_a_link_and_twin_checks_are_told_apart(tmp_path: Path) -> None:
    static = Path(mvd.ui.__file__).parent / "static"
    source = (static / "monitoring_parts.js").read_text(encoding="utf-8")
    module = tmp_path / "parts.mjs"
    module.write_text(source.replace('"/static/', f'"{static.as_uri()}/'), encoding="utf-8")
    script = f"""
      import {{ placed, checkNames, everyText }} from {json.dumps(module.as_uri())};
      const ctx = {{ t: (key, v) => key + (v ? ":" + v.n : "") }};
      const twins = [
        {{ id: "web-app.backup", type: "push", interval_seconds: 3600 }},
        {{ id: "web-app.job", type: "push", interval_seconds: 3600 }},
        {{ id: "web-app.http", type: "http", target: "app.example.test", interval_seconds: 60 }},
      ];
      console.log(JSON.stringify([
        placed("GitHub is not set up: Settings, GitHub."),
        placed("Er is geen sleutel voor <b>: Instellingen, AI-diensten."),
        placed("Settings, GitHub is <mentioned> first."),
        [...checkNames(ctx, twins).values()],
        [...checkNames(ctx, twins.slice(1), false).values()],
        [60, 300, 3600, 7200, 86400].map((n) => everyText(ctx, n)),
      ]));
    """
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    github, ai, plain, names, alone, every = json.loads(done.stdout)
    assert github == (
        'GitHub is not set up: <a href="#/settings?card=github">Settings, GitHub</a>.'
    )
    assert ai == (
        "Er is geen sleutel voor &lt;b&gt;: "
        '<a href="#/settings?card=ai">Instellingen, AI-diensten</a>.'
    )
    assert plain == "Settings, GitHub is &lt;mentioned&gt; first."
    assert names == [
        "monitoring.type.push · backup · monitoring.every.hour:1",
        "monitoring.type.push · job · monitoring.every.hour:1",
        "monitoring.type.http · app.example.test · monitoring.every.minute:1",
    ]
    assert alone == ["monitoring.type.push", "monitoring.type.http · app.example.test"]
    assert every == [
        "monitoring.every.minute:1",
        "monitoring.every.minutes:5",
        "monitoring.every.hour:1",
        "monitoring.every.hours:2",
        "monitoring.every.day:1",
    ]
