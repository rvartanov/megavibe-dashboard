"""mvd-agent: the command answers --version and imports nothing from mvd."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from mvd_agent import __version__, cli

PACKAGE = Path(__file__).resolve().parent.parent / "mvd_agent"


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"mvd-agent {__version__}"


def test_agent_does_not_import_the_dashboard() -> None:
    for file in PACKAGE.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not any(n == "mvd" or n.startswith("mvd.") for n in names), file
