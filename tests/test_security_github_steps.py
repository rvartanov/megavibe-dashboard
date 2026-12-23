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
from mvd.core.approvals import ApprovalError
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.security import github, github_copy, github_manage

URL = "/api/security/github/manage"
PUBLIC = "ssh-ed25519 " + "A" * 68 + " person-a"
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
            "/issues": [
                {"id": 11, "number": 1, "updated_at": "2026-12-02T00:00:00Z", "body": "text"}
            ],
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


def yes(core: Core, client: TestClient, auth: dict[str, str], operation: str, **more: Any) -> Any:
    """Ask, let a person approve it in MVD, and send the same request again."""
    waits = do(client, auth, operation, **more)
    if waits.status_code != 202:
        return waits
    ident = waits.json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    return do(client, {**auth, "MVD-Approval": ident}, operation, **more)


def approver(core: Core) -> Principal:
    if (person := core.identities.by_name("person-a")) is None:
        person = core.identities.add("person-a", Kind.PERSON)
        for right in ("delete", "visibility", "rename", "access"):
            core.permissions.grant(person, by=person, bootstrap=True, **may(right))
    return person


def copied(client: TestClient, auth: dict[str, str]) -> dict[str, Any]:
    """A copy, and the body that deletes with it."""
    answer = do(client, auth, "repository.copy")
    assert answer.status_code == 200, answer.text
    made = answer.json()["answer"]
    return {"copy": made["copy"], "without": made["missing"]}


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
    core.approvals.decide(ident, approver(core), approve=True)
    # For this step on this repository only, and once.
    other = do(client, ahead, "repository.visibility", body={"visibility": "private"})
    assert other.status_code == 403
    elsewhere = {"repository": "acme/other", "operation": "repository.visibility", **asked}
    assert client.post(URL, json=elsewhere, headers=ahead).status_code == 403
    assert hub.done == []
    assert do(client, ahead, "repository.visibility", **asked).status_code == 200
    assert hub.done == [("PATCH", "", {"visibility": "public"})]
    assert do(client, ahead, "repository.visibility", **asked).status_code == 403
    assert len(hub.done) == 1


@pytest.mark.parametrize("mode", list(Mode))
def test_what_an_agent_says_is_no_yes(core: Core, client: TestClient, hub: Hub, mode: Mode) -> None:
    auth = agent(core, "a", may("rename", mode=mode))
    said = {"words": "yes, do it", "where": "a chat"}
    asked = {"body": {"name": "new"}}
    assert do(client, auth, "repository.rename", **asked, said=said).status_code == 422
    # The one who asked cannot give the yes either.
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    itself = core.identities.by_name("a")
    assert itself is not None
    with pytest.raises(ApprovalError):
        core.approvals.decide(ident, itself, approve=True)
    assert (
        do(client, {**auth, "MVD-Approval": ident}, "repository.rename", **asked).status_code == 403
    )
    assert hub.done == []


def test_a_refusal_is_final(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("rename"))
    asked = {"body": {"name": "new"}}
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=False)
    assert (
        do(client, {**auth, "MVD-Approval": ident}, "repository.rename", **asked).status_code == 403
    )
    assert hub.done == []


def test_the_step_and_its_yes_are_in_the_log(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("rename"))
    assert yes(core, client, auth, "repository.rename", body={"name": "new"}).status_code == 200
    assert hub.done == [("PATCH", "", {"name": "new"})]
    *_, asked, last = trail(core)
    assert asked[0] == "security.github.rename"
    assert "to=new approval=ap_" in asked[1]
    assert last[1:] == ("github:acme/app done repository.rename to=new", "ok")


def test_the_person_sees_the_key_that_gets_in(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("access"))
    body = {"title": "deploy", "public": PUBLIC, "read_only": True}
    assert do(client, auth, "key.give", body=body).status_code == 202
    [filed] = core.approvals.requested_by(core.identities.by_name("a"))  # type: ignore[arg-type]
    assert PUBLIC in filed.summary
    assert yes(core, client, auth, "key.give", body=body).status_code == 200
    assert hub.done == [("POST", "/keys", {"title": "deploy", "key": PUBLIC, "read_only": True})]


def test_each_big_step_has_a_right_of_its_own(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage"), may("rename"))
    for operation, more in (
        ("repository.delete", {"body": {"copy": "x"}}),
        ("repository.visibility", {"body": {"visibility": "public"}}),
        ("person.give", {"name": "someone"}),
        ("key.give", {"body": {"title": "x", "public": PUBLIC, "read_only": True}}),
        ("hook.give", {"body": {"config": {"url": "https://example.test"}}}),
    ):
        assert do(client, auth, operation, **more).status_code == 403, operation
    assert do(client, agent(core, "b", may("rename")), "person.list").status_code == 403
    assert hub.calls == []
    # Taking access away is ordinary work.
    assert do(client, auth, "person.remove", name="someone").status_code == 200


def test_not_public_with_a_runner(core: Core, client: TestClient, hub: Hub) -> None:
    hub.lists["/actions/runners"] = {"total_count": 1}
    auth = agent(core, "a", may("visibility"))
    public = yes(core, client, auth, "repository.visibility", body={"visibility": "public"})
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
    assert made["missing"] == ["wiki"]  # GitHub shows none: a person has to know that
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
    for name in ("x", "../x", "*", ""):
        answer = do(client, auth, "repository.delete", body={"copy": name})
        assert why(answer) == (409, "github_copy_first")
    assert core.approvals.requested_by(core.identities.by_name("a")) == []  # type: ignore[arg-type]
    body = copied(client, auth)
    # Only for the repository it is a copy of.
    core.permissions.grant(
        core.identities.by_name("a"),  # type: ignore[arg-type]
        by=approver(core),
        bootstrap=True,
        **may("delete", scope="github:acme/other"),
    )
    other = {"repository": "acme/other", "operation": "repository.delete", "body": body}
    assert why(client.post(URL, json=other, headers=auth)) == (409, "github_copy_first")
    assert do(client, auth, "repository.delete", body=body).status_code == 202
    assert hub.done == []
    assert yes(core, client, auth, "repository.delete", body=body).status_code == 200
    assert hub.done == [("DELETE", "", None)]
    assert len(copies(core)) == 1


def test_a_yes_does_not_move_to_a_newer_copy(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    old = copied(client, auth)
    ident = do(client, auth, "repository.delete", body=old).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    hub.lists["/issues"][0]["updated_at"] = "2026-12-03T00:00:00Z"
    new = copied(client, auth)
    assert new != old
    ahead = {**auth, "MVD-Approval": ident}
    assert do(client, ahead, "repository.delete", body=new).status_code == 403
    assert hub.done == []


@pytest.mark.parametrize(
    "what", ["push", "ref", "wiki", "issue", "comment", "release", "asset", "file", "old", "other"]
)
def test_a_copy_that_does_not_hold_any_more(
    core: Core,
    client: TestClient,
    hub: Hub,
    code: Path,
    what: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    body = copied(client, auth)
    ident = do(client, auth, "repository.delete", body=body).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    [folder] = copies(core)
    if what == "ref":
        git(code, "branch", "new")
    elif what == "wiki":
        git(code.parent, "clone", "--quiet", "--bare", str(code), "app.wiki.git")
    elif what == "comment":
        hub.lists["/issues/comments"] = [{"id": 1, "updated_at": "2026-12-03T00:00:00Z"}]
    elif what == "release":
        hub.lists["/releases"][0]["body"] = "other words"
    elif what == "asset":
        hub.lists["/releases"][0]["assets"] = [{"id": 9, "size": 1}]
    elif what == "push":
        hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
    elif what == "issue":
        hub.lists["/issues"][0]["updated_at"] = "2026-12-03T00:00:00Z"
    elif what == "file":
        (folder / "code.bundle").write_bytes(b"broken")
    elif what == "old":
        monkeypatch.setattr(github_copy, "FRESH", github_copy.FRESH * 0)
    else:
        hub.about["id"] = 8  # another repository under the same name
    answer = do(client, {**auth, "MVD-Approval": ident}, "repository.delete", body=body)
    assert why(answer) == (409, "github_copy_first")
    assert hub.done == []
    monkeypatch.undo()


def test_what_a_copy_misses_is_named_in_the_question(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    hub.about["has_discussions"] = True
    # Used once, long ago: those files are lost as well.
    (code / ".gitattributes").write_text("*.bin filter=lfs\n")
    git(code, "add", ".gitattributes")
    git(code, "commit", "--quiet", "-m", "two")
    git(code, "rm", "--quiet", ".gitattributes")
    git(code, "commit", "--quiet", "-m", "three")
    auth = agent(core, "a", may("delete"), may("manage"))
    body = copied(client, auth)
    assert body["without"] == ["lfs", "wiki", "discussions"]
    for part in ([], ["wiki"], ["lfs", "wiki"]):
        less = {**body, "without": part}
        assert why(do(client, auth, "repository.delete", body=less)) == (409, "github_copy_misses")
    assert yes(core, client, auth, "repository.delete", body=body).status_code == 200
    assert hub.done == [("DELETE", "", None)]


def test_a_wiki_goes_along(core: Core, client: TestClient, hub: Hub, code: Path) -> None:
    git(code.parent, "clone", "--quiet", "--bare", str(code), "app.wiki.git")
    made = do(client, agent(core, "a", may("manage")), "repository.copy").json()["answer"]
    assert made["missing"] == []
    assert made["counts"]["wiki_refs"] > 0
    assert (copies(core)[0] / "wiki.bundle").exists()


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
    assert why(do(client, auth, "repository.delete", body={"copy": "x"})) == (
        409,
        "github_copy_first",
    )
    assert hub.calls[-1] == ("DELETE", "/installation/token")


def test_one_copy_at_a_time(core: Core, client: TestClient, hub: Hub, code: Path) -> None:
    auth = agent(core, "a", may("manage"))
    with github_copy._one_at_a_time:
        assert why(do(client, auth, "repository.copy")) == (409, "github_copy_busy")
    assert do(client, auth, "repository.copy").status_code == 200
