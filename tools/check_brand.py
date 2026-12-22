#!/usr/bin/env python3
"""Check that a repository carries and uses its approved design work (interface rule 46).

Usage (from the repository root, in CI):
    python3 tools/check_brand.py [--root .] [--pages "src/**/templates/*.html" ...]

Fails (exit 1) when:
- `brand/README.md` is missing (it records the approved artwork, its source and rights);
- `brand/` holds no artwork (an .svg, .png or .webp outside `brand/icons/`);
- `brand/icons/` lacks a file of the set that `tools/app_icons.py` makes;
- the repository's README.md or AGENTS.md (or CLAUDE.md) does not point to `brand/`;
- a page given with --pages that has a <head> lacks the icon, apple-touch-icon or manifest link.

Standard library only.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sys

ICON_SET = ("favicon-16.png", "favicon-32.png", "favicon.ico", "apple-touch-icon.png",
            "icon-192.png", "icon-512.png", "icon-maskable-512.png", "manifest.webmanifest")
LINKS = {"icon": r'rel=["\']?(?:shortcut )?icon["\'\s>]',
         "apple-touch-icon": r'rel=["\']?apple-touch-icon',
         "manifest": r'rel=["\']?manifest'}


def problems(root: pathlib.Path, pages: list[str]) -> list[str]:
    out: list[str] = []
    brand = root / "brand"
    if not (brand / "README.md").is_file():
        out.append("brand/README.md is missing (approved artwork, source and rights)")
    art = [p for p in brand.rglob("*") if p.suffix.lower() in {".svg", ".png", ".webp"}
           and "icons" not in p.relative_to(brand).parts] if brand.is_dir() else []
    if not art:
        out.append("brand/ holds no artwork (.svg, .png or .webp outside brand/icons/)")
    for name in ICON_SET:
        if not (brand / "icons" / name).is_file():
            out.append(f"brand/icons/{name} is missing (make it with tools/app_icons.py)")
    readme = root / "README.md"
    if not (readme.is_file() and "brand/" in readme.read_text(errors="replace")):
        out.append("README.md does not point to brand/")
    agents = [root / "AGENTS.md", root / "CLAUDE.md"]
    if not any(a.is_file() and "brand/" in a.read_text(errors="replace") for a in agents):
        out.append("AGENTS.md (or CLAUDE.md) does not point to brand/")
    for pattern in pages:
        matched = sorted(root.glob(pattern))
        if not matched:
            out.append(f"--pages {pattern!r} matches no file")
        for page in matched:
            text = page.read_text(errors="replace")
            if not re.search(r"<head[\s>]", text, re.I):
                continue
            for name, rx in LINKS.items():
                if not re.search(rx, text, re.I):
                    out.append(f"{page.relative_to(root)}: no {name} link")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."))
    ap.add_argument("--pages", nargs="*", default=[])
    a = ap.parse_args(argv)
    found = problems(a.root.resolve(), a.pages)
    for p in found:
        print(f"brand: {p}")
    if not found:
        print("brand: ok")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
