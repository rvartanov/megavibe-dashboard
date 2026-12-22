"""The example timer script that renews an agent token (issue #101), against a fake curl."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "examples" / "systemd" / "renew-mvd-token"
URL = "https://mvd.example.test"
OLD = "mvd_old_synthetic_token"
NEW = "mvd_new_synthetic_token"

# A stand-in for curl: answers from $FAKE_DIR/<METHOD>.json and .status, logs the request
# line and the header it read from standard input.
FAKE_CURL = r"""#!/bin/sh
printf '%s ' "$@" >> "$FAKE_DIR/argv"
out=; method=GET; url=
while [ $# -gt 0 ]; do
  case $1 in
    -o) out=$2; shift ;;
    -X) method=$2; shift ;;
    -w|-H|--max-time|--proto) shift ;;
    -*) ;;
    *) url=$1 ;;
  esac
  shift
done
printf '%s %s %s\n' "$method" "$url" "$(cat)" >> "$FAKE_DIR/log"
cp "$FAKE_DIR/$method.json" "$out"
if [ -f "$FAKE_DIR/$method.exit" ]; then exit "$(cat "$FAKE_DIR/$method.exit")"; fi
cat "$FAKE_DIR/$method.status"
"""

SH = shutil.which("sh") or "/bin/sh"
CAT = shutil.which("cat") or "/bin/cat"
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    fake = tmp_path / "fake"
    (fake / "bin").mkdir(parents=True)
    curl = fake / "bin" / "curl"
    curl.write_text(FAKE_CURL)
    curl.chmod(0o755)
    path = f"{fake / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    return {"PATH": path, "FAKE_DIR": str(fake), "TMPDIR": str(tmp_path)}


def _answer(env: dict[str, str], method: str, status: int, body: object) -> None:
    fake = Path(env["FAKE_DIR"])
    (fake / f"{method}.json").write_text(json.dumps(body))
    (fake / f"{method}.status").write_text(str(status))


def _token_file(tmp_path: Path) -> Path:
    path = tmp_path / "state" / "agent-a.token"
    path.parent.mkdir(mode=0o700)
    path.write_text(OLD + "\n")
    path.chmod(0o600)
    return path


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [SH, str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30
    )


def _log(env: dict[str, str]) -> str:
    log = Path(env["FAKE_DIR"]) / "log"
    return log.read_text() if log.exists() else ""


def test_not_due_yet_changes_nothing(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    later = datetime.now(UTC) + timedelta(days=20)
    _answer(env, "GET", 200, {"expires_at": _iso(later), "renewable_from": _iso(later)})
    done = _run(env, URL, str(token))
    assert done.returncode == 0, done.stderr
    assert token.read_text() == OLD + "\n"
    assert "POST" not in _log(env)


def test_a_token_without_an_end_is_left_alone(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    _answer(env, "GET", 200, {"expires_at": None, "renewable_from": None})
    assert _run(env, URL, str(token)).returncode == 0
    assert "POST" not in _log(env)


def test_a_due_token_is_renewed_privately(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    past = datetime.now(UTC) - timedelta(days=1)
    _answer(
        env,
        "GET",
        200,
        {"expires_at": _iso(past + timedelta(days=30)), "renewable_from": _iso(past)},
    )
    _answer(env, "POST", 201, {"id": "t2", "token": NEW, "expires_at": "2027-03-22T10:00:00+00:00"})
    done = _run(env, URL, str(token))
    assert done.returncode == 0, done.stderr
    assert token.read_text() == NEW + "\n"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert sorted(p.name for p in token.parent.iterdir()) == ["agent-a.token"]
    log = _log(env)
    assert f"POST {URL}/api/core/token/rotate Authorization: Bearer {OLD}" in log
    # The token travels on standard input only: never on a command line, never printed.
    argv = (Path(env["FAKE_DIR"]) / "argv").read_text()
    assert "/api/core/token/rotate" in argv
    assert OLD not in argv
    assert NEW not in argv
    assert OLD not in done.stdout + done.stderr
    assert NEW not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("status", "body"),
    [(409, {"detail": "only a valid token can be renewed"}), (401, {"detail": "unauthorised"})],
)
def test_a_refused_renewal_fails_and_keeps_the_file(
    tmp_path: Path, env: dict[str, str], status: int, body: object
) -> None:
    token = _token_file(tmp_path)
    past = _iso(datetime.now(UTC) - timedelta(days=1))
    _answer(env, "GET", 200, {"expires_at": past, "renewable_from": past})
    _answer(env, "POST", status, body)
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert token.read_text() == OLD + "\n"
    assert sorted(p.name for p in token.parent.iterdir()) == ["agent-a.token"]


def test_an_unknown_token_fails(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    _answer(env, "GET", 401, {"detail": "unauthorised"})
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert "401" in done.stderr


def _due(env: dict[str, str]) -> None:
    past = _iso(datetime.now(UTC) - timedelta(days=1))
    _answer(env, "GET", 200, {"expires_at": past, "renewable_from": past})


def _kept(token: Path) -> list[Path]:
    return [p for p in token.parent.iterdir() if p.name != token.name]


@pytest.mark.parametrize("new", ["", "two\nlines", None])
def test_an_answer_without_a_usable_token_is_kept(
    tmp_path: Path, env: dict[str, str], new: str | None
) -> None:
    token = _token_file(tmp_path)
    _due(env)
    _answer(env, "POST", 201, {"token": new})
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert token.read_text() == OLD + "\n"
    [kept] = _kept(token)
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert str(kept) in done.stderr
    assert "mvd operator renew" in done.stderr


@pytest.mark.parametrize(
    ("tool", "script"),
    [
        ("mv", "exit 1"),
        ("cat", f'case "$1" in *.new.*) ;; *) exec {CAT} "$@" ;; esac'),
    ],  # the rename fails; the file reads back empty
)
def test_the_new_token_survives_a_failed_write(
    tmp_path: Path, env: dict[str, str], tool: str, script: str
) -> None:
    token = _token_file(tmp_path)
    _due(env)
    _answer(env, "POST", 201, {"token": NEW, "expires_at": "2027-03-22T10:00:00+00:00"})
    broken = Path(env["FAKE_DIR"]) / "bin" / tool
    broken.write_text(f"#!/bin/sh\n{script}\n")
    broken.chmod(0o755)
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert token.read_text() == OLD + "\n"
    [kept] = _kept(token)
    assert json.loads(kept.read_text())["token"] == NEW
    assert NEW not in done.stdout + done.stderr


def test_a_lost_answer_to_the_renewal_says_what_to_do(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    _due(env)
    fake = Path(env["FAKE_DIR"])
    (fake / "POST.json").write_text("")
    (fake / "POST.status").write_text("000")
    (fake / "POST.exit").write_text("28")
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert "mvd operator renew" in done.stderr
    assert _kept(token) == []


def test_a_gateway_error_on_the_renewal_says_what_to_do(
    tmp_path: Path, env: dict[str, str]
) -> None:
    token = _token_file(tmp_path)
    _due(env)
    _answer(env, "POST", 502, {"detail": "bad gateway"})
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert token.read_text() == OLD + "\n"
    assert "mvd operator renew" in done.stderr


def test_a_stopped_run_leaves_nothing_behind(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    curl = Path(env["FAKE_DIR"]) / "bin" / "curl"
    curl.write_text("#!/bin/sh\nkill -TERM $SCRIPT_PID\n")
    wrapper = f'export SCRIPT_PID=$$; exec "{SH}" "{SCRIPT}" "$@"'
    done = subprocess.run(
        [SH, "-c", wrapper, "sh", URL, str(token)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 143
    assert _kept(token) == []


def test_mvd_unreachable_changes_nothing(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    _due(env)
    (Path(env["FAKE_DIR"]) / "GET.exit").write_text("7")
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert "cannot be reached" in done.stderr
    assert "POST" not in _log(env)
    assert _kept(token) == []


@pytest.mark.parametrize("body", ["<html></html>", "", "{}", '{"renewable_from": "soon"}'])
def test_an_unreadable_answer_is_not_due(tmp_path: Path, env: dict[str, str], body: str) -> None:
    token = _token_file(tmp_path)
    _due(env)
    (Path(env["FAKE_DIR"]) / "GET.json").write_text(body)
    done = _run(env, URL, str(token))
    assert done.returncode == 1
    assert "cannot be read" in done.stderr
    assert "POST" not in _log(env)


def test_a_symlink_is_refused(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(token)
    done = _run(env, URL, str(link))
    assert done.returncode == 1
    assert "symlink" in done.stderr
    assert _log(env) == ""


def test_only_https(tmp_path: Path, env: dict[str, str]) -> None:
    token = _token_file(tmp_path)
    done = _run(env, "http://mvd.example.test", str(token))
    assert done.returncode == 2
    assert _log(env) == ""


def test_the_units_use_the_script() -> None:
    service = (ROOT / "examples" / "systemd" / "mvd-token-renew@.service").read_text()
    timer = (ROOT / "examples" / "systemd" / "mvd-token-renew@.timer").read_text()
    assert "ExecStart=/usr/local/bin/renew-mvd-token https://" in service
    assert "Type=oneshot" in service
    assert "NoNewPrivileges=yes" in service
    assert "OnCalendar=daily" in timer
    assert "Persistent=true" in timer
