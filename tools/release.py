"""Prepare a release: write its number into every place that holds it.

    python3 tools/release.py 0.0.1-alpha.2

Writes the number into the packages and gives the "Unreleased" part of ``CHANGELOG.md`` that
number and today's date. Then run ``uv lock``, open a pull request with only these changes and
merge it when every check is green. ``.github/workflows/release.yml`` puts the tag on it.
Nothing is pushed or tagged from here. See ``docs/releases.md``.

``--current`` prints the number in the repository and changes nothing. Standard library only.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?")
#: Every file that holds the number, with the start of its line.
PLACES = {
    "mvd/__init__.py": "__version__ = ",
    "agent/mvd_agent/__init__.py": "__version__ = ",
    "pyproject.toml": "version = ",
    "agent/pyproject.toml": "version = ",
    "verify/pyproject.toml": "version = ",
}
HEADING = "## Unreleased / Niet uitgebracht\n"


class ReleaseError(Exception):
    """The release cannot be prepared; nothing was written."""


def order(version: str) -> tuple[int, int, int, int, int]:
    """Sorts versions: alpha, beta and rc come before the version they lead up to."""
    found = VERSION.fullmatch(version)
    if not found:
        raise ReleaseError(f"not a version such as 0.0.1-alpha.1: {version}")
    major, minor, patch, stage, number = found.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        ("alpha", "beta", "rc", None).index(stage),
        int(number or 0),
    )


def _line(prefix: str) -> re.Pattern[str]:
    return re.compile(rf'^{re.escape(prefix)}"([^"]+)"$', re.MULTILINE)


def current(root: Path = ROOT) -> str:
    """The one number in the repository; an error when the places differ."""
    found = {}
    for name, prefix in PLACES.items():
        lines = _line(prefix).findall((root / name).read_text(encoding="utf-8"))
        if len(lines) != 1:
            raise ReleaseError(f"{name} does not hold exactly one version")
        found[name] = lines[0]
    if len(set(found.values())) != 1:
        raise ReleaseError(f"the versions differ: {found}")
    return next(iter(found.values()))


def prepare(version: str, today: date, root: Path = ROOT) -> None:
    old = current(root)
    if order(version) <= order(old):
        raise ReleaseError(f"{version} does not come after {old}")
    path = root / "CHANGELOG.md"
    changelog = path.read_text(encoding="utf-8")
    before, heading, after = changelog.partition(HEADING)
    if not heading:
        raise ReleaseError("CHANGELOG.md has no Unreleased part")
    if not after.split("\n## ", 1)[0].strip():
        raise ReleaseError("nothing is unreleased")
    texts = {
        root / name: _line(prefix).sub(
            f'{prefix}"{version}"', (root / name).read_text(encoding="utf-8")
        )
        for name, prefix in PLACES.items()
    }
    texts[path] = f"{before}{HEADING}\n## {version} - {today:%d-%m-%Y}\n{after}"
    for file, text in texts.items():
        file.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare a release of MVD.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("version", nargs="?", help="the new number, such as 0.0.1-alpha.2")
    what.add_argument("--current", action="store_true", help="print the number and stop")
    args = parser.parse_args(argv)
    try:
        if args.current:
            print(current())
            return 0
        prepare(args.version, date.today())
    except ReleaseError as exc:
        print(f"No release: {exc}", file=sys.stderr)
        return 1
    print(f"Prepared {args.version}. Next: uv lock, then a pull request with these changes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
