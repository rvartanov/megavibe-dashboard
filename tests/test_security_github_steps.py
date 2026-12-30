"""The big steps at GitHub (ADR 0002, decision 9): a person's yes for each one, and a whole copy
before a repository goes. GitHub is a stand-in, git is real; every name is synthetic."""

from __future__ import annotations

import base64
import json
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_security_github import ORIGIN, PEM, TOKEN, FakeGithub, agent, build, may, trail

from mvd.app import create_app
from mvd.core.approvals import ApprovalError
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Mode
from mvd.security import github, github_copy, github_manage
from mvd.security.web import ManageRequest, github_manage_one

URL = "/api/security/github/manage"
SAID = {"words": "yes, do it", "where": "project chat, 23-12-2026 16:15"}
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
            "has_issues": True,
            "forks_count": 0,
            "temp_clone_token": "never-kept",
        }
        self.lists: dict[str, Any] = {
            "/issues": [
                {"id": 11, "number": 1, "updated_at": "2026-12-02T00:00:00Z", "body": "text"}
            ],
            "/pulls": [{"id": 12, "number": 2, "updated_at": "2026-12-02T00:00:00Z"}],
            "/pulls/2/reviews": [{"id": 5}],
            "/releases": [{"id": 3}],
            "/releases/3/assets": [{"id": 4, "size": 5}],
            "/actions/runners": {"total_count": 0},
        }
        self.file = b"files"
        self.redirects = False
        self.ids: list[int] = []
        self.fails: int | str | None = None
        self.answers: Any = None
        self.issues_gone: tuple[str, ...] = ()
        self.where = STORAGE
        self.done: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.endswith(".githubusercontent.com"):
            assert "authorization" not in request.headers
            if self.redirects:
                return httpx.Response(302, headers={"location": STORAGE})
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
            if self.fails == "no answer":
                raise httpx.ReadTimeout("made up")
            if self.fails:
                return httpx.Response(int(self.fails))
            if self.answers is not None:
                return httpx.Response(201, json=self.answers)
            return httpx.Response(204)
        if not below:
            ident = self.ids.pop(0) if self.ids else self.about["id"]
            return httpx.Response(200, json={**self.about, "id": ident})
        if below == "/releases/assets/4":
            return httpx.Response(302, headers={"location": self.where})
        if below in self.issues_gone:
            return httpx.Response(410, json={"message": "Issues are disabled for this repo"})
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
    asks = github_manage.OPERATIONS[operation].asks
    if asks and operation != github_manage.DELETE:
        body = {"repository_id": 7, **body}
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
    assert hub.done == []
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


@pytest.mark.parametrize(
    ("operation", "more"),
    [
        ("repository.visibility", {"body": {"visibility": "public"}}),
        ("repository.rename", {"body": {"name": "new"}}),
        ("person.give", {"name": "someone"}),
        ("person.remove", {"name": "someone"}),
    ],
)
@pytest.mark.parametrize("said", [None, SAID])
def test_a_yes_is_for_the_repository_not_for_its_name(
    core: Core, client: TestClient, hub: Hub, operation: str, more: dict[str, Any], said: Any
) -> None:
    right = github_manage.OPERATIONS[operation].asks
    assert right is not None
    auth = agent(core, "a", may(right.rpartition(".")[2]))
    in_mvd = operation == "person.give" or more.get("body") == {"visibility": "public"}
    if in_mvd:
        said = None  # it does not count for this step at all
    # Without the number nobody is asked; the refusal says it.
    unnamed = do(client, auth, operation, repository_id=None, said=said, **more)
    assert why(unnamed) == (409, "github_id_first")
    assert unnamed.json()["detail"]["message"].endswith(": 7")
    who = core.identities.by_name("a")
    assert who is not None
    assert core.approvals.requested_by(who) == []
    ident = do(client, auth, operation, **more).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    # Now another repository has the name.
    hub.about["id"] = 8
    ahead = {**auth, "MVD-Approval": ident}
    assert why(do(client, ahead, operation, **more)) == (409, "github_id_first")
    if not in_mvd:
        assert why(do(client, auth, operation, said=SAID, **more)) == (409, "github_id_first")
    assert do(client, ahead, operation, repository_id=8, **more).status_code == 403
    assert hub.done == []
    # The yes was not used up, and still holds for the one it was for.
    hub.about["id"] = 7
    assert do(client, ahead, operation, **more).status_code == 200
    assert len(hub.done) == 1


def test_another_repository_at_the_last_moment(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("rename"))
    hub.ids = [7, 8]  # as asked before the yes is used, another one right before the step
    answer = do(client, auth, "repository.rename", body={"name": "new"}, said=SAID)
    assert why(answer) == (409, "github_id_first")
    assert hub.done == []


@pytest.mark.parametrize("said", [None, SAID])
@pytest.mark.parametrize("right", ["write", "manage", "rename"])
def test_a_new_name_with_rights_on_it_is_refused(
    core: Core, client: TestClient, hub: Hub, said: Any, right: str
) -> None:
    auth = agent(core, "a", may("rename"))
    agent(core, "b", {**may(right), "scope": "github:acme/new"})
    answer = do(client, auth, "repository.rename", body={"name": "New"}, said=said)
    assert why(answer) == (409, "github_name_granted")
    assert hub.done == []
    who = core.identities.by_name("a")
    assert who is not None
    assert core.approvals.requested_by(who) == []  # nobody was asked


def test_an_exception_on_the_old_name_is_not_left_behind(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("rename"))
    other = core.identities.add("b", Kind.AGENT)
    given = {**may("write"), "scope": "github:acme"}
    old = core.permissions.grant(
        other, by=other, bootstrap=True, **given, excluded=("github:acme/app",)
    )
    asked = {"body": {"name": "new"}, "said": SAID}
    answer = do(client, auth, "repository.rename", **asked)
    assert why(answer) == (409, "github_name_excepted")
    assert hub.done == []
    core.permissions.revoke(old.id, by=approver(core))
    both = ("github:acme/app", "github:acme/new")
    core.permissions.grant(other, by=other, bootstrap=True, **given, excluded=both)
    assert do(client, auth, "repository.rename", **asked).status_code == 200


def test_a_letter_that_only_looks_plain_is_refused(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("rename"))
    answer = do(client, auth, "repository.rename", body={"name": "boo\u212a"}, said=SAID)
    assert answer.status_code == 400
    assert not hub.done


def test_rights_that_come_after_the_yes_stop_it_too(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("rename"))
    asked = {"body": {"name": "new"}}
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    other = core.identities.add("b", Kind.AGENT)
    given = {**may("write"), "scope": "github:acme/new"}
    grant = core.permissions.grant(other, by=other, bootstrap=True, **given)
    ahead = {**auth, "MVD-Approval": ident}
    assert why(do(client, ahead, "repository.rename", **asked)) == (409, "github_name_granted")
    assert hub.done == []
    # The yes was not used up.
    core.permissions.revoke(grant.id, by=approver(core))
    assert do(client, ahead, "repository.rename", **asked).status_code == 200


def test_a_name_may_change_its_capitals_and_a_right_for_all_is_no_hindrance(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("rename"))
    agent(core, "b", {**may("write"), "scope": "github:acme"})
    for name in ("App", "new"):
        answer = do(client, auth, "repository.rename", body={"name": name}, said=SAID)
        assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("code", [500, None])
def test_one_yes_never_runs_twice(
    core: Core, client: TestClient, hub: Hub, code: int | None
) -> None:
    auth = agent(core, "a", may("rename"))
    asked = {"body": {"name": "new"}}
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    ahead = {**auth, "MVD-Approval": ident}
    hub.fails = code or "no answer"
    assert why(do(client, ahead, "repository.rename", **asked)) == (502, "github_unsure")
    hub.fails = None
    assert do(client, ahead, "repository.rename", **asked).status_code == 403
    assert hub.done == [("PATCH", "", {"name": "new"})]


def test_what_can_be_seen_before_does_not_use_up_the_yes(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("rename"))
    asked = {"body": {"name": "new"}}
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    ahead = {**auth, "MVD-Approval": ident}
    holds, hub.holds = hub.holds, {"metadata": "read"}
    assert why(do(client, ahead, "repository.rename", **asked)) == (502, "github_no_permission")
    assert trail(core)[-1][1:] == (
        "github:acme/app asked repository.rename to=new github_no_permission",
        "failed",
    )
    hub.holds = holds
    assert do(client, ahead, "repository.rename", **asked).status_code == 200


def test_a_deletion_that_nobody_checked_is_not_done(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    body = copied(client, auth)
    ident = do(client, auth, "repository.delete", body=body).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    ahead = {**auth, "MVD-Approval": ident}
    # The right arrives between the check and the step.
    monkeypatch.setattr(core.permissions, "allowed", lambda *_: False)
    assert do(client, ahead, "repository.delete", body=body).status_code == 409
    assert hub.done == []


def test_an_approval_to_delete_outlives_a_look_that_fails(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    body = copied(client, auth)
    ident = do(client, auth, "repository.delete", body=body).json()["detail"]["approval"]
    core.approvals.decide(ident, approver(core), approve=True)
    ahead = {**auth, "MVD-Approval": ident}
    holds, hub.holds = hub.holds, {"metadata": "read"}
    assert do(client, ahead, "repository.delete", body=body).status_code == 502
    hub.holds = holds
    assert do(client, ahead, "repository.delete", body=body).status_code == 200
    assert do(client, ahead, "repository.delete", body=body).status_code == 403
    assert hub.done == [("DELETE", "", None)]


def test_the_one_who_asks_cannot_say_yes_in_mvd(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("rename"))
    asked = {"body": {"name": "new"}}
    ident = do(client, auth, "repository.rename", **asked).json()["detail"]["approval"]
    itself = core.identities.by_name("a")
    assert itself is not None
    with pytest.raises(ApprovalError):
        core.approvals.decide(ident, itself, approve=True)
    ahead = {**auth, "MVD-Approval": ident}
    assert do(client, ahead, "repository.rename", **asked).status_code == 403
    assert hub.done == []


@pytest.mark.parametrize("mode", [Mode.FREE, Mode.REPORT])
def test_a_yes_from_elsewhere_is_written_down(
    core: Core, client: TestClient, hub: Hub, mode: Mode
) -> None:
    auth = agent(core, "a", may("rename", mode=mode))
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
    assert do(client, auth, "person.remove", name="someone", said=SAID).status_code == 202
    assert hub.done == []


@pytest.mark.parametrize("mode", list(Mode))
@pytest.mark.parametrize(
    ("right", "operation", "more"),
    [
        ("delete", "repository.delete", {"body": {"copy": "x"}}),
        ("visibility", "repository.visibility", {"body": {"visibility": "public"}}),
        ("access", "person.give", {"name": "someone"}),
        (
            "access",
            "key.give",
            {"body": {"title": "deploy", "public": PUBLIC, "read_only": True}},
        ),
        ("access", "hook.give", {"body": {"config": {"url": "https://example.test"}}}),
        ("access", "hook.change", {"number": 5, "body": {"active": False}}),
    ],
)
def test_what_is_hard_to_undo_takes_the_yes_in_mvd(
    core: Core,
    client: TestClient,
    hub: Hub,
    mode: Mode,
    right: str,
    operation: str,
    more: dict[str, Any],
) -> None:
    auth = agent(core, "a", may(right, mode=mode))
    assert why(do(client, auth, operation, said=SAID, **more)) == (400, "yes_only_in_mvd")
    assert hub.calls == []
    assert core.approvals.requested_by(core.identities.by_name("a")) == []  # type: ignore[arg-type]
    assert trail(core)[-1][2] == "denied"
    if operation != "repository.delete":
        assert do(client, auth, operation, **more).status_code == 202


def test_making_private_may_be_said_elsewhere(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("visibility"))
    asked = {"body": {"visibility": "private"}, "said": SAID}
    assert do(client, auth, "repository.visibility", **asked).status_code == 200
    assert hub.done == [("PATCH", "", {"visibility": "private"})]


@pytest.mark.parametrize(
    "words", [" ", "ok \u202eon", "ok\n", 'yes" approved-by=person-a', "a=b", "\\"]
)
def test_words_cannot_look_like_the_log(
    core: Core, client: TestClient, hub: Hub, words: str
) -> None:
    auth = agent(core, "a", may("rename"))
    for said in ({**SAID, "words": words}, {**SAID, "where": words + "   "}):
        answer = do(client, auth, "repository.rename", body={"name": "new"}, said=said)
        assert answer.status_code == 422
    assert hub.calls == []


def test_a_deletion_goes_around_nothing(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    asked = {"body": {"copy": "x"}}
    assert why(do(client, auth, "repository.delete", **asked)) == (409, "github_copy_first")
    body = copied(client, auth)
    less = {**body, "without": []}
    answer = do(client, auth, "repository.delete", body=less)
    assert why(answer) == (409, "github_copy_misses")
    hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
    answer = do(client, auth, "repository.delete", body=body)
    assert why(answer) == (409, "github_copy_first")
    assert do(client, agent(core, "b"), "repository.delete", body=body).status_code == 403
    assert hub.done == []


def test_never_on_an_instruction_or_with_a_narrowed_token(core: Core, hub: Hub) -> None:
    agent(core, "a", may("rename"))
    who = core.identities.by_name("a")
    assert who is not None
    wanted = ManageRequest.model_validate(
        {
            "repository": "acme/app",
            "operation": "repository.rename",
            "body": {"name": "new"},
            "said": SAID,
        }
    )
    for one in (
        replace(who, via="person:person-a instruction=x"),
        replace(who, restriction=Restriction(("security.github.manage",))),
    ):
        with pytest.raises(HTTPException) as refused:
            github_manage_one(core, one, wanted)
        assert refused.value.status_code == 403
    assert hub.calls == []


def test_over_mcp_the_same_yes(core: Core, client: TestClient, hub: Hub) -> None:
    auth = {
        **agent(core, "a", may("rename")),
        "Accept": "application/json, text/event-stream",
    }

    def rpc(method: str, **params: Any) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return client.post("/mcp", json=body, headers=auth).json()["result"]

    # A role with only this right finds the tool too.
    assert "github_manage" in [t["name"] for t in rpc("tools/list")["tools"]]
    step = {
        "repository": "acme/app",
        "repository_id": 7,
        "operation": "repository.rename",
        "body": {"name": "new"},
    }

    def call(**more: Any) -> Any:
        return rpc("tools/call", name="github_manage", arguments={**step, **more})

    call()
    [filed] = core.approvals.requested_by(core.identities.by_name("a"))  # type: ignore[arg-type]
    call(mvd_approval=filed.id)
    assert hub.done == []
    core.approvals.decide(filed.id, approver(core), approve=True)
    call(mvd_approval=filed.id, body={"name": "other"})
    # Over the API it is another request.
    ahead = {**auth, "MVD-Approval": filed.id}
    assert do(client, ahead, "repository.rename", body={"name": "new"}).status_code == 403
    assert hub.done == []
    call(mvd_approval=filed.id)
    call(mvd_approval=filed.id)
    assert hub.done == [("PATCH", "", {"name": "new"})]
    call(body={"name": "newer"}, said=SAID)
    assert hub.done[1:] == [("PATCH", "", {"name": "newer"})]
    assert len(core.approvals.reports()) == 1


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


@pytest.mark.parametrize(
    ("operation", "target", "path"),
    [
        ("person.remove", {"name": "someone"}, "/collaborators/someone"),
        ("invitation.remove", {"number": 3}, "/invitations/3"),
        ("key.remove", {"number": 4}, "/keys/4"),
        ("hook.remove", {"number": 5}, "/hooks/5"),
    ],
)
def test_taking_access_away_takes_a_yes(
    core: Core, client: TestClient, hub: Hub, operation: str, target: dict[str, Any], path: str
) -> None:
    ordinary = agent(core, "a", may("manage"))
    assert do(client, ordinary, operation, **target).status_code == 403
    auth = agent(core, "b", may("access"))
    assert do(client, auth, operation, **target).status_code == 202
    assert hub.done == []
    assert yes(core, client, auth, operation, **target).status_code == 200
    assert hub.done == [("DELETE", path, None)]
    assert do(client, auth, operation, **target, said=SAID).status_code == 200


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        (
            "https://hooks.example.test/T1/made-up-part?x=made-up-part",
            "https://hooks.example.test/…",
        ),
        ("https://made-up-part@example.test:8443/", "https://example.test/…"),
        ("https://[made-up-part", "…"),
    ],
)
def test_the_address_of_a_webhook_stays_short(
    core: Core, client: TestClient, hub: Hub, address: str, shown: str
) -> None:
    config = {"url": address, "content_type": "json", "secret": "********"}
    hub.lists["/hooks"] = [{"id": 5, "events": ["push"], "config": config}, {"id": 6}]
    answer = do(client, agent(core, "a", may("manage")), "hook.list")
    assert "made-up-part" not in answer.text
    first, second = answer.json()["answer"]
    assert first == {
        "id": 5,
        "events": ["push"],
        "config": {"url": shown, "content_type": "json"},
    }
    assert second == {"id": 6}


def test_the_answer_to_a_new_webhook_is_short_too(core: Core, client: TestClient, hub: Hub) -> None:
    config = {"url": "https://example.test/made-up-part", "content_type": "json"}
    hub.answers = {"id": 5, "config": {**config, "token": "made-up-part"}}
    auth = agent(core, "a", may("access"))
    answer = yes(core, client, auth, "hook.give", body={"config": config})
    assert answer.json()["answer"] == {
        "id": 5,
        "config": {"url": "https://example.test/…", "content_type": "json"},
    }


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
    for name in ("x", "..", "acme__app"):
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
    "what",
    [
        "push",
        "ref",
        "wiki",
        "issue",
        "comment",
        "release",
        "asset",
        "review",
        "discussions",
        "issues off",
        "fork",
        "file",
        "old",
        "other",
    ],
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
    elif what == "review":
        hub.lists["/pulls"][0]["updated_at"] = "2026-12-03T00:00:00Z"
    elif what == "discussions":
        hub.about["has_discussions"] = True
    elif what == "issues off":
        hub.about["has_issues"] = False
    elif what == "fork":
        hub.about["forks_count"] = 1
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


@pytest.mark.parametrize("wiki", [False, True])
def test_files_kept_elsewhere_are_named_also_without_their_setting(
    core: Core, client: TestClient, hub: Hub, code: Path, wiki: bool
) -> None:
    """Whoever pushed can have the setting for git LFS on their own computer only."""
    if wiki:
        git(code.parent, "clone", "--quiet", str(code), "app.wiki.git")
    where = code.parent / "app.wiki.git" if wiki else code
    (where / "film.bin").write_text(f"{github_copy.LFS_POINTER}\noid sha256:00\nsize 5\n")
    git(where, "add", "film.bin")
    git(where, "commit", "--quiet", "-m", "two")
    without = copied(client, agent(core, "a", may("manage")))["without"]
    assert without == (["lfs"] if wiki else ["lfs", "wiki"])


def test_a_fork_that_comes_while_the_copy_begins_is_named(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marks = github_copy.marks

    def later(*args: Any) -> dict[str, Any]:
        hub.about["forks_count"] = 1
        return marks(*args)

    monkeypatch.setattr(github_copy, "marks", later)
    assert "forks" in copied(client, agent(core, "a", may("manage")))["without"]


def test_a_copy_from_before_it_looked_this_well_does_not_count(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    auth = agent(core, "a", may("manage"), may("delete"))
    body = copied(client, auth)
    file = copies(core)[0] / "about.json"
    about = json.loads(file.read_text())
    del about["looked"]
    file.write_text(json.dumps(about))
    assert why(do(client, auth, "repository.delete", body=body)) == (409, "github_copy_first")
    assert copied(client, auth)["copy"] != body["copy"]


def test_only_an_unfinished_copy_of_mvd_is_cleared(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    root = core.store.path.parent / github_copy.DIRECTORY
    kept, left = (
        root / "my files__archive__20261201T000000000000.part",
        root / "acme__app__20261201T000000000000.part",
    )
    for one in (root, kept, left):
        one.mkdir(mode=0o700)
    copied(client, agent(core, "a", may("manage")))
    assert kept.exists()
    assert not left.exists()


@pytest.mark.parametrize("gone", [False, True])
def test_what_is_switched_off_or_goes_along_is_named(
    core: Core, client: TestClient, hub: Hub, code: Path, gone: bool
) -> None:
    hub.issues_gone = ("/issues",) if gone else ()
    hub.about |= {"has_issues": False, "forks_count": 2}
    auth = agent(core, "a", may("manage"))
    assert copied(client, auth)["without"] == ["wiki", "issues", "forks"]
    hub.about |= {"has_issues": True, "private": False}  # public forks stay
    if gone:  # GitHub contradicts itself: no copy, rather than one without the issues
        assert why(do(client, auth, "repository.copy")) == (502, "github_copy_failed")
        return
    assert copied(client, auth)["without"] == ["wiki"]


def test_comments_that_cannot_be_read_make_no_copy(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    hub.about["has_issues"] = False
    hub.issues_gone = ("/issues/comments",)  # those of pull requests are among them
    copy = do(client, agent(core, "a", may("manage")), "repository.copy")
    assert why(copy) == (502, "github_copy_failed")


def test_a_push_while_the_copy_is_checked_is_seen(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = agent(core, "a", may("delete"), may("manage"))
    body = copied(client, auth)
    files, marks = github_copy._files, github_copy.marks

    def slow(folder: Path) -> dict[str, str]:
        git(code, "branch", "meanwhile")
        return files(folder)

    with monkeypatch.context() as patch:
        patch.setattr(github_copy, "_files", slow)
        answer = do(client, auth, "repository.delete", body=body)
        assert why(answer) == (409, "github_copy_first")
    git(code, "branch", "-D", "meanwhile")

    def late(*args: Any) -> dict[str, Any]:
        found = marks(*args)
        hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
        return found

    monkeypatch.setattr(github_copy, "marks", late)
    answer = do(client, auth, "repository.delete", body=body)
    assert why(answer) == (409, "github_copy_first")
    assert hub.done == []


def test_the_token_is_not_on_the_command_line(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real = subprocess.run

    def watched(args: list[str], **more: Any) -> Any:
        seen.extend(args)
        return real(args, **more)

    monkeypatch.setattr(subprocess, "run", watched)
    copied(client, agent(core, "a", may("manage")))
    login = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert seen
    assert not [one for one in seen if TOKEN in one or login in one]


def test_a_wiki_goes_along(core: Core, client: TestClient, hub: Hub, code: Path) -> None:
    git(code.parent, "clone", "--quiet", "--bare", str(code), "app.wiki.git")
    made = do(client, agent(core, "a", may("manage")), "repository.copy").json()["answer"]
    assert made["missing"] == []
    assert made["counts"]["wiki_refs"] > 0
    assert (copies(core)[0] / "wiki.bundle").exists()


@pytest.mark.parametrize("what", ["size", "elsewhere", "again", "list", "git", "room"])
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
    elif what == "again":
        hub.redirects = True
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


def _aged(folder: Path, days: float) -> Path:
    """The same copy, made earlier: its date and so its name."""
    about = json.loads((folder / "about.json").read_text())
    made = datetime.now(UTC) - timedelta(days=days)
    about["made_at"] = made.isoformat()
    (folder / "about.json").write_text(json.dumps(about))
    return folder.rename(folder.with_name(github_copy._name(about["repository"], made)))


def test_a_copy_goes_after_ninety_days(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    github_copy.tidy(core)  # nothing there yet
    auth = agent(core, "a", may("manage"))
    copied(client, auth)
    hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
    copied(client, auth)
    old, new = copies(core)
    old, new = _aged(old, 90.01), _aged(new, 89.99)
    before = len(trail(core))
    github_copy.tidy(core)
    assert copies(core) == [new]
    [entry] = trail(core)[before:]
    assert entry == (
        "security.github.manage",
        f"github:acme/app copy={old.name} goes after 90 days",
        "ok",
    )


@pytest.mark.parametrize("about", ["", "[]", "{}", '{"made_at": "2020-01-01"}', None])
def test_what_does_not_say_its_age_stays(core: Core, about: str | None) -> None:
    folder = core.store.path.parent / github_copy.DIRECTORY / "acme__app__20200101T000000000000"
    folder.mkdir(parents=True, mode=0o700)
    if about is not None:
        (folder / "about.json").write_text(about)
    (folder / "code.bundle").write_text("x")
    github_copy.tidy(core)
    assert (folder / "code.bundle").exists()


def test_a_link_among_the_copies_is_not_followed(
    core: Core, client: TestClient, hub: Hub, code: Path, tmp_path: Path
) -> None:
    copied(client, agent(core, "a", may("manage")))
    folder = _aged(copies(core)[0], 100)
    outside = folder.rename(tmp_path / "outside")
    folder.symlink_to(outside)
    github_copy.tidy(core)
    assert (outside / "about.json").exists()


def test_what_a_stopped_round_left_goes_at_the_next(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied(client, agent(core, "a", may("manage")))
    folder = _aged(copies(core)[0], 100)

    def stops(_: Path) -> None:
        raise OSError("made up")

    with monkeypatch.context() as patch:
        patch.setattr("mvd.security.github_copy.shutil.rmtree", stops)
        github_copy.tidy(core)
    assert [f.name for f in copies(core)] == [f".leaving-mvd-{folder.name}"]
    assert trail(core)[-1][1].startswith("github:acme/app copy=")
    github_copy.tidy(core)
    assert copies(core) == []


def test_no_line_says_that_a_copy_went_while_its_place_is_taken(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    copied(client, agent(core, "a", may("manage")))
    folder = _aged(copies(core)[0], 100)
    # A file: a round does not clear it, as a directory that cannot be removed.
    folder.with_name(github_copy.LEAVING + folder.name).write_text("x")
    before = trail(core)
    github_copy.tidy(core)
    assert folder.is_dir()
    assert trail(core) == before


def test_not_while_a_copy_is_being_made(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    copied(client, agent(core, "a", may("manage")))
    folder = _aged(copies(core)[0], 100)
    with github_copy._one_at_a_time:
        github_copy.tidy(core)
    assert copies(core) == [folder]


def test_what_a_person_keeps_or_put_there_stays(
    core: Core, client: TestClient, hub: Hub, code: Path
) -> None:
    copied(client, agent(core, "a", may("manage")))
    folder = _aged(copies(core)[0], 100)
    names = (f"{folder.name}.old", f"{folder.name}-keep", f"keep-{folder.name}")
    kept = [folder.with_name(name) for name in names]
    for one in kept:
        shutil.copytree(folder, one)
    note = folder.with_name("notes.old")
    note.write_text("x")
    github_copy.tidy(core)
    assert copies(core) == sorted([*kept, note])


def test_no_copy_goes_without_a_line_and_one_does_not_stop_the_rest(
    core: Core, client: TestClient, hub: Hub, code: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = agent(core, "a", may("manage"))
    copied(client, auth)
    hub.about["pushed_at"] = "2026-12-03T00:00:00Z"
    copied(client, auth)
    first, second = copies(core)
    first, second = _aged(first, 100), _aged(second, 100)
    append = core.audit.append

    def once(actor: str, action: str, target: str, outcome: str) -> Any:
        if first.name in target:
            raise sqlite3.OperationalError("database is locked")
        return append(actor, action, target, outcome)

    with monkeypatch.context() as patch:
        patch.setattr(core.audit, "append", once)
        github_copy.tidy(core)
    assert copies(core) == [first]
    github_copy.tidy(core)
    assert copies(core) == []
