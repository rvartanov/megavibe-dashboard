"""The list of the page Who (``mvd/ui/static/who.js``), run in Node. Synthetic data only."""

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


def run(tmp_path: Path, call: str) -> Any:
    source = (STATIC / "who.js").read_text(encoding="utf-8")
    module = tmp_path / "who.mjs"
    module.write_text(
        re.sub(r"^import .*$", "", source, flags=re.MULTILINE)
        + f"\nconsole.log(JSON.stringify({call}));",
        encoding="utf-8",
    )
    done = subprocess.run(
        [str(NODE), str(module)], capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(done.stdout)


def one(name: str, kind: str = "agent", **more: Any) -> dict[str, Any]:
    connects = {} if kind == "person" else {"connects": ["bearer"]}
    return {"id": name, "name": name, "kind": kind, "active": True, "roles": [], **connects, **more}


def test_everybody_is_in_the_list_once(tmp_path: Path) -> None:
    everyone = [
        one("person-a", "person"),
        one("person-off", "person", active=False),
        one("agent-a"),
        one("agent-a-2", connection_of="agent-a"),
        one("agent-a-old", connection_of="agent-a", connects=[]),
        one("agent-off", active=False),
        one("agent-b", connection_of="agent-off"),
        one("own", connects=["builtin"], sort="ai"),
        one("script", sort="program"),
        one("machine.server-a", sort="machine", roles=["role-a"]),
        one("machine.server-b", active=False),
    ]
    names = "(list) => list.map((p) => p.name)"
    told = run(
        tmp_path,
        f"""(() => {{ const s = sorted({json.dumps(everyone)}); const names = {names};
        return {{ people: names(s.people), ais: names(s.ais), programs: names(s.programs),
          machines: names(s.machines),
          off: names(s.off), under: names(s.ais.flatMap(s.under)) }}; }})()""",
    )
    assert told["people"] == ["person-a"]
    # Without its agent a connection stands by itself.
    # Who nobody said it of stands with the AIs.
    assert told["ais"] == ["agent-a", "agent-b", "own"]
    assert told["programs"] == ["script"]
    assert told["under"] == ["agent-a-2"]
    assert told["machines"] == ["machine.server-a"]
    assert told["off"] == ["person-off", "agent-a-old", "agent-off", "machine.server-b"]
    assert sorted(n for some in told.values() for n in some) == sorted(p["name"] for p in everyone)


def test_ninety_days_without_use_is_told(tmp_path: Path) -> None:
    old, new = "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"
    cases = [
        one("a", created_at=old, last_seen_at=old),
        one("b", created_at=old, last_seen_at=new),
        one("c", created_at=old, last_seen_at=None),
        one("d", created_at=new, last_seen_at=None),
        one("e", created_at=old, last_seen_at=old, active=False),
        one("f", created_at=old, last_seen_at=None, connects=["builtin"]),
    ]
    now = 'Date.parse("2026-05-10T00:00:00Z")'
    told = run(tmp_path, f"{json.dumps(cases)}.filter((p) => unused(p, {now})).map((p) => p.name)")
    assert told == ["a", "c"]
