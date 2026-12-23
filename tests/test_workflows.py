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


# The branch protection of `main` waits for these names. It lives at GitHub, outside the
# repository: a check that no longer starts under its name blocks every merge.
REQUIRED = {
    "ci.yml": (
        "check (${{ matrix.os }}, Python ${{ matrix.python }})",
        "every page in a browser",
        "every page in Safari's engine",
        "real Caddy",
    ),
    "privacy.yml": ("privacy",),
    "secret-scan.yml": ("gitleaks (full history)",),
}


def test_every_required_check_starts_on_every_pull_request() -> None:
    for file, names in REQUIRED.items():
        text = (WORKFLOWS / file).read_text(encoding="utf-8")
        head, jobs = text.split("\njobs:\n", 1)
        # Without a filter on paths or branches, and without a condition on the job.
        assert re.search(r"^  pull_request:\s*(?:\n    types:.*)?\n(?!    )", head, re.MULTILINE), (
            file
        )
        found: dict[str, str] = {}
        for job in re.split(r"^(?=  [\w-]+:$)", jobs, flags=re.MULTILINE):
            if key := re.match(r"  ([\w-]+):\n", job):
                title = re.search(r"^    name: (.+)$", job, re.MULTILINE)
                found[title[1].strip("\"'") if title else key[1]] = job
        for name in names:
            assert name in found, f"{file}: {name}"
            assert not re.search(r"^    if:", found[name], re.MULTILINE), f"{file}: {name}"
    # The names of the matrix are part of the required names too.
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "os: [ubuntu-latest, ubuntu-24.04-arm]" in ci
    assert 'python: ["3.11", "3.13"]' in ci
