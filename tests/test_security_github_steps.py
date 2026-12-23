"""The big steps at GitHub (ADR 0002, decision 9): a person's yes for each one, and a whole copy
before a repository goes. GitHub is a stand-in, git is real; every name is synthetic."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_security_github import ORIGIN, PEM, TOKEN, FakeGithub, agent, build, may, trail

from mvd.app import create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.security import github, github_copy, github_manage

URL = "/api/security/github/manage"
SAID = {"words": "yes, delete it", "where": "project chat, 23-12-2026 16:15"}
STORAGE = "https://release-assets.githubusercontent.com/one?sig=x"


class Hub(FakeGithub):
    """A repository with an issue, a pull request, a release and settings that can change."""

    def __init__(self) -> None:
        super().__init__()
        self.holds = {"metadata": "read", "contents": "read", "pull_requests": "read"}
        self.holds |= github_manage.NEEDS
        self.about: dict[str, Any] = {
            "id": 7,
            "private": True,
            "pushed_at": "2026-12-01T00:00:00Z",
            "size": 1,
            "has_wiki": True,
            "temp_clone_token": "never-kept",
        }
        self.lists: dict[str, Any] = {
            "/issues": [{"number": 1, "updated_at": "2026-12-02T00:00:00Z", "body": "text"}],
            "/pulls": [{"number": 2}],
            "/pulls/2/reviews": [{"id": 5}],
            "/releases": [{"id": 3}],
            "/releases/3/assets": [{"id": 4, "size": 5}],
            "/actions/runners": {"total_count": 0},
        }
        self.file = b"files"
        self.where = STORAGE
        self.done: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.endswith(".githubusercontent.com"):
            assert "authorization" not in request.headers
            return httpx.Response(200, content=self.file)
        base = "/repos/acme/app"
        path = request.url.path
        if not path.startswith(base) or path.endswith("/installation"):
            return super().__call__(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        below = path.removeprefix(base)
        if request.method != "GET":
            body = json.loads(request.content) if request.content else None
            self.done.append((request.method, below, body))
            return httpx.Response(204)
        if not below:
            return httpx.Response(200, json=self.about)
        if below == "/releases/assets/4":
            return httpx.Response(302, headers={"location": self.where})
        found = self.lists.get(below, [])
        if isinstance(found, list) and request.url.params.get("page", "1") != "1":
            found = []
        return httpx.Response(200, json=found)


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    fake = Hub()
    monkeypatch.setattr(github, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def git(where: Path, *args: str) -> str:
    who = {f"GIT_{role}_{what}": "a@example.test" for role in ("AUTHOR", "COMMITTER")
           for what in ("NAME", "EMAIL")}  # fmt: skip
    env = {**os.environ, **who, "GIT_CONFIG_GLOBAL": os.devnull}
    out = subprocess.run(["git", *args], cwd=where, env=env, check=True, capture_output=True)  # noqa: S607
    return out.stdout.decode().strip()


@pytest.fixture
def code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The code of acme/app, with a branch and a pull request; no wiki."""
    where = tmp_path / "remote" / "acme" / "app.git"
    where.mkdir(parents=True)
    git(where, "init", "--quiet", "--initial-branch=main")
    (where / "a.txt").write_text("one")
    git(where, "add", "a.txt")
    git(where, "commit", "--quiet", "-m", "one")
    git(where, "branch", "other")
    git(where, "update-ref", "refs/pull/2/head", "HEAD")
    monkeypatch.setattr(github_copy, "REMOTE", f"file://{tmp_path}/remote")
    monkeypatch.setattr(github_copy, "PROTOCOL", "file")
    monkeypatch.setattr(github_copy, "NOT_THERE", b"not appear to be a git repository")
    monkeypatch.setattr(github_copy, "SPARE", 0)
    return where


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build(tmp_path)
    built.settings.save(github.APP_ID, 12345, "nobody")
    built.settings.save(github.KEY, PEM, "nobody")
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core, hub: Hub) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=ORIGIN) as running:
        yield running


def do(client: TestClient, auth: dict[str, str], operation: str, **more: Any) -> Any:
    body = {"repository": "acme/app", "operation": operation, **more}
    return client.post(URL, json=body, headers=auth)


def why(answer: Any) -> tuple[int, str]:
    return answer.status_code, answer.json()["detail"]["code"]


def copies(core: Core) -> list[Path]:
    root = core.store.path.parent / github_copy.DIRECTORY
    return sorted(root.iterdir()) if root.exists() else []


# -- the yes -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(Mode))
def test_without_a_yes_it_waits_in_mvd_whatever_the_mode(
    core: Core, client: TestClient, hub: Hub, mode: Mode
) -> None:
    auth = agent(core, "a", may("visibility", mode=mode))
    asked = {"body": {"visibility": "public"}}
    waits = do(client, auth, "repository.visibility", **asked)
    assert waits.status_code == 202
    assert hub.calls == []
    ident = waits.json()["detail"]["approval"]
    [filed] = core.approvals.requested_by(core.identities.by_name("a"))  # type: ignore[arg-type]
    assert '"public"' in filed.summary
    assert "acme/app" in filed.summary

    # Not yet: the number of the question is no yes.
    ahead = {**auth, "MVD-Approval": ident}
    assert do(client, ahead, "repository.visibility", **asked).status_code == 403
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, **may("visibility"))
    core.approvals.decide(ident, person, approve=True)
    # For this step only, and once.
    other = do(client, ahead, "repository.visibility", body={"visibility": "private"})
    assert other.status_code == 403
    assert do(client, ahead, "repository.visibility", **asked).status_code == 200
    assert hub.done == [("PATCH", "", {"visibility": "public"})]
    assert do(client, ahead, "repository.visibility", **asked).status_code == 403
    assert len(hub.done) == 1


def test_a_yes_from_elsewhere_is_written_down(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("rename"))
    assert do(client, auth, "repository.rename", body={"name": "new"}, said=SAID).status_code == 200
    assert hub.done == [("PATCH", "", {"name": "new"})]
    first, last = trail(core)
    assert first[0] == "security.github.rename"
    for part in ("to=new", SAID["words"], SAID["where"]):
        assert part in first[1]
    assert last[1:] == ("github:acme/app done repository.rename to=new", "ok")
    [report] = core.approvals.reports()
    assert SAID["where"] in str(report["target"])


def test_a_grant_can_leave_it_to_mvd_only(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("access", mode=Mode.APPROVE))
    assert do(client, auth, "person.give", name="someone", said=SAID).status_code == 202
    assert hub.calls == []


def test_each_big_step_has_a_right_of_its_own(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage"), may("rename"))
    for operation, more in (
        ("repository.delete", {}),
        ("repository.visibility", {"body": {"visibility": "public"}}),
        ("person.give", {"name": "someone"}),
        ("key.give", {"body": {"title": "x", "key": "y", "read_only": True}}),
        ("hook.give", {"body": {"config": {"url": "https://example.test"}}}),
    ):
        assert do(client, auth, operation, **more, said=SAID).status_code == 403, operation
    assert do(client, agent(core, "b", may("rename")), "person.list").status_code == 403
    assert hub.calls == []
    # Taking access away is ordinary work.
    assert do(client, auth, "person.remove", name="someone").status_code == 200


def test_not_public_with_a_runner(core: Core, client: TestClient, hub: Hub) -> None:
    hub.lists["/actions/runners"] = {"total_count": 1}
    auth = agent(core, "a", may("visibility"))
    public = do(client, auth, "repository.visibility", body={"visibility": "public"}, said=SAID)
    assert why(public) == (502, "github_public_runner")
    assert hub.done == []


# -- the copy ----------------------------------------------------------------------------------


def test_a_copy_holds_everything_and_gives_it_back(
    core: Core, client: TestClient, hub: Hub, code: Path, tmp_path: Path
) -> None:
    auth = agent(core, "a", may("manage"))
    answer = do(client, auth, "repository.copy")
    assert answer.status_code == 200, answer.text
    made = answer.json()["answer"]
    assert made["missing"] == []
    assert made["counts"] | {"refs": 3, "issues": 1, "assets": 1, "wiki_refs": 0} == made["counts"]
    [folder] = copies(core)
    assert folder.name == made["copy"]
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "assets" / "4").read_bytes() == b"files"
    assert json.loads((folder / "reviews.json").read_text()) == [
        {"pull": 2, "reviews": [{"id": 5}]}
    ]
    everything = b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())
    assert TOKEN.encode() not in everything
    assert b"never-kept" not in everything
    git(tmp_path, "clone", "--quiet", "--mirror", str(folder / "code.bundle"), "back")
    assert git(tmp_path / "back", "rev-parse", "refs/pull/2/head", "refs/heads/other") == git(
        code, "rev-parse", "HEAD", "HEAD"
    )
    # Nothing changed: the same copy again.
    assert do(client, auth, "repository.copy").json()["answer"]["copy"] == folder.name
    assert copies(core) == [folder]


def test_deleting_needs_a_copy_before_anyone_is_asked(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    assert why(do(client, auth, "repository.delete")) == (409, "github_copy_first")
    assert core.approvals.requested_by(core.identities.by_name("a")) == []  # type: ignore[arg-type]
    assert do(client, auth, "repository.copy").status_code == 200
    assert do(client, auth, "repository.delete").status_code == 202
    assert hub.done == []
    assert do(client, auth, "repository.delete", said=SAID).status_code == 200
    assert hub.done == [("DELETE", "", None)]
    assert len(copies(core)) == 1


@pytest.mark.parametrize("what", ["push", "issue", "file", "old", "other"])
def test_a_copy_that_does_not_hold_any_more(
    core: Core,
    client: TestClient,
    hub: Hub,
    code: Path,
    what: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    assert do(client, auth, "repository.copy").status_code == 200
    [folder] = copies(core)
    if what == "push":
        hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
    elif what == "issue":
        hub.lists["/issues"][0]["updated_at"] = "2026-12-03T00:00:00Z"
    elif what == "file":
        (folder / "code.bundle").write_bytes(b"broken")
    elif what == "old":
        monkeypatch.setattr(github_copy, "FRESH", github_copy.FRESH * 0)
    else:
        hub.about["id"] = 8  # another repository under the same name
    answer = do(client, auth, "repository.delete", said=SAID)
    assert why(answer) == (409, "github_copy_first")
    assert hub.done == []
    monkeypatch.undo()


def test_what_a_copy_misses_is_named_in_the_question(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    hub.about["has_discussions"] = True
    (code / ".gitattributes").write_text("*.bin filter=lfs\n")
    git(code, "add", ".gitattributes")
    git(code, "commit", "--quiet", "-m", "two")
    auth = agent(core, "a", may("delete"), may("manage"))
    assert do(client, auth, "repository.copy").json()["answer"]["missing"] == ["lfs", "discussions"]
    assert why(do(client, auth, "repository.delete", said=SAID)) == (409, "github_copy_misses")
    without = {"without": ["discussions", "lfs"]}
    assert do(client, auth, "repository.delete", body=without, said=SAID).status_code == 200
    assert hub.done == [("DELETE", "", None)]


@pytest.mark.parametrize("what", ["size", "elsewhere", "list", "git", "room"])
def test_half_a_copy_is_no_copy(
    core: Core,
    client: TestClient,
    hub: Hub,
    code: Path,
    what: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if what == "size":
        hub.file = b"file"
    elif what == "elsewhere":
        hub.where = "https://example.test/x"
    elif what == "list":
        hub.lists["/labels"] = {"not": "a list"}
    elif what == "git":
        monkeypatch.setattr(github_copy, "REMOTE", "file:///nowhere")
    else:
        monkeypatch.setattr(github_copy, "SPARE", 1 << 62)
    auth = agent(core, "a", may("manage"), may("delete"))
    assert why(do(client, auth, "repository.copy")) == (502, "github_copy_failed")
    assert copies(core) == []
    assert why(do(client, auth, "repository.delete", said=SAID)) == (409, "github_copy_first")
    assert hub.calls[-1] == ("DELETE", "/installation/token")


def test_one_copy_at_a_time(core: Core, client: TestClient, hub: Hub, code: Path) -> None:
    auth = agent(core, "a", may("manage"))
    with github_copy._one_at_a_time:
        assert why(do(client, auth, "repository.copy")) == (409, "github_copy_busy")
    assert do(client, auth, "repository.copy").status_code == 200
