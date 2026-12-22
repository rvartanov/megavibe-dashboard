"""The brand (interface rule 46): complete, served as it was approved, and shown."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "mvd" / "ui" / "static"
SERVED = STATIC / "icons"


def test_the_brand_check_of_the_design_system_passes() -> None:
    command = [sys.executable, "tools/check_brand.py", "--pages", "mvd/ui/static/*.html"]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_served_artwork_is_the_approved_artwork(theme: str) -> None:
    for source, served in (
        (f"mark-{theme}.svg", f"mark-{theme}.svg"),
        (f"app-icon-{theme}.svg", f"app-icon-{theme}.svg"),
        (f"megavibe/mark-{theme}.svg", f"megavibe-mark-{theme}.svg"),
    ):
        assert (SERVED / served).read_bytes() == (ROOT / "brand" / source).read_bytes(), served


def test_the_served_icon_set_is_the_approved_one() -> None:
    for icon in (ROOT / "brand" / "icons").iterdir():
        # The manifest served adds id, start_url and scope; head.html is a snippet for pages.
        if icon.name not in ("manifest.webmanifest", "head.html"):
            assert (SERVED / icon.name).read_bytes() == icon.read_bytes(), icon.name


def test_the_shell_shows_the_mark_and_names_megavibe() -> None:
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    header, footer = page.split("</header>")[0], page.split("<footer")[1]
    for theme in ("light", "dark"):
        assert f"/static/icons/mark-{theme}.svg" in header
        assert f"/static/icons/megavibe-mark-{theme}.svg" in footer
    assert 'href="https://megavibe.nl"' in footer
    assert 'data-i18n="brand.part_of"' in footer
