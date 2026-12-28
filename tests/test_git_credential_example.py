"""The example git credential helper that asks MVD for a GitHub token (#103), run by the real
git against a fake curl. Synthetic names and tokens only."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "examples" / "github" / "git-credential-mvd"
URL = "https://mvd.example.test"
AGENT = "mvd_synthetic_agent_token"
TOKEN = "ghs_synthetic"
# Far ahead: git drops a password that has expired.
ANSWER = {"token": TOKEN, "expires_at": "2099-01-01T01:00:00Z"}

# Logs its arguments and the header it reads from standard input; answers from files.
FAKE_CURL = r"""#!/bin/sh
printf '%s\n' "$@" > "$FAKE_DIR/argv"
cat > "$FAKE_DIR/stdin"
while [ $# -gt 0 ]; do
  if [ "$1" = -o ]; then cp "$FAKE_DIR/answer" "$2"; fi
  shift
done
cat "$FAKE_DIR/status"
"""

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("git") is None, reason="needs jq and git"
)


@pytest.fixture
def fake(tmp_path: Path) -> Path:
    (tmp_path / "bin").mkdir()
    curl = tmp_path / "bin" / "curl"
    curl.write_text(FAKE_CURL)
    curl.chmod(0o755)
    (tmp_path / "agent.token").write_text(AGENT + "\n")
    (tmp_path / "answer").write_text(json.dumps(ANSWER))
    (tmp_path / "status").write_text("200")
    return tmp_path


def fill(fake: Path, address: str, *, path: bool = True) -> subprocess.CompletedProcess[str]:
    helper = f"{shlex.quote(str(SCRIPT))} {URL} {shlex.quote(str(fake / 'agent.token'))} write"
    git = shutil.which("git") or "git"
    settings = [
        "credential.helper=",
        f"credential.helper={helper}",
        f"credential.useHttpPath={'true' if path else 'false'}",
    ]
    return subprocess.run(
        [git, *(a for s in settings for a in ("-c", s)), "credential", "fill"],
        input=f"url={address}\n\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={
            "PATH": f"{fake / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "FAKE_DIR": str(fake),
            "HOME": str(fake),
            "TMPDIR": str(fake),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "",
        },
    )


@pytest.mark.parametrize("address", ["acme/app.git", "acme/app", "acme/app.git/info/lfs"])
def test_git_gets_a_token_for_that_repository(fake: Path, address: str) -> None:
    done = fill(fake, f"https://github.com/{address}")
    assert "username=x-access-token" in done.stdout, done.stderr
    assert f"password={TOKEN}" in done.stdout
    assert "password_expiry_utc=4070912400" in done.stdout
    argv = (fake / "argv").read_text()
    assert '{"repository":"acme/app","access":"write"}' in argv
    assert f"{URL}/api/security/github/token" in argv
    # The agent's token goes in through standard input, never on a command line.
    assert AGENT not in argv
    assert (fake / "stdin").read_text() == f"Authorization: Bearer {AGENT}\n"
    assert not list(fake.glob("tmp.*"))


def test_another_host_is_left_to_the_next_helper(fake: Path) -> None:
    done = fill(fake, "https://git.example.test/acme/app.git")
    assert TOKEN not in done.stdout
    assert "git-credential-mvd" not in done.stderr
    assert not (fake / "argv").exists()


@pytest.mark.parametrize(
    ("status", "answer", "said"),
    [
        ("202", "{}", "approve"),
        ("403", "{}", "may not write acme/app"),
        ("409", '{"detail": {"code": "github_not_set_up"}}', "409 github_not_set_up"),
        ("502", "not json", "answered 502"),
        ("200", '{"token": "two\\nlines", "expires_at": "2026-01-01T01:00:00Z"}', "be read"),
        ("200", '{"token": "end\\n", "expires_at": "2099-01-01T01:00:00Z"}', "be read"),
    ],
)
def test_a_refusal_says_why_and_gives_nothing(
    fake: Path, status: str, answer: str, said: str
) -> None:
    (fake / "status").write_text(status)
    (fake / "answer").write_text(answer)
    done = fill(fake, "https://github.com/acme/app.git")
    assert done.returncode != 0
    assert "password=" not in done.stdout
    assert said in done.stderr


def test_a_path_that_is_no_repository_is_refused(fake: Path) -> None:
    done = fill(fake, "https://github.com/acme")
    assert "is not a repository" in done.stderr
    assert not (fake / "argv").exists()


def test_without_the_path_it_says_what_to_set(fake: Path) -> None:
    done = fill(fake, "https://github.com/acme/app.git", path=False)
    assert "useHttpPath" in done.stderr
