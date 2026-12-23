"""A copy of a whole repository, on the server's own disk, before it may be deleted (ADR 0002,
first connection, decision 9).

``code.bundle`` holds every branch, tag and pull request with their history (a git bundle:
``git clone code.bundle`` gives it back), ``wiki.bundle`` the wiki, the JSON files what people
wrote, ``assets/`` the files of releases, and ``about.json``, written last, what is in it, with a
SHA-256 of each file. What GitHub shows nobody (the values of secrets) or what this does not read is
named under ``missing``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mvd.core.paths import ensure_private_dir
from mvd.security.github import Github, GithubError, Reader

DIRECTORY = "repository-copies"
ABOUT = "about.json"
# A copy this old no longer counts for deleting; one that is not up to date never does.
FRESH = timedelta(days=7)
GIT_SECONDS = 900
MAX_PAGES = 1000
SPARE = 2 * 1024**3  # stays free on the disk
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
# Tests clone from a directory instead.
REMOTE, PROTOCOL, NOT_THERE = "https://github.com", "https", b"not found"

# File -> list at GitHub, below the repository.
_LISTS = {
    "issues.json": "/issues?state=all",
    "issue-comments.json": "/issues/comments?sort=created",
    "pulls.json": "/pulls?state=all",
    "review-comments.json": "/pulls/comments?sort=created",
    "commit-comments.json": "/comments?",
    "labels.json": "/labels?",
    "milestones.json": "/milestones?state=all",
    "releases.json": "/releases?",
}
# A path below the repository: GitHub's code and its answer.
Get = Callable[[str], tuple[int, Any]]

_one_at_a_time = threading.Lock()


def _incomplete(why: str) -> GithubError:
    return GithubError("github_copy_failed", f"no copy made: {why}")


def _get(get: Get, path: str) -> Any:
    code, answer = get(path)
    if code != 200:
        raise _incomplete(f"GitHub answered {code} for {path.partition('?')[0] or 'the settings'}")
    return answer


def _all(get: Get, path: str) -> list[Any]:
    found: list[Any] = []
    joint = "" if path.endswith("?") else "&"
    for page in range(1, MAX_PAGES + 1):
        some = _get(get, f"{path}{joint}per_page=100&page={page}")
        if not isinstance(some, list):
            raise _incomplete("GitHub's answer cannot be read")
        found += some
        if len(some) < 100:
            return found
    raise _incomplete("a list is too long")


def marks(get: Get) -> dict[str, Any]:
    """What tells whether a repository is still as it was: itself, its last push and its last
    change to an issue or a pull request."""
    about = _get(get, "")
    newest = _get(get, "/issues?state=all&sort=updated&direction=desc&per_page=1")
    if not isinstance(about, dict) or not isinstance(newest, list) or not about.get("id"):
        raise GithubError("github_unavailable", "GitHub's answer cannot be read")
    return {
        "id": about["id"],
        "pushed_at": about.get("pushed_at"),
        "issue_updated_at": newest[0].get("updated_at") if newest else None,
    }


def _git(home: Path, token: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    """git without anyone's settings, hooks or stored passwords; the token is not in its command
    line, which others on the machine can see."""
    binary = shutil.which("git", path=SYSTEM_PATH)
    if not binary:
        raise _incomplete("git is not on the server")
    login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    settings = {
        "protocol.allow": "never",
        f"protocol.{PROTOCOL}.allow": "always",
        "http.followRedirects": "false",
        "http.https://github.com/.extraheader": f"Authorization: Basic {login}",
    }
    env = {
        "PATH": SYSTEM_PATH,
        "HOME": str(home),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": str(len(settings)),
    }
    for number, (key, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{number}": key, f"GIT_CONFIG_VALUE_{number}": value}
    try:
        return subprocess.run(  # noqa: S603 - fixed arguments, absolute binary, no shell
            [binary, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_SECONDS,
            check=False,
            env=env,
            cwd=home,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise _incomplete("git did not finish") from None


def _bundle(work: Path, token: str, name: str, to: Path) -> tuple[int, bool] | None:
    """Every ref of a repository in one file: their number and whether git LFS is in use. None
    when GitHub has no such repository (a wiki nobody wrote in)."""
    bare = work / to.stem
    done = _git(work, token, "clone", "--quiet", "--mirror", f"{REMOTE}/{name}.git", str(bare))
    if done.returncode:
        if NOT_THERE in done.stderr.lower():
            return None
        raise _incomplete("git could not read the code")

    def ask(*args: str, wrong: str) -> list[str]:
        out = _git(work, token, "-C", str(bare), *args)
        if out.returncode:
            raise _incomplete(wrong)
        return out.stdout.decode("utf-8", "replace").splitlines()

    listed = ask("for-each-ref", "--format=%(objectname) %(refname)", wrong="the code has no list")
    if not listed:
        return 0, False
    ask("fsck", "--connectivity-only", "--no-dangling", wrong="the code is not whole")
    ask("bundle", "create", "--quiet", str(to), "--all", wrong="the code does not fit in a file")
    ask("bundle", "verify", "--quiet", str(to), wrong="the file with the code is not whole")
    inside = ask("bundle", "list-heads", str(to), wrong="the file with the code is not whole")
    if not set(listed) <= set(inside):
        raise _incomplete("the file with the code misses a branch")
    heads = [r.partition(" ")[2] for r in listed if r.partition(" ")[2].startswith("refs/heads/")]
    lfs = False
    for head in heads:
        found = _git(
            work, token, "-C", str(bare), "grep", "-q", "filter=lfs", head, "--", "*.gitattributes"
        )
        if found.returncode not in (0, 1):
            raise _incomplete("the code cannot be searched")
        lfs = lfs or found.returncode == 0
    return len(listed), lfs


def _sum(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _files(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): _sum(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name != ABOUT
    }


def _fill(read: Reader, folder: Path, work: Path, name: str) -> dict[str, Any]:
    """Write everything into ``folder``; what ``about.json`` says of it."""
    settings = _get(read.get, "")
    # From before the copy: what changes meanwhile makes it one that no longer counts.
    before = marks(read.get)
    size = settings.get("size")
    room = shutil.disk_usage(folder).free
    if room < SPARE + 3 * 1024 * (size if isinstance(size, int) else 0):
        raise _incomplete("the server's disk has too little room")
    counts: dict[str, int] = {}
    missing = []

    def write(file: str, what: Any) -> None:
        (folder / file).write_text(json.dumps(what, ensure_ascii=False, indent=1), "utf-8")

    settings.pop("temp_clone_token", None)
    write("settings.json", settings)
    lists = {file: _all(read.get, path) for file, path in _LISTS.items()}
    lists["reviews.json"] = [
        {"pull": pull["number"], "reviews": found}
        for pull in lists["pulls.json"]
        if (found := _all(read.get, f"/pulls/{int(pull['number'])}/reviews?"))
    ]
    for file, found in lists.items():
        write(file, found)
        counts[file.removesuffix(".json")] = len(found)
    code = _bundle(work, read.token, name, folder / "code.bundle")
    if code is None:
        raise _incomplete("git cannot find the code")
    counts["refs"], lfs = code
    if lfs:
        missing.append("lfs")
    if settings.get("has_wiki"):
        wiki = _bundle(work, read.token, f"{name}.wiki", folder / "wiki.bundle")
        counts["wiki_refs"] = wiki[0] if wiki else 0
    if settings.get("has_discussions"):
        missing.append("discussions")
    counts["assets"] = 0
    for release in lists["releases.json"]:
        for asset in _all(read.get, f"/releases/{int(release['id'])}/assets?"):
            ensure_private_dir(folder / "assets")
            number, length = int(asset["id"]), int(asset["size"])
            if shutil.disk_usage(folder).free < SPARE + length:
                raise _incomplete("the server's disk has too little room")
            read.download(f"/releases/assets/{number}", folder / "assets" / str(number), length)
            counts["assets"] += 1
    return {"marks": before, "counts": counts, "missing": missing}


def _found(root: Path, name: str) -> tuple[Path, dict[str, Any]] | None:
    """The newest copy of a repository that is whole and not too old."""
    best: tuple[Path, dict[str, Any]] | None = None
    for file in root.glob(f"*/{ABOUT}"):
        try:
            about = json.loads(file.read_text("utf-8"))
            made = datetime.fromisoformat(about["made_at"])
            if about["repository"] != name or made < datetime.now(UTC) - FRESH:
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if best is None or about["made_at"] > best[1]["made_at"]:
            best = (file.parent, about)
    return best


def _shown(folder: Path, about: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "copy": folder.name,
        "made_at": about["made_at"],
        "counts": about["counts"],
        "missing": about["missing"],
    }


def ready(data: Path, owner: str, name: str, without: Any) -> tuple[Path, dict[str, Any]]:
    """The copy that deleting may rest on, or :class:`GithubError`: ask it before a person is
    asked, so nobody says yes to what cannot be done."""
    found = _found(data / DIRECTORY, f"{owner}/{name}")
    if found is None:
        raise GithubError("github_copy_first", "make a copy first: repository.copy")
    missing = found[1]["missing"]
    if sorted(without or []) != sorted(missing):
        raise GithubError(
            "github_copy_misses",
            f"name in body.without what the copy does not hold: {json.dumps(missing)}",
        )
    return found


def still_good(get: Get, copy: tuple[Path, dict[str, Any]]) -> None:
    """Right before deleting: the files are as they were written, the repository as copied."""
    folder, about = copy
    if marks(get) != about["marks"]:
        raise GithubError(
            "github_copy_first", "the repository changed after the copy: make a new one"
        )
    try:
        whole = _files(folder) == about["files"]
    except OSError:
        whole = False
    if not whole:
        raise GithubError("github_copy_first", "the copy is damaged: make a new one")


def make(hub: Github, data: Path, owner: str, name: str) -> dict[str, Any]:
    """Copy a repository, or answer with the copy there is when nothing changed since."""
    full = f"{owner}/{name}"
    if not _one_at_a_time.acquire(blocking=False):
        raise GithubError("github_copy_busy", "another copy is being made: ask again later")
    try:
        root = ensure_private_dir(data / DIRECTORY)
        with hub.copying(owner, name) as read:
            if (there := _found(root, full)) is not None:
                try:
                    still_good(read.get, there)
                    return _shown(*there)
                except GithubError as exc:
                    if exc.code != "github_copy_first":
                        raise
            now = datetime.now(UTC)
            # ``.part`` until it is whole; what a stopped server left of one goes.
            for old in root.glob("*.part"):
                shutil.rmtree(old, ignore_errors=True)
            folder = root / f"{owner}__{name}__{now:%Y%m%dT%H%M%S}"
            part = ensure_private_dir(root / f"{folder.name}.part")
            try:
                with tempfile.TemporaryDirectory(dir=part) as work:
                    about = _fill(read, part, Path(work), full)
                about |= {"repository": full, "made_at": now.isoformat(), "files": _files(part)}
                (part / ABOUT).write_text(json.dumps(about, indent=1), "utf-8")
                part.rename(folder)
            except BaseException as exc:
                shutil.rmtree(part, ignore_errors=True)
                if isinstance(exc, (OSError, KeyError, TypeError, ValueError)):
                    raise _incomplete("it could not be written or read") from None
                raise
            return _shown(folder, about)
    finally:
        _one_at_a_time.release()
