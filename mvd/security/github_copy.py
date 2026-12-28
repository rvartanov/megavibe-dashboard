"""A copy of a whole repository, on the server's own disk, before it may be deleted (ADR 0002,
first connection, decision 9).

``code.bundle`` holds every branch, tag and pull request with their history (a git bundle:
``git clone code.bundle`` gives it back), ``wiki.bundle`` the wiki, the JSON files what people
wrote, ``assets/`` the files of releases, and ``about.json``, written last, what is in it, with a
SHA-256 of each file. What this
repository has or may have and the copy does not hold is named under ``missing``; what no copy ever
holds (the values of secrets, for one) is in ``docs/domains/security.md``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mvd.core.context import Core
from mvd.core.paths import ensure_private_dir
from mvd.security.actions import GITHUB_MANAGE
from mvd.security.github import Github, GithubError, Reader, scope_of

DIRECTORY = "repository-copies"
ABOUT = "about.json"
# A copy this old no longer counts for deleting; one that is not up to date never does.
FRESH = timedelta(days=7)
# After this a copy goes by itself: the maintainer chose it, as long as GitHub can bring a deleted
# repository back.
KEEP = timedelta(days=90)
# In front of the name of a copy on its way out; what a stopped round left goes at the next.
LEAVING = ".leaving-mvd-"
# A copy that MVD was still making (:func:`_name`), not a directory a person called ``.part``.
UNFINISHED = re.compile(r"[A-Za-z0-9-]+__[A-Za-z0-9._-]+__\d{8}T\d{12}\.part")
# How a copy looks for what it misses; one that looked less well no longer counts for deleting.
LOOKED = 2
# The first line of what git LFS leaves in the code in place of a file.
LFS_POINTER = "version https://git-lfs.github.com/spec/v1"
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
# What of a list tells that it changed; not what changes by itself, like a download count.
_TELLS = {
    "/releases?": ("id", "tag_name", "name", "body", "draft", "prerelease"),
    "/labels?": ("id", "name", "color", "description"),
    "/milestones?state=all": ("id", "updated_at"),
    "/comments?": ("id", "updated_at"),
}
_ITSELF = ("id", "pushed_at", "private", "has_issues", "has_wiki", "has_discussions")
# Lists that can be long: their last change says enough.
_LAST = ("/issues?state=all&", "/pulls?state=all&", "/issues/comments?", "/pulls/comments?")
# A path below the repository: GitHub's code and its answer.
Get = Callable[[str], tuple[int, Any]]

_one_at_a_time = threading.Lock()
log = logging.getLogger(__name__)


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
        # A short page is not always the last one.
        if not some:
            return found
        found += some
    raise _incomplete("a list is too long")


def _allowing(get: Get, about: Mapping[str, Any]) -> Get:
    """``get``, but a list of issues that GitHub calls gone is empty when they are switched off;
    the copy names them as missing. Not so for comments: those of pull requests are among them."""

    def ask(path: str) -> tuple[int, Any]:
        code, answer = get(path)
        if code == 410 and path.startswith("/issues?") and about.get("has_issues") is False:
            return 200, []
        return code, answer

    return ask


def _digest(what: Any) -> str:
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


def marks(read: Reader, name: str) -> dict[str, Any]:
    """What tells whether a repository is still as it was: itself, every ref of its code and its
    wiki, its releases with their files, and the last change to what people wrote."""
    about = _get(read.get, "")
    if not isinstance(about, dict) or not about.get("id"):
        raise GithubError("github_unavailable", "GitHub's answer cannot be read")
    get = _allowing(read.get, about)
    found: dict[str, Any] = {key: about.get(key) for key in _ITSELF}
    # Private forks go with a private repository, so a new one counts.
    found["forks"] = about.get("forks_count") if about.get("private") else None
    try:
        for path in _LAST:
            last = _get(get, f"{path}sort=updated&direction=desc&per_page=1")
            found[path] = [[one["id"], one["updated_at"]] for one in last]
        for path, keys in _TELLS.items():
            seen = [
                [
                    [one.get(key) for key in keys],
                    [[a["id"], a["size"], a.get("updated_at")] for a in one.get("assets", [])],
                ]
                for one in _all(get, path)
            ]
            found[path] = _digest(seen)
    except (AttributeError, KeyError, TypeError):
        raise GithubError("github_unavailable", "GitHub's answer cannot be read") from None
    with tempfile.TemporaryDirectory() as home:
        found["code"] = _refs(Path(home), read.token, name)
        found["wiki"] = _refs(Path(home), read.token, f"{name}.wiki")
    return found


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


def _refs(home: Path, token: str, name: str) -> str | None:
    """A digest of every ref GitHub has now; None when it shows no such repository."""
    done = _git(home, token, "ls-remote", "--quiet", f"{REMOTE}/{name}.git")
    if done.returncode:
        if NOT_THERE in done.stderr.lower():
            return None
        raise _incomplete("git could not read the code")
    # GitHub makes a trial merge of a pull request again whenever it likes.
    return _digest(
        [
            line
            for line in done.stdout.decode("utf-8", "replace").splitlines()
            if not (line.partition("\t")[2].startswith("refs/pull/") and line.endswith("/merge"))
        ]
    )


def _bundle(work: Path, token: str, name: str, to: Path) -> tuple[int, bool] | None:
    """Every ref of a repository in one file: their number and whether git LFS is in use. None
    when GitHub shows no such repository."""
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
    # In all of the history: files of an old commit are as lost as those of today.
    # The setting for LFS can also be on the computer of whoever pushed: then only what stands in
    # place of the files shows it.
    search = ("log", "--all", "-m", "--no-ext-diff", "--no-textconv", "--format=%H", "-1")
    wrong = "the code cannot be searched"
    lfs = ask(*search, "-Sfilter=lfs", "--", "*.gitattributes", wrong=wrong) or ask(
        *search, f"-S{LFS_POINTER}", wrong=wrong
    )
    return len(listed), bool(lfs)


def _sum(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _files(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): _sum(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name != ABOUT
    }


def _settle(*paths: Path) -> None:
    """On the disk itself, not only in memory: the original may be gone a second later."""
    for path in paths:
        handle = os.open(path, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


def _fill(read: Reader, folder: Path, work: Path, name: str) -> dict[str, Any]:
    """Write everything into ``folder``; what ``about.json`` says of it."""
    settings = _get(read.get, "")
    if not isinstance(settings, dict):
        raise _incomplete("GitHub's answer cannot be read")
    # From before the copy: what changes meanwhile makes it one that no longer counts.
    before = marks(read, name)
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
    get = _allowing(read.get, settings)
    lists = {file: _all(get, path) for file, path in _LISTS.items()}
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
    # GitHub says the same of a wiki that is not there and of one it does not show: a person
    # has to know that there is none.
    wiki = _bundle(work, read.token, f"{name}.wiki", folder / "wiki.bundle")
    counts["wiki_refs"] = wiki[0] if wiki else 0
    if lfs or (wiki and wiki[1]):
        missing.append("lfs")
    if wiki is None:
        missing.append("wiki")
    # As the marks have it, the later look: what they know of must not be left out here.
    if before["has_discussions"]:
        missing.append("discussions")
    if not (settings.get("has_issues") and before["has_issues"]):
        # Switched off hides what was written; it is still there and goes with the repository.
        missing.append("issues")
    if before["forks"]:  # of a private repository only
        missing.append("forks")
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


def _found(root: Path, name: str, copy: object = None) -> tuple[Path, dict[str, Any]] | None:
    """The newest copy of a repository that is whole and not too old, or the one named."""
    best: tuple[Path, dict[str, Any]] | None = None
    for file in root.glob(f"*/{ABOUT}"):
        if (
            file.parent.name.startswith(LEAVING)
            or file.parent.suffix == ".part"
            or copy not in (None, file.parent.name)
        ):
            continue
        try:
            about = json.loads(file.read_text("utf-8"))
            made = datetime.fromisoformat(about["made_at"])
            if (
                about.get("looked") != LOOKED
                or about["repository"] != name
                or made < datetime.now(UTC) - FRESH
            ):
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


def ready(
    data: Path, owner: str, name: str, copy: str, without: Any
) -> tuple[Path, dict[str, Any]]:
    """The copy that deleting may rest on, or :class:`GithubError`: ask it before a person is
    asked, so nobody says yes to what cannot be done. The request names the copy, so the yes is
    for the repository as it was then and not for what takes its name or its place later."""
    found = _found(data / DIRECTORY, f"{owner}/{name}", copy)
    if found is None:
        raise GithubError(
            "github_copy_first", "make a copy first (repository.copy) and name it in body.copy"
        )
    missing = found[1]["missing"]
    if sorted(without or []) != sorted(missing):
        raise GithubError(
            "github_copy_misses",
            f"name in body.without what the copy does not hold: {json.dumps(missing)}",
        )
    return found


def still_good(read: Reader, copy: tuple[Path, dict[str, Any]]) -> None:
    """Right before deleting: the files are as they were written, the repository as copied."""
    folder, about = copy
    try:
        whole = _files(folder) == about["files"]
    except OSError:
        whole = False
    if not whole:
        raise GithubError("github_copy_first", "the copy is damaged: make a new one")
    # Last, because reading a large copy takes minutes.
    if marks(read, about["repository"]) != about["marks"]:
        raise GithubError(
            "github_copy_first", "the repository changed after the copy: make a new one"
        )


def _name(repository: str, made: datetime) -> str:
    """The name MVD gives the directory of a copy."""
    return f"{repository.replace('/', '__')}__{made:%Y%m%dT%H%M%S%f}"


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
                    still_good(read, there)
                    return _shown(*there)
                except GithubError as exc:
                    if exc.code != "github_copy_first":
                        raise
            now = datetime.now(UTC)
            # ``.part`` until it is whole; what a stopped server left of one goes.
            for old in root.glob("*.part"):
                if UNFINISHED.fullmatch(old.name) and not old.is_symlink():
                    shutil.rmtree(old, ignore_errors=True)
            folder = root / _name(full, now)
            part = ensure_private_dir(root / f"{folder.name}.part")
            try:
                with tempfile.TemporaryDirectory(dir=part) as work:
                    about = _fill(read, part, Path(work), full)
                about |= {
                    "looked": LOOKED,
                    "repository": full,
                    "made_at": now.isoformat(),
                    "files": _files(part),
                }
                (part / ABOUT).write_text(json.dumps(about, indent=1), "utf-8")
                _settle(*part.rglob("*"), part)
                part.rename(folder)
                _settle(root)
            except BaseException as exc:
                shutil.rmtree(part, ignore_errors=True)
                if isinstance(exc, (OSError, KeyError, TypeError, ValueError)):
                    raise _incomplete("it could not be written or read") from None
                raise
            return _shown(folder, about)
    finally:
        _one_at_a_time.release()


def tidy(core: Core) -> None:
    """The round of the server, hourly: copies older than :data:`KEEP` go. What does not say how
    old it is stays, for a person to look at."""
    root = core.store.path.parent / DIRECTORY
    if not root.is_dir() or not _one_at_a_time.acquire(blocking=False):
        return
    try:
        for folder in sorted(root.iterdir()):
            try:
                _tidy_one(core, folder)
            except Exception:  # one copy must not stop the others
                log.exception("a copy of a repository could not be removed: %s", folder.name)
    finally:
        _one_at_a_time.release()


def _tidy_one(core: Core, folder: Path) -> None:
    if folder.is_symlink() or not folder.is_dir():
        return
    if folder.name.startswith(LEAVING):
        shutil.rmtree(folder)
        return
    if folder.suffix == ".part":  # being made, or for the next copy to clear
        return
    try:
        about = json.loads((folder / ABOUT).read_text("utf-8"))
        made = datetime.fromisoformat(about["made_at"])
        old = made < datetime.now(UTC) - KEEP
        ours = folder.name == _name(about["repository"], made)
        scope = scope_of(*about["repository"].split("/"))
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        log.warning("a copy of a repository cannot be read, so it stays: %s", folder.name)
        return
    # One that a person gave another name is theirs and stays.
    if old and ours:
        leaving = folder.with_name(LEAVING + folder.name)
        if os.path.lexists(leaving):
            raise FileExistsError(leaving.name)  # the log must not say that this one went
        # Written down first: nothing goes without it.
        target = f"{scope} copy={folder.name} goes after {KEEP.days} days"
        core.audit.append("system:mvd", GITHUB_MANAGE, target, "ok")
        shutil.rmtree(folder.rename(leaving))
