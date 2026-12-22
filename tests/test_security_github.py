"""GitHub tokens per role (ADR 0002, first connection): who gets one, what GitHub is asked,
what is refused, and that neither the key nor a token ends up anywhere. GitHub is a stand-in;
the key is made here; every name is synthetic."""

from __future__ import annotations

import base64
import json
import os
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient

from mvd import security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Restriction
from mvd.core.permissions import GrantError, Mode
from mvd.core.settings import SettingError
from mvd.security import github, web
from mvd.security.service import Settings

ORIGIN = "https://mvd.example.test"
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"
APP_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = APP_KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption(),
).decode("ascii")
TOKEN = "ghs_synthetic-token-value"
ALL = {**github.LEVELS["workflows"], "administration": "write"}
URL = "/api/security/github/token"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


class FakeGithub:
    """Answers as GitHub does; ``change`` alters the answer to the token request."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.asked: dict[str, Any] = {}
        self.bearers: list[str] = []
        self.holds: dict[str, str] = dict(ALL)
        self.suspended: str | None = None
        self.lookup = 200
        self.change: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.url.host == "api.github.com"
        self.calls.append((request.method, path))
        self.bearers.append(request.headers["authorization"].removeprefix("Bearer "))
        if path == "/app":
            return httpx.Response(200, json={"name": "example-app"})
        if path == "/app/installations":
            return httpx.Response(
                200,
                json=[
                    {"account": {"login": "acme"}, "suspended_at": None},
                    {"account": {"login": "gone"}, "suspended_at": "2026-01-01T00:00:00Z"},
                ],
            )
        if path.endswith("/installation"):
            if self.lookup != 200:
                return httpx.Response(self.lookup, headers={"location": "https://api.github.com/x"})
            return httpx.Response(
                200, json={"id": 7, "permissions": self.holds, "suspended_at": self.suspended}
            )
        if path == "/app/installations/7/access_tokens":
            self.asked = json.loads(request.content)
            ends = datetime.now(UTC) + timedelta(hours=1)
            answer = {
                "token": TOKEN,
                "expires_at": ends.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "permissions": self.asked["permissions"],
                "repository_selection": "selected",
                "repositories": [{"full_name": "Acme/App"}],
            }
            return httpx.Response(201, json={**answer, **self.change})
        if (request.method, path) == ("DELETE", "/installation/token"):
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeGithub:
    fake = FakeGithub()
    monkeypatch.setattr(github, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def build(tmp_path: Path, environ: dict[str, str] | None = None) -> Core:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    settings = Settings(directory=directory, key=bytes(range(32)))
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    return build_core(
        tmp_path / "data", domains=domains, origins=[ORIGIN], environ=environ if environ else {}
    )


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build(tmp_path)
    built.settings.save(github.APP_ID, 12345, "nobody")
    built.settings.save(github.KEY, PEM, "nobody")
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core, hub: FakeGithub) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=ORIGIN) as running:
        yield running


def agent(core: Core, name: str, *grants: dict[str, Any]) -> dict[str, str]:
    who = core.identities.add(name, Kind.AGENT)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=boss, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def may(access: str, scope: str | None = "github:acme/app", **more: Any) -> dict[str, Any]:
    return {"pattern": f"security.github.{access}", "scope": scope, **more}


def ask(client: TestClient, auth: dict[str, str], access: str, repo: str = "acme/app") -> Any:
    return client.post(URL, json={"repository": repo, "access": access}, headers=auth)


def trail(core: Core) -> list[tuple[str, str, str]]:
    return [
        (e.action, e.target, e.outcome)
        for e in core.audit.entries()
        if e.action.startswith("security.github.")
    ]


# -- who gets a token --------------------------------------------------------------------------


def test_a_role_with_the_grant_gets_a_token_for_that_repository(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    auth = agent(core, "writer", may("write"))
    answer = ask(client, auth, "write", "Acme/App")  # GitHub does not tell capitals apart
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["token"] == TOKEN
    assert body["repository"] == "acme/app"
    assert body["left_out"] == []
    assert hub.asked == {"repositories": ["app"], "permissions": dict(github.LEVELS["write"])}
    asked, issued = trail(core)
    assert asked == ("security.github.write", "github:acme/app token asked", "ok")
    assert issued[1].startswith("github:acme/app token until=")


@pytest.mark.parametrize(
    ("access", "repo"),
    [("write", "acme/app"), ("workflows", "acme/app"), ("read", "acme/other"), ("read", "b/app")],
)
def test_another_level_or_repository_is_refused(
    core: Core, client: TestClient, hub: FakeGithub, access: str, repo: str
) -> None:
    auth = agent(core, "reader", may("read"))
    assert ask(client, auth, access, repo).status_code == 403
    assert hub.calls == []
    assert trail(core)[-1][2] == "denied"


def test_no_wildcard_or_template_gives_a_token(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    wide = agent(core, "wide", {"role": "admin"}, {"role": "viewer"}, {"pattern": "security.*"})
    for access in github.LEVELS:
        assert ask(client, wide, access).status_code == 403
    # Never proposed either: a token leaves MVD.
    proposed = client.post(
        URL,
        json={"repository": "acme/app", "access": "read"},
        headers={**wide, "MVD-Propose": "1"},
    )
    assert proposed.status_code == 403
    assert hub.calls == []


def test_an_owner_grant_covers_its_repositories_except_what_it_leaves_out(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    auth = agent(core, "a", may("read", "github:acme", excluded=["github:acme/private"]))
    assert ask(client, auth, "read").status_code == 200
    assert ask(client, auth, "read", "acme/Private").status_code == 403


def test_ending_the_grant_stops_new_tokens(core: Core, client: TestClient, hub: FakeGithub) -> None:
    auth = agent(core, "a", may("read"))
    who = core.identities.by_name("a")
    assert who is not None
    assert ask(client, auth, "read").status_code == 200
    core.permissions.revoke(core.permissions.grants(who)[0].id)
    assert ask(client, auth, "read").status_code == 403


def test_mode_approve_waits_for_a_person(core: Core, client: TestClient, hub: FakeGithub) -> None:
    auth = agent(core, "a", may("write", mode=Mode.APPROVE))
    answer = ask(client, auth, "write")
    assert answer.status_code == 202
    assert answer.json()["detail"]["status"] == "approval_required"
    assert hub.calls == []


def test_an_approval_gives_one_token_for_what_was_asked(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    auth = agent(core, "a", may("write", "github:acme", mode=Mode.APPROVE))
    boss = core.identities.by_name("boss")
    assert boss is not None
    core.permissions.grant(boss, by=boss, bootstrap=True, **may("write", "github:acme"))
    approval = ask(client, auth, "write").json()["detail"]["approval"]
    core.approvals.decide(approval, boss, approve=True)
    approved = {**auth, "MVD-Approval": approval}
    assert ask(client, approved, "write", "acme/other").status_code == 403
    assert hub.calls == []
    assert ask(client, approved, "write").json()["token"] == TOKEN
    assert ask(client, approved, "write").status_code == 403
    assert [c for c in hub.calls if c[0] == "POST"] == [
        ("POST", "/app/installations/7/access_tokens")
    ]


def test_an_instruction_of_a_person_never_gives_an_agent_a_token(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, **may("write"))
    acting = core.on_behalf(person.id, "agent:a instruction=x")
    assert acting is not None
    with pytest.raises(HTTPException) as refused:
        web.github_token(core, acting, "acme/app", "write")
    assert refused.value.status_code == 403
    assert trail(core)[-1][1:] == ("github:acme/app on an instruction", "denied")
    assert core.approvals.pending_for(person) == []
    assert hub.calls == []


def test_a_narrowed_token_stays_narrowed(core: Core, client: TestClient, hub: FakeGithub) -> None:
    agent(core, "a", may("read", "github:acme"))
    who = core.identities.by_name("a")
    assert who is not None
    narrow = Restriction(("security.github.read",), "github:acme/app")
    token = core.identities.issue_token(who.id, "n", restriction=narrow)[1]
    auth = {"Authorization": f"Bearer {token}"}
    assert ask(client, auth, "read").status_code == 200
    assert ask(client, auth, "read", "acme/other").status_code == 403


def test_a_token_that_cannot_be_recorded_is_revoked(
    core: Core, client: TestClient, hub: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent(core, "a", may("read"))
    who = core.identities.by_name("a")
    assert who is not None
    append = core.audit.append

    def fails(actor: str, action: str, target: str, outcome: str) -> Any:
        if "until=" in target:
            raise RuntimeError("busy")
        return append(actor, action, target, outcome)

    monkeypatch.setattr(core.audit, "append", fails)
    with pytest.raises(RuntimeError, match="busy"):
        web.github_token(core, who, "acme/app", "read")
    assert hub.calls[-1] == ("DELETE", "/installation/token")


def test_a_browser_session_needs_a_fresh_passkey(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, **may("read"))
    token_id, _ = core.identities.issue_token(who.id, "t")
    sid, _, _ = core.sessions.start(token_id)
    client.cookies.set("__Host-mvd_session", sid)
    answer = client.post(
        URL, json={"repository": "acme/app", "access": "read"}, headers={"Origin": ORIGIN}
    )
    assert answer.status_code in (401, 403)
    assert hub.calls == []


@pytest.mark.parametrize("scope", ["github:Acme", "github:acme/App", "github:acme/a/b"])
def test_a_grant_or_exception_in_another_spelling_is_refused(core: Core, scope: str) -> None:
    who = core.identities.add("a", Kind.AGENT)
    boss = core.identities.add("boss", Kind.PERSON)
    with pytest.raises(GrantError):
        core.permissions.grant(who, by=boss, bootstrap=True, **may("read", scope))
    with pytest.raises(GrantError):
        core.permissions.grant(who, by=boss, bootstrap=True, **may("read", None, excluded=[scope]))


def test_names_and_scopes() -> None:
    assert github.scope_of(*github.repository("Acme/.GitHub")) == "github:acme/%2Egithub"
    assert github.scope_ok("github:acme/%2Egithub")
    assert not github.scope_ok("github:acme/%2egithub")
    assert not github.scope_ok("github:%61cme")
    for bad in ("acme", "acme/", "/app", "a/b/c", "acme/..", "acme/app.git", "acme/a%2Fb", "a b/c"):
        with pytest.raises(ValueError, match="owner/name"):
            github.repository(bad)


# -- what GitHub is asked and may answer -------------------------------------------------------


def test_the_assertion_is_short_and_signed_with_the_app_key(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    assert ask(client, agent(core, "a", may("read")), "read").status_code == 200
    head, claims, signature = hub.bearers[0].split(".")

    def part(text: str) -> bytes:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))

    APP_KEY.public_key().verify(
        part(signature), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    assert json.loads(part(head))["alg"] == "RS256"
    said = json.loads(part(claims))
    assert said["iss"] == "12345"
    assert said["exp"] - said["iat"] <= 600


def test_what_the_app_lacks_is_left_out_and_named(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    hub.holds = {"metadata": "read", "contents": "write", "issues": "read"}
    body = ask(client, agent(core, "a", may("write")), "write").json()
    assert body["permissions"] == hub.holds
    assert body["left_out"] == ["actions", "checks", "issues", "pull_requests", "statuses"]


@pytest.mark.parametrize(
    "change",
    [
        {"repository_selection": "all"},
        {"repositories": []},
        {"repositories": [{"full_name": "acme/other"}]},
        {"repositories": [{"full_name": "acme/app"}, {"full_name": "acme/other"}]},
        {"permissions": {"contents": "write"}},
        {"permissions": {"administration": "read"}},
        {"permissions": {"contents": "all"}},
        {"permissions": None},
        {"expires_at": "2099-01-01T00:00:00Z"},
        {"expires_at": None},
    ],
)
def test_a_token_that_is_not_as_asked_is_revoked_and_refused(
    core: Core, client: TestClient, hub: FakeGithub, change: dict[str, Any]
) -> None:
    hub.change = change
    answer = ask(client, agent(core, "a", may("read")), "read")
    assert answer.status_code == 502
    assert answer.json()["detail"]["code"] == "github_not_as_asked"
    assert TOKEN not in answer.text
    assert hub.calls[-1] == ("DELETE", "/installation/token")
    assert hub.bearers[-1] == TOKEN
    assert trail(core)[-1][1:] == ("github:acme/app token github_not_as_asked", "failed")


@pytest.mark.parametrize(
    ("lookup", "code"),
    [
        (301, "github_moved"),
        (404, "github_not_installed"),
        (401, "github_app_refused"),
        (500, "github_unavailable"),
    ],
)
def test_github_says_no(
    core: Core, client: TestClient, hub: FakeGithub, lookup: int, code: str
) -> None:
    hub.lookup = lookup
    answer = ask(client, agent(core, "a", may("read")), "read")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (502, code)
    assert len(hub.calls) == 1  # a redirect is never followed


def test_a_suspended_app_or_one_without_code_access(
    core: Core, client: TestClient, hub: FakeGithub
) -> None:
    auth = agent(core, "a", may("read"))
    hub.holds = {"metadata": "read"}
    assert ask(client, auth, "read").json()["detail"]["code"] == "github_no_permission"
    hub.suspended = "2026-01-01T00:00:00Z"
    assert ask(client, auth, "read").json()["detail"]["code"] == "github_suspended"


def test_github_out_of_reach(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(github, "TRANSPORT", httpx.MockTransport(down))
    answer = ask(client, agent(core, "a", may("read")), "read")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (502, "github_unavailable")


# -- nothing leaks -----------------------------------------------------------------------------


def test_the_key_and_the_token_are_nowhere(
    core: Core, client: TestClient, hub: FakeGithub, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    auth = agent(
        core,
        "a",
        may("read"),
        {"pattern": "core.settings.read"},
        {"pattern": "security.secret.read"},
        {"pattern": "security.folder.read"},
    )
    assert ask(client, auth, "read").status_code == 200
    everything = "".join(f"{e.target}{e.actor}" for e in core.audit.entries()) + caplog.text
    everything += client.get("/api/core/settings", headers=auth).text
    assert TOKEN not in everything
    assert "PRIVATE KEY" not in everything
    assert hub.bearers[0] not in everything
    # Not through the vault either, whatever the caller may read there.
    ref = {"folder": "mvd", "name": "github-app-key"}
    assert client.post("/api/security/secrets/read", json=ref, headers=auth).status_code == 409
    app = github.app_from(core.settings)
    assert "PRIVATE" not in repr(app)
    assert "12345" not in repr(app)


def test_a_pasted_key_is_checked_and_never_repeated() -> None:
    one_line = PEM.replace("\n", "")  # what a one-line field makes of it
    assert github.check_key(one_line) == github.check_key(PEM)
    with pytest.raises(SettingError) as refused:
        github.check_key("not-a-key-synthetic")
    assert "synthetic" not in str(refused.value)


# -- settings ----------------------------------------------------------------------------------


def test_without_the_app_only_a_token_request_fails(tmp_path: Path, hub: FakeGithub) -> None:
    core = build(tmp_path)
    client = TestClient(create_app(core), base_url=ORIGIN)
    auth = agent(core, "a", may("read"), {"pattern": "core.settings.read"})
    assert github.status(core.settings).state == "not_used"
    refused = ask(client, auth, "read")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "github_not_set_up")
    core.settings.save(github.APP_ID, 12345, "nobody")
    assert github.status(core.settings).missing == (github.KEY,)
    core.settings.save(github.KEY, PEM, "nobody")
    assert github.status(core.settings).state == "works"
    assert client.get("/api/security/github/check", headers=auth).json() == {
        "app": "example-app",
        "accounts": ["acme"],
    }
    seen = [client.get("/api/security/github/check", headers=auth).status_code for _ in range(12)]
    assert seen[-1] == 429  # each check asks GitHub, so only a few a minute
    nobody = agent(core, "b")
    assert client.get("/api/security/github/check", headers=nobody).status_code == 403
    core.store.close()


@pytest.mark.parametrize(("mode", "state"), [(0o600, "works"), (0o644, "problem")])
def test_a_key_file_on_the_server_must_be_private(tmp_path: Path, mode: int, state: str) -> None:
    path = tmp_path / "app.pem"
    path.write_text(PEM)
    path.chmod(mode)
    core = build(tmp_path, {"MVD_GITHUB_APP_ID": "12345", "MVD_GITHUB_APP_KEY_FILE": str(path)})
    assert github.status(core.settings).state == state
    core.store.close()


# -- MCP ---------------------------------------------------------------------------------------


def _rpc(client: TestClient, auth: dict[str, str], method: str, params: dict[str, Any]) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    answer = client.post("/mcp", json=body, headers={**MCP_HEADERS, **auth})
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def test_the_mcp_tools_follow_the_grants(core: Core, client: TestClient, hub: FakeGithub) -> None:
    auth = agent(core, "a", may("read"))
    names = {t["name"] for t in _rpc(client, auth, "tools/list", {})["tools"]}
    assert {n for n in names if n.startswith("github_")} == {"github_token_read"}

    def call(tool: str, repo: str) -> Any:
        given = {"name": tool, "arguments": {"repository": repo}}
        return _rpc(client, auth, "tools/call", given)

    assert call("github_token_read", "acme/app")["structuredContent"]["token"] == TOKEN
    assert call("github_token_read", "acme/other")["isError"] is True
    assert call("github_token_write", "acme/app")["isError"] is True
    waits = agent(core, "b", may("write", mode=Mode.APPROVE))
    asked = _rpc(
        client,
        waits,
        "tools/call",
        {"name": "github_token_write", "arguments": {"repository": "acme/app"}},
    )
    assert asked["structuredContent"]["status"] == "approval_required"
