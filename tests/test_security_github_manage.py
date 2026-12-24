"""Managing a repository at GitHub (ADR 0002, decision 8): what is possible, who may, what GitHub
is asked, and that no token and no value leaves. GitHub is a stand-in; every name is synthetic."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_security_github import (
    MCP_HEADERS,
    ORIGIN,
    PEM,
    TOKEN,
    FakeGithub,
    agent,
    build,
    may,
    trail,
)

from mvd.app import create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.security import github, github_manage, web

URL = "/api/security/github/manage"
CODE = "SYNTHETIC-RUNNER-CODE"
SEALED = {"encrypted_value": "c3ludGhldGlj", "key_id": "1"}


class Hub(FakeGithub):
    """Also answers below ``/repos/acme/app``."""

    def __init__(self) -> None:
        super().__init__()
        self.holds = {"metadata": "read", **github_manage.NEEDS}
        self.private: Any = True
        self.done: list[tuple[str, str, Any]] = []
        self.answers: dict[str, httpx.Response | Exception] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        base = "/repos/acme/app"
        if not path.startswith(base) or path.endswith("/installation"):
            return super().__call__(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        self.calls.append((request.method, path))
        below = path.removeprefix(base)
        if request.method == "GET" and not below:
            return httpx.Response(200, json={"private": self.private, "temp_clone_token": "x-y"})
        self.done.append(
            (request.method, below, json.loads(request.content) if request.content else None)
        )
        answer = self.answers.get(below, httpx.Response(204))
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    fake = Hub()
    monkeypatch.setattr(github, "TRANSPORT", httpx.MockTransport(fake))
    return fake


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
    return client.post(
        URL, json={"repository": "acme/app", "operation": operation, **more}, headers=auth
    )


# -- what is possible --------------------------------------------------------------------------


BIG = {
    "repository.delete": "delete",
    "repository.visibility": "visibility",
    "repository.rename": "rename",
    "person.give": "access",
    "key.give": "access",
    "hook.give": "access",
    "hook.change": "access",
    "person.remove": "access",
    "invitation.remove": "access",
    "key.remove": "access",
    "hook.remove": "access",
}


def test_what_cannot_be_undone_or_lets_others_in_takes_a_yes() -> None:
    for name, operation in github_manage.OPERATIONS.items():
        if name in BIG:
            assert operation.asks == f"security.github.{BIG[name]}"
            continue
        if name == "repository.create":  # tests/test_security_github_create.py
            assert operation.own == "security.github.create"
            continue
        assert operation.own is None, name
        assert operation.asks is None, name
        assert not operation.fields & {
            "private",
            "visibility",
            "allow_forking",
            "security_and_analysis",
        }, name
        # Only the settings themselves live at the repository's own address.
        if not operation.path:
            assert operation.method in ("GET", "PATCH")
            assert "name" not in operation.fields
        # Of who gets in, only looking.
        for word in ("collaborators", "/keys", "hooks", "invitations"):
            if word in operation.path:
                assert operation.method == "GET", name
        assert set(operation.needs.values()) <= (
            {"read"} if operation.method == "GET" else {"write"}
        ), name
    for name, operation in github_manage.OPERATIONS.items():
        assert operation.path == "" or operation.path.startswith("/")
        assert "transfer" not in operation.path  # GitHub lets no App do it
        assert operation.must <= operation.fields, name


def test_the_docs_name_every_permission_and_operation() -> None:
    page = Path("docs/domains/security.md").read_text()
    for name in github_manage.OPERATIONS:
        assert f"`{name}`" in page
    adr = Path("docs/adr/0002-connections.md").read_text()
    for permission in github_manage.NEEDS:
        assert f"`{permission}`" in adr


@pytest.mark.parametrize(
    ("operation", "more", "why"),
    [
        ("repository.transfer", {}, "operation is one of"),
        ("runner.list", {"repository_id": 7}, "repository_id is not for"),
        ("repository.create", {"repository_id": 7}, "repository_id is not for"),
        ("repository.create", {"said": {"words": "yes", "where": "a chat"}}, "said is only for"),
        ("repository.create", {"body": {"private": False}}, "private cannot be set"),
        ("repository.create", {"body": {"visibility": "public"}}, "visibility cannot be set"),
        ("repository.create", {"body": {"description": "a\nb"}}, "description is one line"),
        ("repository.create", {"body": {"auto_init": 1}}, "true or false"),
        ("repository.delete", {"body": {"copy": "x"}, "repository_id": 7}, "is not for"),
        ("repository.delete", {}, "needs copy"),
        ("repository.delete", {"body": {"copy": "../x"}}, "name of a copy"),
        ("runner.list", {"said": {"words": "yes", "where": "a chat"}}, "said is only for"),
        ("hook.give", {"body": {"config": {"url": "https://a.test@b.test"}}}, "hides where"),
        ("hook.change", {"number": 1, "body": {"events": "push"}}, "a list of names"),
        ("person.give", {"name": "a", "body": {"permission": 1}}, "a short text"),
        ("repository.delete", {"body": {"copy": "x", "without": "lfs"}}, "a list of names"),
        ("hook.give", {"body": {"config": {"url": "https://a.test/\u202e"}}}, "visible"),
        ("key.give", {"body": {"title": "x", "public": "y", "read_only": True}}, "public SSH key"),
        ("repository.visibility", {"body": {"visibility": "internal"}}, "public or private"),
        ("repository.rename", {"body": {"name": "a/b"}}, "owner/name"),
        ("person.give", {"name": "a/../b"}, "an account"),
        ("key.give", {"body": {"title": "x", "public": "y", "read_only": "no"}}, "true or false"),
        ("hook.give", {"body": {"config": {"url": "http://example.test"}}}, "https"),
        ("hook.give", {"body": {"config": {"insecure_ssl": "1"}}}, "content_type"),
        ("settings.change", {"body": {"private": False}}, "private cannot be set"),
        ("settings.change", {"body": {"visibility": "public"}}, "visibility cannot be set"),
        ("settings.change", {"body": {"description": "x", "name": "y"}}, "name cannot be set"),
        ("settings.change", {}, "needs one of"),
        ("settings.read", {"body": {"a": 1}}, "cannot be set here"),
        ("protection.read", {}, "needs name"),
        ("protection.read", {"name": ".."}, "not a name"),
        ("protection.read", {"name": "a\nb"}, "not a name"),
        ("protection.set", {"name": "main", "body": {"enforce_admins": True}}, "needs required"),
        ("runner.remove", {"number": 0}, "1 or more"),
        ("runner.remove", {"number": 1, "name": "x"}, "no name here"),
        ("secret.set", {"name": "A/../../x", "body": SEALED}, "letters, digits"),
        ("secret.set", {"name": "A", "body": {"value": "plain"}}, "value cannot be set"),
        ("environment.remove", {"environment": "."}, "not a name"),
        (
            "actions.token.set",
            {"body": {"default_workflow_permissions": "write"}},
            "only the safe values",
        ),
        (
            "actions.token.set",
            {"body": {"can_approve_pull_request_reviews": 1}},
            "only the safe values",
        ),
    ],
)
def test_anything_else_is_refused_before_github_is_asked(
    core: Core, client: TestClient, hub: Hub, operation: str, more: dict[str, Any], why: str
) -> None:
    answer = do(client, agent(core, "a", may("manage")), operation, **more)
    assert answer.status_code == 400
    assert why in answer.text
    assert hub.calls == []


def test_a_name_stays_one_part_of_the_address(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage"))
    assert do(client, auth, "protection.read", name="release/1?x#y").status_code == 200
    assert hub.done == [("GET", "/branches/release%2F1%3Fx%23y/protection", None)]


# -- who may -----------------------------------------------------------------------------------


def test_only_a_grant_by_name_on_that_repository(core: Core, client: TestClient, hub: Hub) -> None:
    wide = agent(core, "wide", {"role": "admin"}, {"pattern": "security.*"}, may("workflows"))
    assert do(client, wide, "runner.list").status_code == 403
    other = agent(core, "other", may("manage", "github:acme/other"))
    assert do(client, other, "runner.list").status_code == 403
    assert hub.calls == []
    manager = agent(core, "manager", may("manage"))
    token = {"repository": "acme/app", "access": "read"}
    assert client.post("/api/security/github/token", json=token, headers=manager).status_code == 403


def test_mode_approve_waits_for_a_person(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage", mode=Mode.APPROVE))
    assert do(client, auth, "protection.remove", name="main").status_code == 202
    assert hub.calls == []


def test_never_on_an_instruction(core: Core, client: TestClient, hub: Hub) -> None:
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, **may("manage"))
    acting = core.on_behalf(person.id, "agent:a instruction=x")
    assert acting is not None
    asked = web.ManageRequest.model_validate({"repository": "acme/app", "operation": "runner.list"})
    with pytest.raises(HTTPException) as refused:
        web.github_manage_one(core, acting, asked)
    assert refused.value.status_code == 403
    assert hub.calls == []


def test_a_browser_session_needs_a_fresh_passkey(core: Core, client: TestClient, hub: Hub) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, **may("manage"))
    sid, _, _ = core.sessions.start(core.identities.issue_token(who.id, "t")[0])
    client.cookies.set("__Host-mvd_session", sid)
    assert do(client, {"Origin": ORIGIN}, "runner.list").status_code in (401, 403)
    assert hub.calls == []


# -- what happens ------------------------------------------------------------------------------


def test_it_uses_the_least_and_ends_the_token(core: Core, client: TestClient, hub: Hub) -> None:
    checks = {"strict": True, "contexts": ["tests"]}
    auth = agent(core, "a", may("manage"))
    answer = do(client, auth, "checks.set", name="main", body=checks)
    assert answer.status_code == 200, answer.text
    assert TOKEN not in answer.text
    assert hub.asked == {
        "repositories": ["app"],
        "permissions": {"metadata": "read", "administration": "write"},
    }
    assert hub.done == [("PATCH", "/branches/main/protection/required_status_checks", checks)]
    assert hub.calls[-1] == ("DELETE", "/installation/token")
    assert trail(core) == [
        (
            "security.github.manage",
            f"github:acme/app {word} checks.set name=main fields=contexts,strict",
            "ok",
        )
        for word in ("asked", "done")
    ]


def test_a_code_for_a_runner(core: Core, client: TestClient, hub: Hub) -> None:
    hub.answers["/actions/runners/registration-token"] = httpx.Response(201, json={"token": CODE})
    auth = agent(core, "a", may("manage"))
    answer = do(client, auth, "runner.code")
    assert answer.json()["answer"] == {"token": CODE}
    assert answer.headers["cache-control"] == "no-store"
    assert CODE not in str(trail(core))


@pytest.mark.parametrize("private", [False, None, "true"])
def test_no_runner_for_a_public_repository(
    core: Core, client: TestClient, hub: Hub, private: Any
) -> None:
    hub.private = private
    answer = do(client, agent(core, "a", may("manage")), "runner.code")
    assert answer.json()["detail"]["code"] == "github_public_runner"
    assert hub.done == []


def test_a_secret_arrives_sealed_and_is_not_in_the_log(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("manage"))
    where = {"name": "DEPLOY_KEY", "environment": "production"}
    assert do(client, auth, "environment.secret.set", **where, body=SEALED).status_code == 200
    assert hub.done == [("PUT", "/environments/production/secrets/DEPLOY_KEY", SEALED)]
    assert hub.asked["permissions"] == {"metadata": "read", "environments": "write"}
    assert SEALED["encrypted_value"] not in str(trail(core))


def test_values_nobody_asked_for_are_left_out(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage"))
    assert do(client, auth, "settings.read").json()["answer"] == {"private": True}
    [listed] = [o.path for n, o in github_manage.OPERATIONS.items() if n == "leak.list"]
    hub.answers[listed] = httpx.Response(
        200, json=[{"number": 1, "secret": "leaked-value", "a": {"secret": "x"}}]
    )
    assert do(client, auth, "leak.list").json()["answer"] == [{"number": 1, "a": {}}]


def test_what_the_app_lacks_is_named(core: Core, client: TestClient, hub: Hub) -> None:
    hub.holds = {"metadata": "read", "administration": "read"}
    answer = do(client, agent(core, "a", may("manage")), "runner.code")
    assert answer.status_code == 502
    assert answer.json()["detail"] == {
        "code": "github_no_permission",
        "message": "the App lacks at GitHub: administration (write)",
    }
    assert hub.done == []


@pytest.mark.parametrize(
    ("given", "code"),
    [
        (httpx.Response(422, json={"message": "Invalid\nrequest"}), "github_refused"),
        (httpx.Response(503), "github_unsure"),
        (httpx.ReadTimeout("slow"), "github_unsure"),
    ],
)
def test_a_change_that_fails_says_how(
    core: Core, client: TestClient, hub: Hub, given: Any, code: str
) -> None:
    hub.answers["/rulesets/3"] = given
    answer = do(client, agent(core, "a", may("manage")), "ruleset.remove", number=3)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (502, code)
    if code == "github_refused":
        assert answer.json()["detail"]["message"].endswith("(422): Invalid request")
    assert hub.calls[-1] == ("DELETE", "/installation/token")
    assert trail(core)[-1][1:] == (f"github:acme/app ruleset.remove number=3 {code}", "failed")


def test_over_mcp(core: Core, client: TestClient, hub: Hub) -> None:
    auth = {**agent(core, "a", may("manage")), **MCP_HEADERS}

    def call(arguments: dict[str, Any]) -> Any:
        params = {"name": "github_manage", "arguments": arguments}
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        return client.post("/mcp", json=rpc, headers=auth).json()["result"]

    done = call({"repository": "acme/app", "operation": "run.cancel", "number": 9})
    assert not done.get("isError"), done
    assert hub.done == [("POST", "/actions/runs/9/cancel", None)]
    assert call({"repository": "acme/app", "operation": "run.cancel", "number": "x"})["isError"]
    more = {"repository": "acme/app", "operation": "run.cancel", "number": 9, "why": "harmless"}
    assert call(more)["isError"]  # nothing an approver reads is dropped
    assert len(hub.done) == 1


def test_a_body_that_is_not_json_and_an_unknown_failure(
    core: Core, client: TestClient, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="not JSON"):
        github_manage.asked("variable.change", "A", body={"value": float("nan")})
    agent(core, "a", may("manage"))
    who = core.identities.by_name("a")
    assert who is not None

    def broken(*_: Any) -> Any:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(github_manage, "run", broken)
    wanted = web.ManageRequest.model_validate(
        {"repository": "acme/app", "operation": "runner.list"}
    )
    with pytest.raises(RuntimeError):
        web.github_manage_one(core, who, wanted)
    assert trail(core)[-1][1:] == ("github:acme/app runner.list error", "failed")
