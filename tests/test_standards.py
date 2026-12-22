"""The shared standards (``docs/standards.md``): the page stays true to the repository."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "docs" / "standards.md").read_text(encoding="utf-8")
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def test_the_applied_versions_are_recorded_for_the_check_from_outside() -> None:
    # The format is read by the check in the repository of the standards.
    rows = re.findall(
        r"^\|\s*`((?:docs|templates)/[\w.-]+\.md)`\s*\|\s*`([0-9a-f]{64})`\s*\|", PAGE, re.MULTILINE
    )
    assert {path for path, _ in rows} == {
        "docs/shared-standards.md",
        "docs/security-baseline.md",
        "docs/notifications.md",
        "templates/AGENTS.md",
    }


def test_every_file_the_page_names_exists() -> None:
    ours = PAGE.split("## How MVD meets them", 1)[1]
    named = {
        ROOT / name for name in re.findall(r"`((?:mvd|tests|tools|\.github)/[\w./-]*)`", ours)
    } | {ROOT / "docs" / link for link in re.findall(r"\]\(([\w./-]+)\)", PAGE)}
    assert len(named) > 20
    assert [str(path.relative_to(ROOT)) for path in named if not path.exists()] == []


def test_the_rules_for_agents_and_the_security_page_point_to_the_standards() -> None:
    assert (ROOT / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert "docs/standards.md" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "docs/standards.md" in security
    assert re.search(r"Exposure tier: (public|internal|offline)", security)


def test_the_vendored_design_system_names_its_version() -> None:
    record = ROOT / "mvd" / "ui" / "static" / "ds" / "DESIGN-SYSTEM-VERSION"
    assert re.fullmatch(
        r"version: \d+\.\d+\.\d+\ncommit: [0-9a-f]{40}\n", record.read_text(encoding="utf-8")
    )


def test_ci_audits_every_lock_file_of_the_script_tools() -> None:
    locks = sorted((ROOT / "tools").glob("*/package-lock.json"))
    assert locks
    assert [
        p.parent.name for p in locks if f"npm audit --prefix tools/{p.parent.name}" not in CI
    ] == []
