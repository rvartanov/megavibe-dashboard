"""Back-channel sign-out (OpenID Connect Back-Channel Logout 1.0, ADR 0005 decision 5): each
service a session signed in to gets a signed logout token when that sign-in ends."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_forward_auth import _sign_in as _forward_sign_in
from test_oidc import (
    CALLBACK,
    ORIGIN,
    _admin,
    _b64d,
    _code,
    _exchange,
    _passkey_session,
    _password_session,
    _person,
    _refresh,
    _register,
    _verified,
)

from mvd.app import build_core, create_app
from mvd.core import oidc as oidc_module
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.sessions import COOKIE, SESSION_HOURS, digest
from mvd.core.signout import LEASE, MAX_TRIES, Refused, http_send
from mvd.core.storage import Schema, Store

MVD = "https://mvd.example.test"
LOGOUT = "https://svc.example.test/logout?tenant=hush"
EVENT = "http://schemas.openid.net/event/backchannel-logout"


class Service:
    """The receiving side: keeps what was posted; ``fail`` makes the next posts fail."""

    def __init__(self) -> None:
        self.got: list[tuple[str, str]] = []
        self.fail: list[Exception] = []
        self.core: Core | None = None

    def __call__(self, url: str, token: str) -> None:
        # Never while MVD's store is held: another thread can write during the post.
        core = self.core
        assert core is not None
        done = threading.Event()

        def write() -> None:
            with core.store.transaction():
                done.set()

        threading.Thread(target=write, daemon=True).start()
        assert done.wait(5), "the store is held during the post"
        if self.fail:
            raise self.fail.pop(0)
        self.got.append((url, token))


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def service(core: Core) -> Service:
    found = Service()
    found.core = core
    core.signouts.send = found
    return found


@pytest.fixture
def client(core: Core, service: Service) -> TestClient:
    # Without the lifespan: the tests run the rounds themselves.
    return TestClient(create_app(core), base_url=MVD, follow_redirects=False)


def _sign_in(client: TestClient, svc: dict[str, Any], sid: str) -> dict[str, Any]:
    code, verifier = _code(client, svc["client_id"], sid)
    answer = _exchange(client, svc, code, verifier)
    assert answer.status_code == 200, answer.text
    return {**answer.json(), "claims": _verified(client, answer.json()["id_token"])}


def _ready(
    core: Core, client: TestClient
) -> tuple[dict[str, Any], Principal, str, dict[str, Any], dict[str, str]]:
    admin = _admin(core)
    svc = _register(client, admin, logout_uri=LOGOUT)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    return svc, who, sid, _sign_in(client, svc, sid), admin


def _audit(core: Core) -> list[Any]:
    return [e for e in core.audit.recent(100) if e.action == "core.service.sign_out"]


def test_signing_out_sends_a_logout_token(core: Core, client: TestClient, service: Service) -> None:
    svc, who, sid, signed, _ = _ready(core, client)
    assert core.signouts.run() == 0
    assert service.got == []
    out = client.delete("/api/core/session", headers={**ORIGIN, "Cookie": f"{COOKIE}={sid}"})
    assert out.json() == {"ended": True}
    assert service.got == []  # signing out never waits for a service
    assert core.signouts.run() == 1
    [(url, token)] = service.got
    assert url == LOGOUT
    header = json.loads(_b64d(token.split(".")[0]))
    assert header["typ"] == "logout+jwt"
    claims = _verified(client, token)
    assert claims["iss"] == signed["claims"]["iss"] == MVD
    assert claims["aud"] == svc["client_id"]
    assert claims["sub"] == signed["claims"]["sub"]
    assert claims["sid"] == signed["claims"]["sid"]
    assert claims["events"] == {EVENT: {}}
    assert claims["jti"]
    assert 0 < claims["exp"] - claims["iat"] <= 120
    assert "nonce" not in claims
    assert set(claims) == {"iss", "aud", "sub", "sid", "iat", "exp", "jti", "events"}
    # Once only, and audited without the token or the address.
    assert core.signouts.run() == 0
    assert len(service.got) == 1
    [entry] = _audit(core)
    assert entry.outcome == "ok"
    assert entry.actor == "system:oidc"
    assert "service:svc" in entry.target
    assert f"principal:{who.id}" in entry.target
    assert "reason=session" in entry.target
    for secret in (token, "hush", claims["jti"], claims["sid"], digest(sid)):
        assert secret not in entry.target


def test_the_session_id_is_opaque_and_differs_per_service(
    core: Core, client: TestClient, service: Service
) -> None:
    svc, who, sid, signed, admin = _ready(core, client)
    other = _register(client, admin, "other", redirect_uris=[CALLBACK], logout_uri=LOGOUT)
    core.permissions.grant(
        who, by=who, bootstrap=True, pattern="core.service.use", scope="service:other"
    )
    elsewhere = _sign_in(client, other, sid)["claims"]["sid"]
    mine = signed["claims"]["sid"]
    assert elsewhere != mine
    assert mine not in (sid, digest(sid))
    # The same MVD session keeps its id at one service; another session has another.
    assert _sign_in(client, svc, sid)["claims"]["sid"] == mine
    renewed = _refresh(client, svc, signed["refresh_token"]).json()
    assert _verified(client, renewed["id_token"])["sid"] == mine
    second = _passkey_session(core, who.id)
    assert _sign_in(client, svc, second)["claims"]["sid"] != mine
    # Two sign-ins of one session at one service give one message; the other session none.
    core.sessions.end(sid)
    assert core.signouts.run() == 2
    assert {_verified(client, t)["sid"] for _, t in service.got} == {mine, elsewhere}


def test_a_password_change_signs_the_other_sessions_out(
    core: Core, client: TestClient, service: Service
) -> None:
    svc = _register(client, _admin(core), logout_uri=LOGOUT)
    who = _person(core, "person-a", "svc")
    sid = _password_session(core, who)
    signed = _sign_in(client, svc, sid)
    core.credentials.set_password(who, "another horse battery")
    assert core.signouts.run() == 1
    assert _verified(client, service.got[0][1])["sid"] == signed["claims"]["sid"]


def test_revoking_the_token_behind_a_session_signs_out(
    core: Core, client: TestClient, service: Service
) -> None:
    _ready(core, client)
    with core.store.reading() as conn:
        token_id = conn.execute("SELECT token FROM web_session").fetchone()[0]
    core.identities.revoke_token(str(token_id))
    assert core.signouts.run() == 1
    assert "reason=session" in _audit(core)[0].target


def test_a_blocked_person_is_signed_out(core: Core, client: TestClient, service: Service) -> None:
    svc, who, _, signed, _ = _ready(core, client)
    core.identities.set_active(who.id, False)
    assert core.signouts.run() == 1
    assert "reason=person" in _audit(core)[0].target
    # The end holds: made active again, the old sign-in stays ended.
    core.identities.set_active(who.id, True)
    assert _refresh(client, svc, signed["refresh_token"]).json()["error"] == "invalid_grant"


def test_losing_the_right_signs_out(core: Core, client: TestClient, service: Service) -> None:
    svc, who, sid, signed, _ = _ready(core, client)
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM grant_entry WHERE principal = ?", (who.id,))
    assert core.signouts.run() == 1
    assert "reason=right" in _audit(core)[0].target
    assert core.sessions.lookup(sid) is not None  # MVD itself stays signed in
    assert _refresh(client, svc, signed["refresh_token"]).json()["error"] == "invalid_grant"


def test_an_end_found_by_a_refresh_first_still_sends(
    core: Core, client: TestClient, service: Service
) -> None:
    svc, _, sid, signed, _ = _ready(core, client)
    core.sessions.end(sid)
    assert _refresh(client, svc, signed["refresh_token"]).status_code == 400
    assert core.signouts.run() == 1


def test_disabling_a_service_signs_its_people_out(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, _, _, admin = _ready(core, client)
    client.post("/api/core/services/svc/disable", headers=admin)
    assert core.signouts.run() == 1
    assert "reason=service" in _audit(core)[0].target


def test_a_session_that_only_goes_idle_or_runs_out_sends_nothing(
    core: Core, client: TestClient, service: Service
) -> None:
    _, who, sid, _, _ = _ready(core, client)
    long_ago = (datetime.now(UTC) - timedelta(hours=SESSION_HOURS)).isoformat(
        timespec="microseconds"
    )
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET last_seen_at = ?", (long_ago,))
    assert core.sessions.lookup(sid) is None
    assert core.signouts.run() == 0
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET expires_at = ?", (past,))
        conn.execute("UPDATE token SET expires_at = ?", (past,))
    assert core.signouts.run() == 0
    # Being blocked afterwards still reaches the service.
    core.identities.set_active(who.id, False)
    assert core.signouts.run() == 1


def test_no_message_without_an_address_or_a_finished_sign_in(
    core: Core, client: TestClient, service: Service
) -> None:
    admin = _admin(core)
    plain = _register(client, admin, "plain")
    told = _register(client, admin, "told", logout_uri=LOGOUT)
    who = _person(core, "person-a", "plain", "told")
    sid = _passkey_session(core, who.id)
    _sign_in(client, plain, sid)
    _code(client, told["client_id"], sid)  # the service never exchanged its code
    core.sessions.end(sid)
    assert core.signouts.run() == 0
    assert _audit(core) == []


def test_a_failure_is_tried_again_with_growing_pauses_and_a_fresh_token(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    seen: list[str] = []

    def down(url: str, token: str) -> None:
        seen.append(_verified(client, token)["jti"])
        raise httpx.ConnectError("no route to svc.example.test")

    core.signouts.send = down
    now = datetime.now(UTC)
    tried = []
    for minute in range(120):
        before = len(seen)
        assert core.signouts.run(now=now + timedelta(minutes=minute)) == 0
        if len(seen) > before:
            tried.append(minute)
    assert tried == [0, 1, 3, 7, 15, 31]
    assert len(set(seen)) == MAX_TRIES
    [entry] = _audit(core)  # one line when MVD gives up, not one per try
    assert entry.outcome == "failed"
    assert f"tries={MAX_TRIES}" in entry.target
    assert "ConnectError" in entry.target
    assert "example.test" not in entry.target


def test_it_arrives_after_a_short_outage(core: Core, client: TestClient, service: Service) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    service.fail = [Refused("HTTP 503", retry=True)]
    now = datetime.now(UTC)
    assert core.signouts.run(now=now) == 0
    assert core.signouts.run(now=now + timedelta(seconds=20)) == 0
    assert core.signouts.run(now=now + timedelta(minutes=2)) == 1
    assert _audit(core)[0].outcome == "ok"


def test_a_refusal_is_not_repeated(core: Core, client: TestClient, service: Service) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    service.fail = [Refused("HTTP 400", retry=False)]
    now = datetime.now(UTC)
    assert core.signouts.run(now=now) == 0
    assert core.signouts.run(now=now + timedelta(hours=2)) == 0
    assert service.got == []
    [entry] = _audit(core)
    assert entry.outcome == "failed"
    assert "HTTP 400" in entry.target


def test_a_service_that_is_down_is_tried_once_a_round(
    core: Core, client: TestClient, service: Service
) -> None:
    svc, who, sid, _, _ = _ready(core, client)
    second = _passkey_session(core, who.id)
    _sign_in(client, svc, second)
    core.sessions.end(sid)
    core.sessions.end(second)
    service.fail = [httpx.ConnectTimeout("slow")]
    assert core.signouts.run() == 0
    assert core.signouts.run() == 1
    assert core.signouts.run(now=datetime.now(UTC) + timedelta(minutes=2)) == 1


def test_a_claim_is_exclusive_until_its_lease_ends(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    now = datetime.now(UTC)
    inner: list[int] = []

    class Stopped(BaseException):
        pass

    def stops(url: str, token: str) -> None:
        inner.append(core.signouts.run(now=now))  # another round finds nothing to take
        raise Stopped

    core.signouts.send = stops
    with pytest.raises(Stopped):
        core.signouts.run(now=now)
    assert inner == [0]
    core.signouts.send = service
    assert core.signouts.run(now=now + LEASE - timedelta(seconds=1)) == 0
    assert core.signouts.run(now=now + LEASE + timedelta(seconds=1)) == 1


def test_discovery_advertises_it(client: TestClient) -> None:
    doc = client.get("/.well-known/openid-configuration").json()
    assert doc["backchannel_logout_supported"] is True
    assert doc["backchannel_logout_session_supported"] is True
    assert "sid" in doc["claims_supported"]


def test_a_sign_in_from_before_the_upgrade_is_signed_out_by_subject(
    core: Core, client: TestClient, service: Service
) -> None:
    """Its ID token had no ``sid``, so the service could not match one."""
    svc, _, sid, signed, _ = _ready(core, client)
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_grant SET sid = NULL")
    renewed = _refresh(client, svc, signed["refresh_token"]).json()
    assert "sid" not in _verified(client, renewed["id_token"])
    core.sessions.end(sid)
    assert core.signouts.run() == 1
    claims = _verified(client, service.got[0][1])
    assert "sid" not in claims
    assert claims["sub"] == signed["claims"]["sub"]


def test_the_upgrade_does_not_announce_what_ended_before_it(tmp_path: Path) -> None:
    """The migration on a database with registrations: they stay, and only sign-ins that
    still stand are watched from then on."""
    from mvd.core import identity, sessions

    old = Schema("oidc", oidc_module.SCHEMA.migrations[:3])
    path = tmp_path / "db" / "mvd.db"
    store = Store(path, [identity.SCHEMA, sessions.SCHEMA, old])
    at = "2026-01-01T00:00:00.000000+00:00"
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO principal (id, name, kind, created_at)"
            " VALUES ('p_a', 'person-a', 'person', ?)",
            (at,),
        )
        conn.execute(
            "INSERT INTO token (id, principal, hash, label, created_at)"
            " VALUES ('t_a', 'p_a', 'h', 'x', ?)",
            (at,),
        )
        conn.execute(
            "INSERT INTO oidc_service (name, client_id, redirect_uris, logout_uri, salt,"
            " created_at, created_by) VALUES ('svc', 'mvdsvc_a', '[]', ?, '00', ?, 'x')",
            (LOGOUT, at),
        )
        for key, ended in (("live", None), ("gone", at)):
            conn.execute(
                "INSERT INTO web_session (hash, principal, token, created_at, last_seen_at,"
                " expires_at, ended_at) VALUES (?, 'p_a', 't_a', ?, ?, ?, ?)",
                (key, at, at, at, ended),
            )
        for key, session, revoked in (("a", "live", None), ("b", "gone", None), ("c", "live", at)):
            conn.execute(
                "INSERT INTO oidc_grant (id, client_id, principal, session_hash, issuer,"
                " auth_time, by_passkey, created_at, revoked_at)"
                " VALUES (?, 'mvdsvc_a', 'p_a', ?, ?, 0, 1, ?, ?)",
                (key, session, MVD, at, revoked),
            )
    store.close()
    again = Store(path, [identity.SCHEMA, sessions.SCHEMA, oidc_module.SCHEMA])
    try:
        with again.reading() as conn:
            rows = dict(conn.execute("SELECT id, logout_at IS NULL FROM oidc_grant").fetchall())
            uri = conn.execute("SELECT logout_uri FROM oidc_service").fetchone()[0]
    finally:
        again.close()
    assert rows == {"a": 1, "b": 0, "c": 0}
    assert uri == LOGOUT


# -- the post itself ---------------------------------------------------------------


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, list[Any], dict[str, Any]]]:
    got: list[Any] = []
    answer: dict[str, Any] = {"status": 200, "headers": {}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, self.headers["Content-Type"], body))
            self.send_response(answer["status"])
            for name, value in answer["headers"].items():
                self.send_header(name, value)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # The local server speaks plain http, so only this test lets it through.
    monkeypatch.setattr("mvd.core.signout.SCHEME", "http://")
    yield f"http://127.0.0.1:{server.server_port}/logout?x=1", got, answer
    server.shutdown()
    server.server_close()


def test_the_post_is_a_form_with_the_token_only(
    receiver: tuple[str, list[Any], dict[str, Any]],
) -> None:
    url, got, answer = receiver
    http_send(url, "a.b.c")
    answer["status"] = 204
    http_send(url, "a.b.c")
    assert got == [("/logout?x=1", "application/x-www-form-urlencoded", b"logout_token=a.b.c")] * 2


@pytest.mark.parametrize(
    ("status", "retry"), [(302, False), (400, False), (404, False), (429, True), (503, True)]
)
def test_only_a_passing_problem_is_tried_again(
    receiver: tuple[str, list[Any], dict[str, Any]], status: int, retry: bool
) -> None:
    url, got, answer = receiver
    answer.update(status=status, headers={"Location": url})
    with pytest.raises(Refused, match=f"HTTP {status}") as refused:
        http_send(url, "a.b.c")
    assert refused.value.retry is retry
    assert len(got) == 1  # a redirect is not followed


def test_only_https_is_posted_to() -> None:
    with pytest.raises(Refused) as refused:
        http_send("http://svc.example.test/logout", "a.b.c")
    assert refused.value.retry is False


def test_the_server_loop_sends(core: Core, client: TestClient, service: Service) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    arrived = threading.Event()
    core.signouts.send = lambda url, token: arrived.set()
    with TestClient(create_app(core), base_url=MVD):
        assert arrived.wait(10)


def test_a_forward_service_is_told_by_subject(
    core: Core, client: TestClient, service: Service
) -> None:
    """It gets no ID token, so it knows no session id; the subject is its X-MVD-User."""
    host = "app.example.test"
    made = _register(
        client,
        _admin(core),
        "app",
        redirect_uris=[f"https://{host}/_mvd/callback"],
        forward=True,
        logout_uri=LOGOUT,
    )
    who = _person(core, "person-a", "app")
    sid = _passkey_session(core, who.id)
    cookie, _ = _forward_sign_in(client, sid, host=host)
    assert cookie
    core.sessions.end(sid)
    assert core.signouts.run() == 1
    claims = _verified(client, service.got[0][1])
    assert "sid" not in claims
    assert claims["sub"] == core.oidc.subject(made["client_id"], who.id)
