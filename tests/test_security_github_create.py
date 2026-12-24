"""Making a repository at GitHub (ADR 0002, decision 8): always private, with a right of its own,
and never under a grant that was given for an earlier one. GitHub is a stand-in."""

from __future__ import annotations

import json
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
from mvd.core.permissions import Holder, Mode
from mvd.security import github

URL = "/api/security/github/manage"
SCOPE = "github:acme/new"


class Hub(FakeGithub):
    def __init__(self) -> None:
        super().__init__()
        self.account = {"login": "Acme", "type": "User"}
        self.change = {
            "permissions": {"repository_creation": "write", "metadata": "read"},
            "repository_selection": "all",
            "repositories": None,
        }
        self.token_code = 201
        self.made: list[Any] = []
        self.code = 201
        self.answer: Any = {
            "id": 99,
            "full_name": "Acme/new",
            "private": True,
            "default_branch": "main",
            "temp_clone_token": "never-shown",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/users/acme/installation" and self.lookup == 200:
            self.calls.append((request.method, path))
            found = {"id": 7, "account": self.account, "suspended_at": self.suspended}
            return httpx.Response(200, json=found)
        if path.endswith("/access_tokens") and self.token_code != 201:
            return httpx.Response(self.token_code, json={"message": "made up"})
        if path == "/user/repos":
            assert request.headers["authorization"] == f"Bearer {TOKEN}"
            self.made.append(json.loads(request.content))
            if self.code == 0:
                raise httpx.ReadTimeout("made up")
            return httpx.Response(self.code, json=self.answer)
        return super().__call__(request)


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


def make(client: TestClient, auth: dict[str, str], **body: Any) -> Any:
    asked = {"repository": "Acme/new", "operation": "repository.create", "body": body or None}
    return client.post(URL, json=asked, headers=auth)


def why(answer: Any) -> tuple[int, str]:
    return answer.status_code, answer.json()["detail"]["code"]


def test_a_new_repository_is_private_and_its_token_does_nothing_else(
    core: Core, client: TestClient, hub: Hub
) -> None:
    auth = agent(core, "a", may("create", "github:acme"))
    answer = make(client, auth, description="An example", auto_init=True)
    assert answer.status_code == 200, answer.text
    assert answer.json()["answer"] == {
        "id": 99,
        "full_name": "Acme/new",
        "private": True,
        "default_branch": "main",
    }
    assert hub.made == [
        {"name": "new", "private": True, "description": "An example", "auto_init": True}
    ]
    assert hub.asked == {"permissions": {"repository_creation": "write"}}
    assert hub.calls[-1] == ("DELETE", "/installation/token")
    assert [(action, outcome) for action, _, outcome in trail(core)[-2:]] == [
        ("security.github.create", "ok"),
        ("security.github.create", "ok"),
    ]
    assert trail(core)[-1][1].endswith(" id=99")
    assert "An example" not in str(trail(core))


def test_only_with_the_right_for_it(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("manage", "github:acme"), may("delete", "github:acme"))
    assert make(client, auth).status_code == 403
    assert make(client, agent(core, "b", may("create", "github:acme/other"))).status_code == 403
    assert not hub.calls


def test_making_one_gives_no_right_to_manage(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", may("create", "github:acme"))
    asked = {"repository": "acme/new", "operation": "settings.read"}
    assert client.post(URL, json=asked, headers=auth).status_code == 403


def test_a_grant_that_asks_a_person_asks_a_person(core: Core, client: TestClient, hub: Hub) -> None:
    auth = agent(core, "a", {**may("create"), "scope": SCOPE, "mode": Mode.APPROVE})
    waits = make(client, auth)
    assert waits.status_code == 202
    assert not hub.made
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, **may("create", SCOPE))
    ident = waits.json()["detail"]["approval"]
    core.approvals.decide(ident, person, approve=True)
    assert make(client, {**auth, "MVD-Approval": ident}).status_code == 200
    assert make(client, {**auth, "MVD-Approval": ident}).status_code != 200
    assert len(hub.made) == 1


@pytest.mark.parametrize("holder", ["agent", "role", "group"])
def test_a_name_that_a_grant_names_already_is_refused(
    core: Core, client: TestClient, hub: Hub, holder: str
) -> None:
    auth = agent(core, "a", may("create", "github:acme"))
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, role="admin")
    core.permissions.grant(person, by=person, bootstrap=True, **may("write", "github:acme"))
    if holder == "agent":
        agent(core, "b", may("write", SCOPE))
    else:
        made: Any = (
            core.roles.create_role("example", by=person)
            if holder == "role"
            else core.roles.create_group("example", by=person)
        )
        core.permissions.grant_holder(
            Holder(holder, made.id), by=person, pattern="security.github.write", scope=SCOPE
        )
    assert why(make(client, auth)) == (409, "github_name_granted")
    assert not hub.calls
    assert trail(core)[-1][2] == "failed"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"lookup": 404}, "github_not_installed"),
        ({"suspended": "2026-01-01T00:00:00Z"}, "github_suspended"),
        ({"account": {"login": "acme", "type": "Organization"}}, "github_not_personal"),
        ({"account": {"login": "other", "type": "User"}}, "github_not_personal"),
        ({"token_code": 422}, "github_no_permission"),
        ({"change": {"permissions": {"administration": "write"}}}, "github_not_as_asked"),
        ({"change": {"expires_at": "2999-01-01T00:00:00Z"}}, "github_not_as_asked"),
    ],
)
def test_nothing_is_made_when_the_token_is_not_right(
    core: Core, client: TestClient, hub: Hub, change: dict[str, Any], code: str
) -> None:
    for key, value in change.items():
        setattr(hub, key, value)
    answer = make(client, agent(core, "a", may("create", "github:acme")))
    assert why(answer) == (502, code)
    assert not hub.made


@pytest.mark.parametrize(
    ("code", "answer", "expected"),
    [
        (403, {"message": "Rate Limit Exceeded"}, (502, "github_no_permission")),
        (
            422,
            {"message": "failed", "errors": [{"message": "name already exists on this account"}]},
            (409, "github_exists"),
        ),
        (422, {"message": "failed"}, (502, "github_refused")),
        (500, {}, (502, "github_unsure")),
        (0, {}, (502, "github_unsure")),
        (201, {"private": False, "full_name": "acme/new"}, (502, "github_not_as_asked")),
        (201, {"private": True, "full_name": "acme/new-1"}, (502, "github_not_as_asked")),
        (201, [], (502, "github_not_as_asked")),
    ],
)
def test_what_github_says_is_told_as_it_is(
    core: Core, client: TestClient, hub: Hub, code: int, answer: Any, expected: tuple[int, str]
) -> None:
    hub.code, hub.answer = code, answer
    got = make(client, agent(core, "a", may("create", "github:acme")))
    assert why(got) == expected
    assert TOKEN not in got.text
    assert hub.calls[-1] == ("DELETE", "/installation/token")
    assert trail(core)[-1][2] == "failed"
