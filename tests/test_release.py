"""The release steps (``tools/release.py``, ``docs/releases.md``)."""

from __future__ import annotations

import importlib.util
import re
import shutil
import tomllib
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("release_tool", ROOT / "tools" / "release.py")
assert _spec
assert _spec.loader
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)

DAY = date(2026, 1, 2)


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    for name in release.PLACES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
        text = (tmp_path / name).read_text(encoding="utf-8")
        text = release._line(release.PLACES[name]).sub(
            f'{release.PLACES[name]}"0.0.1-alpha.1"', text
        )
        (tmp_path / name).write_text(text, encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(f"# Changelog\n\n{release.HEADING}- New.\n", "utf-8")
    return tmp_path


def test_the_repository_holds_one_valid_version_and_the_lock_follows() -> None:
    version = release.current()
    major, minor, patch, stage, number = release.VERSION.fullmatch(version).groups()
    short = {"alpha": "a", "beta": "b", "rc": "rc", None: ""}[stage]
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    ours = {p["name"]: p["version"] for p in locked if "editable" in p["source"]}
    assert ours
    assert set(ours.values()) == {f"{major}.{minor}.{patch}{short}{number or ''}"}


def test_the_changelog_has_a_part_for_the_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert release.HEADING in changelog
    assert re.search(
        rf"^## {re.escape(release.current())} - \d\d-\d\d-\d{{4}}$", changelog, re.MULTILINE
    )


def test_preparing_writes_every_place_and_dates_the_changelog(copy: Path) -> None:
    release.prepare("0.0.1-alpha.2", DAY, copy)
    assert release.current(copy) == "0.0.1-alpha.2"
    assert (copy / "CHANGELOG.md").read_text(encoding="utf-8") == (
        f"# Changelog\n\n{release.HEADING}\n## 0.0.1-alpha.2 - 02-01-2026\n- New.\n"
    )


@pytest.mark.parametrize("version", ["0.0.1-alpha.1", "0.0.1-alpha.0", "0.0.0", "1.0", "v1.0.0"])
def test_an_old_or_odd_number_changes_nothing(copy: Path, version: str) -> None:
    before = {p: p.read_text(encoding="utf-8") for p in copy.rglob("*") if p.is_file()}
    with pytest.raises(release.ReleaseError):
        release.prepare(version, DAY, copy)
    assert {p: p.read_text(encoding="utf-8") for p in before} == before


def test_a_release_needs_something_new(copy: Path) -> None:
    release.prepare("0.0.1-alpha.2", DAY, copy)
    with pytest.raises(release.ReleaseError, match="nothing is unreleased"):
        release.prepare("0.0.1-alpha.3", DAY, copy)


def test_versions_sort_from_alpha_to_final() -> None:
    names = [
        "0.0.1-alpha.2",
        "0.0.1-alpha.10",
        "0.0.1-beta.1",
        "0.0.1-rc.1",
        "0.0.1",
        "0.1.0-beta.1",
    ]
    assert sorted(names, key=release.order) == names


def test_the_workflow_only_tags_main() -> None:
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "branches: [main]" in text
    assert "permissions: {}" in text
    assert "pull_request" not in text.split("jobs:", 1)[0]
    assert "force" not in text
