"""The GitHub workflows: every action is pinned to a full commit SHA, with its version."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(.+?)\s*$", re.MULTILINE)
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(?:\.\d+)*")


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    used = [
        (file.name, use)
        for file in sorted(WORKFLOWS.glob("*.y*ml"))
        for use in USES.findall(file.read_text(encoding="utf-8"))
    ]
    assert used
    assert [(name, use) for name, use in used if not PINNED.fullmatch(use)] == []
