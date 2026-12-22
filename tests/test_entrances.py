"""A public entrance (ADR 0013 A): the same MVD through two front doors only."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_credentials import PASSWORD, Phone
from test_passkeys import Device, add_passkey, passkey_sign_in, sign_in_token

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.credentials import LOCK_FAILURES
from mvd.core.identity import Kind, Principal

MVD = "https://mvd.example.test"
CONNECT = "https://connect.mvd.example.test"
SESSION = "/api/core/session"


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, recipient: str, subject: str, text: str) -> None:
        self.sent.append((recipient, subject, text))


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture
def core(tmp_path: Path, outbox: Outbox) -> Iterator[Core]:
    built = build_core(
        tmp_path / "data",
        origins=[MVD, f"{CONNECT}=mvd.example.test"],
        consent_origin=CONNECT,
        public_origins=[CONNECT],
        mail_sender=outbox,
    )
    yield built
    built.store.close()


def browser(core: Core, base: str) -> TestClient:
    """A browser on ``base``: the public entrance's own listener for CONNECT, else the
    private one."""
    return TestClient(create_app(core, public_listener=base == CONNECT), base_url=base)


def ready(core: Core, outbox: Outbox, name: str = "person-a") -> tuple[Principal, Phone, str]:
    """A person with a password, an authenticator, a confirmed mail address and a token."""
    who = core.identities.add(name, Kind.PERSON)
    secret, _ = core.credentials.totp_begin(who)
    phone = Phone(core, secret)
    core.credentials.totp_confirm(who, phone.code())
    core.credentials.set_password(who, PASSWORD)
    _, code = core.credentials.email_begin(who, f"{name}@example.test")
    core.credentials.email_confirm(who, code)
    outbox.sent.clear()
    return who, phone, core.identities.issue_token(who.id, "test")[1]


def password_sign_in(client: TestClient, origin: str, phone: Phone) -> int:
    headers = {"Origin": origin}
    first = client.post(
        f"{SESSION}/password", json={"name": "person-a", "password": PASSWORD}, headers=headers
    )
    assert first.status_code == 200, first.text
    step = {"code": phone.code(), "remember": True}  # a public entrance does not remember
    done = client.post(f"{SESSION}/second-step", json=step, headers=headers)
    return done.status_code


def test_the_public_entrance_offers_passkey_and_password_only(core: Core, outbox: Outbox) -> None:
    outside = browser(core, CONNECT)
    assert outside.get("/api/core/session/methods").json() == {
        "passkey": True,
        "password": True,
        "token": False,
        "link": False,
        "remember": False,
    }
    _, _, token = ready(core, outbox)
    headers = {"Origin": CONNECT}
    assert sign_in_token(outside, token, CONNECT).status_code == 403
    for path in ("link", "recover"):
        assert outside.post(f"{SESSION}/{path}", json={}, headers=headers).status_code == 403
    inside = browser(core, MVD)
    assert inside.get("/api/core/session/methods").json()["token"] is True
    assert sign_in_token(inside, token, MVD).status_code == 200


def test_the_whole_portal_answers_on_the_public_entrance(core: Core, outbox: Outbox) -> None:
    outside = browser(core, CONNECT)
    pages = ("/", "/static/app.js", "/api/ui/i18n/nl", "/.well-known/oauth-authorization-server")
    for path in pages:
        assert outside.get(path).status_code == 200, path
    _, phone, _ = ready(core, outbox)
    assert password_sign_in(outside, CONNECT, phone) == 200
    assert outside.get("/api/core/me").json()["session"]["remembered"] is False
    assert outside.get("/api/core/me").json()["name"] == "person-a"
    assert outside.get("/api/core/nav").status_code == 200


def test_bearer_tokens_reach_mcp_only(core: Core, outbox: Outbox) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    auth = {"Authorization": f"Bearer {token}"}
    outside = browser(core, CONNECT)
    assert outside.get("/api/core/me", headers=auth).status_code == 403
    assert outside.get("/mcp/u/some-secret").status_code == 403
    with TestClient(create_app(core, public_listener=True), base_url=CONNECT) as mcp:
        assert mcp.post("/mcp", headers=auth, json={}).status_code != 403
    inside = browser(core, MVD)
    assert inside.get("/api/core/me", headers=auth).status_code == 200
    # The private listener also applies the rules to a public entrance's host.
    misrouted = TestClient(create_app(core), base_url=CONNECT)
    assert misrouted.get("/api/core/me", headers=auth).status_code == 403


def test_the_default_https_port_does_not_get_around_the_public_rules(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    auth = {"Authorization": f"Bearer {token}", "Host": "Connect.mvd.example.test:443"}
    misrouted = TestClient(create_app(core), base_url=CONNECT)
    assert misrouted.get("/api/core/me", headers=auth).status_code == 403
    other_port = {**auth, "Host": "connect.mvd.example.test:8443"}
    assert misrouted.get("/api/core/me", headers=other_port).status_code == 200


def test_the_api_description_is_for_signed_in_callers(core: Core, outbox: Outbox) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    auth = {"Authorization": f"Bearer {token}"}
    inside, outside = browser(core, MVD), browser(core, CONNECT)
    for client in (inside, outside):
        refused = client.get("/openapi.json")
        assert refused.status_code == 401
        assert "paths" not in refused.json()
        for page in ("/docs", "/redoc"):  # no documentation pages at all
            assert client.get(page).status_code == 404
    wrong = {"Authorization": "Bearer mvd_wrong"}
    assert inside.get("/openapi.json", headers=wrong).status_code == 401
    # An agent reads it where its token reaches the API, so not on a public entrance.
    described = inside.get("/openapi.json", headers=auth)
    assert described.status_code == 200
    assert described.headers["cache-control"] == "no-store"
    assert outside.get("/openapi.json", headers=auth).status_code == 403
    # A person signed in through the public entrance reads the same description.
    _, phone, _ = ready(core, outbox)
    assert password_sign_in(outside, CONNECT, phone) == 200
    assert outside.get("/openapi.json").json() == described.json()


def test_a_caller_cannot_pick_a_private_host_on_the_public_listener(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    auth = {"Authorization": f"Bearer {token}"}
    for base in (MVD, "http://localhost:8790", "http://127.0.0.1:8790", "https://x.example.test"):
        spoofed = TestClient(create_app(core, public_listener=True), base_url=base)
        assert spoofed.get("/api/core/me", headers=auth).status_code == 403, base
        assert sign_in_token(spoofed, token, None).status_code == 403, base


def test_a_public_sign_in_is_mailed_and_audited(core: Core, outbox: Outbox) -> None:
    _, phone, _ = ready(core, outbox)
    assert password_sign_in(browser(core, MVD), MVD, phone) == 200
    assert outbox.sent == []  # a private sign-in sends nothing
    assert password_sign_in(browser(core, CONNECT), CONNECT, phone) == 200
    assert len(outbox.sent) == 1
    to, subject, text = outbox.sent[0]
    assert to == "person-a@example.test"
    assert "MVD: signed in from outside" in subject
    assert CONNECT in text
    started = [e.target for e in core.audit.entries() if e.action == "core.session.start"]
    assert any("entrance=public" in t for t in started)
    assert not all("entrance=public" in t for t in started)


def test_a_passkey_made_inside_signs_in_outside_and_is_mailed(core: Core, outbox: Outbox) -> None:
    who, _, _ = ready(core, outbox)
    inside = browser(core, MVD)
    link = {"secret": core.sessions.new_link(who.id)}
    assert inside.post(f"{SESSION}/link", json=link, headers={"Origin": MVD}).status_code == 200
    device = Device()
    add_passkey(inside, device)
    outside = browser(core, CONNECT)
    device.origin = CONNECT
    done = passkey_sign_in(outside, device)
    assert done.status_code == 200, done.text
    assert outside.get("/api/core/me").json()["id"] == who.id
    assert [m[1] for m in outbox.sent if "outside" in m[1]]


def test_a_lockout_is_mailed_once(core: Core, outbox: Outbox) -> None:
    ready(core, outbox)
    outside = browser(core, CONNECT)
    for _ in range(LOCK_FAILURES + 2):
        wrong = outside.post(
            f"{SESSION}/password",
            json={"name": "person-a", "password": "wrong password!"},
            headers={"Origin": CONNECT},
        )
        assert wrong.status_code == 401
    for _ in range(50):  # the notice goes out beside the refused answer
        if any("paused" in m[1] for m in outbox.sent):
            break
        time.sleep(0.05)
    locked = [m for m in outbox.sent if "paused" in m[1]]
    assert len(locked) == 1
    assert CONNECT in locked[0][2]


def test_serve_needs_its_own_listener_for_a_public_entrance(tmp_path: Path) -> None:
    from mvd import cli

    base = ["serve", "--data", str(tmp_path / "d"), "--origin", MVD, "--origin", CONNECT]
    assert cli.main([*base, "--public-origin", CONNECT], {}) == cli.EXIT_UNREADABLE
    assert cli.main([*base, "--public-listen", "127.0.0.1:8791"], {}) == cli.EXIT_UNREADABLE
    bad = [*base, "--public-origin", CONNECT, "--public-listen", "127.0.0.1:x"]
    assert cli.main(bad, {}) == cli.EXIT_UNREADABLE
