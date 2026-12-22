"""The check on neutral names and on docs that move with the code (tools/check_names.py)."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "check_names.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_names", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> None:
    command = ["git", "-c", "user.name=Person A", "-c", "user.email=a@example.test", *args]
    subprocess.run(command, cwd=repo, check=True, capture_output=True)


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"src/a.py": "one = 1\nold = 'Zebedee'\n"})
    git(tmp_path, "branch", "base")
    return tmp_path


def run(repo: Path, *args: str, names: str = "Zebedee\nsrv-x\n") -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, str(TOOL), "--base", "base", *args],
        cwd=repo,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "NEUTRAL_NAMES": names},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_an_added_name_fails_with_file_and_line_but_not_the_word(repo: Path) -> None:
    write(repo, {"src/a.py": "one = 1\nold = 'Zebedee'\ntwo = 2\nnew = 'Zebedee'\n"})
    code, out = run(repo)
    assert code == 1
    assert "file=src/a.py,line=4::" in out
    assert "line=2" not in out
    assert "Zebedee" not in out


def test_only_whole_words_in_the_same_case_count(repo: Path) -> None:
    write(repo, {"src/b.py": "Zebedees zebedee xZebedee srv-xy\n"})
    assert run(repo)[0] == 0
    write(repo, {"src/b.py": "Zebedee's\n(srv-x)\nuser_Zebedee\nsrv-x1\n"})
    code, out = run(repo)
    assert code == 1
    assert out.count("::error file=") == 4


def test_a_line_that_starts_with_plus_signs_is_read_as_text(repo: Path) -> None:
    write(repo, {"src/c.txt": "++ Zebedee\n"})
    assert "file=src/c.txt,line=1::" in run(repo)[1]


def test_a_name_in_a_file_name_is_found_and_not_shown(repo: Path) -> None:
    write(repo, {"docs/Zebedee.md": "text\n"})
    code, out = run(repo)
    assert code == 1
    assert "Zebedee" not in out


def test_licences_vendored_files_and_given_files_are_left_out(repo: Path) -> None:
    files = ["LICENSE", "NOTICE", "web/ds/a.css", "web/vendor/b/c.js", "pyproject.toml"]
    write(repo, dict.fromkeys(files, "Zebedee\n"))
    code, out = run(repo)
    assert code == 1
    assert out.count("::error file=") == 1
    assert "file=pyproject.toml" in out
    assert run(repo, "--skip", "pyproject.toml")[0] == 0


def test_removing_a_name_is_fine(repo: Path) -> None:
    write(repo, {"src/a.py": "one = 1\n"})
    assert run(repo)[0] == 0


def test_without_a_list_the_check_says_it_was_skipped(repo: Path) -> None:
    write(repo, {"src/b.py": "Zebedee\n"})
    code, out = run(repo, names="\n")
    assert code == 0
    assert "::warning::" in out


def test_a_missing_base_is_an_error_and_not_a_pass(repo: Path) -> None:
    assert run(repo, "--base", "no-such-commit")[0] not in (0, 1)


@pytest.mark.parametrize(
    ("files", "label", "warned"),
    [
        ({"src/b.py": "x\n"}, "", True),
        ({"src/b.py": "x\n"}, "bug,no-docs", False),
        ({"src/b.py": "x\n", "docs/b.md": "x\n"}, "", False),
        ({"src/b.py": "x\n", "README.md": "x\n"}, "", False),
        ({"src/b.py": "x\n", "CHANGELOG.md": "x\n"}, "", True),
        ({"tests/b.py": "x\n"}, "", False),
    ],
)
def test_code_without_docs_gets_a_warning(
    repo: Path, files: dict[str, str], label: str, warned: bool
) -> None:
    write(repo, files)
    code, out = run(repo, "--source", "src/", "--labels", label)
    assert code == 0
    assert ("no documentation" in out) is warned


def test_a_long_path_with_spaces_and_accents_is_named_correctly(repo: Path) -> None:
    write(repo, {"docs/één twee.md": "Zebedee\n"})
    assert "file=docs/één twee.md,line=1::" in run(repo)[1]


def test_the_skip_list_does_not_skip_a_name_that_only_looks_like_it() -> None:
    skipped = load().skipped
    assert skipped("mvd/ui/static/ds/tokens.css", [])
    assert not skipped("docs/LICENSE-notes.md", [])
    assert not skipped("adsl/ds.py", [])


def test_a_file_name_cannot_write_its_own_log_command(repo: Path) -> None:
    write(repo, {"docs/a\n::error::b.md": "Zebedee\n"})
    code, out = run(repo)
    assert code == 1
    assert "\n::error::b.md" not in out


def test_a_file_that_git_calls_binary_is_read_too(repo: Path) -> None:
    (repo / "utf16.txt").write_bytes("line\nZebedee\n".encode("utf-16"))
    (repo / "zero.txt").write_bytes(b"Zebedee\0\n")
    write(repo, {".gitattributes": "b.txt -diff\n", "b.txt": "Zebedee\n"})
    code, out = run(repo)
    assert code == 1
    assert {"utf16.txt", "zero.txt", "b.txt"} == set(re.findall(r"file=([^,]+)", out))


def test_a_file_name_that_is_not_utf_8_is_read_too(repo: Path) -> None:
    Path(os.fsdecode(os.fsencode(repo) + b"/caf\xe9.txt")).write_text("Zebedee\n")
    write(repo, {})
    assert run(repo)[0] == 1


def test_a_label_that_looks_like_an_option_is_only_a_label(repo: Path) -> None:
    write(repo, {"src/b.py": "x\n"})
    assert run(repo, "--source", "src/", "--labels=-wip")[0] == 0
