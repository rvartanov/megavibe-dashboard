"""Back-channel sign-out (OpenID Connect Back-Channel Logout 1.0, ADR 0005 decision 5): each
service a session signed in to gets a signed logout token when that sign-in ends."""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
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
from mvd.core.signout import (
    KEEP_DAYS,
    LEASE,
    MAX_TRIES,
    ROUND_SECONDS,
    WATCH,
    Refused,
    http_send,
)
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
    _, _, sid, _, _ = _ready(core, client)
    with core.store.reading() as conn:
        token_id = conn.execute(
            "SELECT token FROM web_session WHERE hash = ?", (digest(sid),)
        ).fetchone()[0]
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


def test_an_end_without_an_address_is_not_announced_to_a_later_one(
    core: Core, client: TestClient, service: Service
) -> None:
    _ready(core, client)
    core.oidc.update("svc", {"redirect_uris": [], "logout_uri": None})
    core.signouts.run()
    core.oidc.update("svc", {"logout_uri": "https://new.example.test/logout"})
    core.signouts.run()
    assert service.got == []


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


def test_a_failure_is_tried_again_with_growing_pauses_as_the_same_message(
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
    assert len(seen) == MAX_TRIES
    assert len(set(seen)) == 1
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


def test_a_repeat_keeps_its_id_in_a_newly_signed_token(
    core: Core, client: TestClient, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, who, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    seen: list[dict[str, Any]] = []

    def answer_lost(url: str, token: str) -> None:
        seen.append(_verified(client, token))
        if len(seen) == 1:
            raise httpx.ReadTimeout("it arrived, the answer did not")

    core.signouts.send = answer_lost
    now = datetime.now(UTC)
    assert core.signouts.run(now=now) == 0

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return now + timedelta(seconds=90)

    with monkeypatch.context() as patched:
        patched.setattr("mvd.core.oidc.datetime", Later)
        assert core.signouts.run(now=now + timedelta(seconds=90)) == 1
    first, again = seen
    assert again["jti"] == first["jti"]
    assert again["iat"] > first["iat"]
    assert again["exp"] > first["exp"]
    # The same person signs in and out again: another message, another id.
    fresh = _passkey_session(core, who.id)
    _sign_in(client, svc, fresh)
    core.sessions.end(fresh)
    assert core.signouts.run(now=now + timedelta(minutes=3)) == 1
    assert len(seen) == 3
    assert seen[2]["jti"] != first["jti"]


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
    still stand are watched from then on, whatever ended the others."""
    from mvd.core import identity, sessions

    old = Schema("oidc", oidc_module.SCHEMA.migrations[:3])
    path = tmp_path / "db" / "mvd.db"
    store = Store(path, [identity.SCHEMA, sessions.SCHEMA, old])

    def at(**ago: int) -> str:
        return (datetime.now(UTC) - timedelta(**ago)).isoformat(timespec="microseconds")

    past, soon = at(hours=2), at(hours=-2)
    with store.transaction() as conn:
        for who, active in (("p_a", 1), ("p_off", 0)):
            conn.execute(
                "INSERT INTO principal (id, name, kind, active, created_at)"
                " VALUES (?, ?, 'person', ?, ?)",
                (who, who, active, past),
            )
        for token, who, expires, revoked in (
            ("t_a", "p_a", None, None),
            ("t_later", "p_a", soon, None),
            ("t_out", "p_a", past, None),
            ("t_revoked", "p_a", None, past),
            ("t_off", "p_off", None, None),
        ):
            conn.execute(
                "INSERT INTO token (id, principal, hash, label, created_at, expires_at,"
                " revoked_at) VALUES (?, ?, ?, 'x', ?, ?, ?)",
                (token, who, "h" + token, past, expires, revoked),
            )
        for name, disabled in (("svc", None), ("off", past)):
            conn.execute(
                "INSERT INTO oidc_service (name, client_id, redirect_uris, logout_uri, salt,"
                " created_at, created_by, disabled_at) VALUES (?, ?, '[]', ?, '00', ?, 'x', ?)",
                (name, "mvdsvc_" + name, LOGOUT, past, disabled),
            )
        seen = at(minutes=5)
        for key, who, token, last, expires, ended in (
            ("live", "p_a", "t_a", seen, soon, None),
            ("live_later", "p_a", "t_later", seen, soon, None),
            ("signed_out", "p_a", "t_a", seen, soon, past),
            ("idle", "p_a", "t_a", at(minutes=31), soon, None),
            ("run_out", "p_a", "t_a", seen, at(minutes=1), None),
            ("token_out", "p_a", "t_out", seen, soon, None),
            ("token_revoked", "p_a", "t_revoked", seen, soon, None),
            ("person_off", "p_off", "t_off", seen, soon, None),
        ):
            conn.execute(
                "INSERT INTO web_session (hash, principal, token, created_at, last_seen_at,"
                " expires_at, ended_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, who, token, past, last, expires, ended),
            )
        grants: list[tuple[str, str, str, str, str | None]] = [
            (key, "mvdsvc_svc", "p_off" if key == "person_off" else "p_a", key, None)
            for key in (
                "live",
                "live_later",
                "signed_out",
                "idle",
                "run_out",
                "token_out",
                "token_revoked",
                "person_off",
                "session_gone",
            )
        ]
        grants.append(("revoked", "mvdsvc_svc", "p_a", "live", past))
        grants.append(("service_off", "mvdsvc_off", "p_a", "live", None))
        for grant, client_id, who, session, revoked in grants:
            conn.execute(
                "INSERT INTO oidc_grant (id, client_id, principal, session_hash, issuer,"
                " auth_time, by_passkey, created_at, revoked_at)"
                " VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?)",
                (grant, client_id, who, session, MVD, past, revoked),
            )
    store.close()
    again = Store(path, [identity.SCHEMA, sessions.SCHEMA, oidc_module.SCHEMA])
    try:
        with again.reading() as conn:
            rows = conn.execute("SELECT id, logout_at, revoked_at, from_before FROM oidc_grant")
            found = {str(r[0]): tuple(r[1:]) for r in rows}
            uris = {str(r[0]) for r in conn.execute("SELECT logout_uri FROM oidc_service")}
    finally:
        again.close()
    standing = {key for key, row in found.items() if row[0] is None}
    assert standing == {"live", "live_later"}
    assert all(found[key] == (None, None, 1) for key in standing)
    # What had ended stays ended, also when the person is made active again.
    assert all(row[1] is not None for key, row in found.items() if key not in standing)
    assert found["revoked"][1] == past
    assert uris == {LOGOUT}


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


# -- a sign-in that only runs out --------------------------------------------------


def _idle(core: Core, sid: str) -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET last_seen_at = ? WHERE hash = ?", (past, digest(sid)))


def _run_out(core: Core, sid: str) -> None:
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET expires_at = ? WHERE hash = ?", (past, digest(sid)))
        conn.execute(
            "UPDATE token SET expires_at = ? WHERE id ="
            " (SELECT token FROM web_session WHERE hash = ?)",
            (past, digest(sid)),
        )


@pytest.mark.parametrize("over", [_idle, _run_out])
def test_a_service_that_polls_after_the_session_ran_out_gets_no_message(
    core: Core, client: TestClient, service: Service, over: Callable[[Core, str], None]
) -> None:
    svc, who, sid, signed, _ = _ready(core, client)
    over(core, sid)
    assert core.oidc.userinfo(signed["access_token"]) is None
    for _ in range(2):
        answer = _refresh(client, svc, signed["refresh_token"])
        assert answer.json()["error"] == "invalid_grant"
    assert core.signouts.run() == 0
    assert _audit(core) == []
    # What does end it still reaches the service, with its own reason.
    core.identities.set_active(who.id, False)
    assert core.signouts.run() == 1
    assert "reason=person" in _audit(core)[0].target


@pytest.mark.parametrize("over", [_idle, _run_out])
def test_a_forward_request_after_the_session_ran_out_sends_nothing(
    core: Core, client: TestClient, service: Service, over: Callable[[Core, str], None]
) -> None:
    host = "app.example.test"
    uris = [f"https://{host}/_mvd/callback"]
    _register(client, _admin(core), "app", redirect_uris=uris, forward=True, logout_uri=LOGOUT)
    who = _person(core, "person-a", "app")
    sid = _passkey_session(core, who.id)
    cookie, _ = _forward_sign_in(client, sid, host=host)
    app = core.oidc.forward_service(host)
    assert app is not None
    token = cookie.split("=", 1)[-1]
    assert core.oidc.forward_user(app, token) is not None
    over(core, sid)
    assert core.oidc.forward_user(app, token) is None
    assert core.signouts.run() == 0
    assert _audit(core) == []


def test_a_token_that_runs_out_before_its_session_sends_nothing(
    core: Core, client: TestClient, service: Service
) -> None:
    """A replaced token gets an earlier end; that is running out, not a sign-out."""
    svc, _, _, signed, _ = _ready(core, client)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE token SET expires_at = ?", (past,))
    assert _refresh(client, svc, signed["refresh_token"]).status_code == 400
    assert core.signouts.run() == 0


# -- a token used twice ------------------------------------------------------------


@pytest.mark.parametrize("how", ["refresh", "code"])
def test_reuse_ends_every_sign_in_that_shares_the_session_id(
    core: Core, client: TestClient, service: Service, how: str
) -> None:
    svc, who, sid, first, admin = _ready(core, client)
    second = _sign_in(client, svc, sid)
    assert second["claims"]["sid"] == first["claims"]["sid"]
    other = _register(client, admin, "other", logout_uri=LOGOUT)
    core.permissions.grant(
        who, by=who, bootstrap=True, pattern="core.service.use", scope="service:other"
    )
    elsewhere = _sign_in(client, other, sid)
    apart = _sign_in(client, svc, _passkey_session(core, who.id))
    if how == "refresh":
        assert _refresh(client, svc, first["refresh_token"]).status_code == 200
        assert _refresh(client, svc, first["refresh_token"]).status_code == 400
    else:
        code, verifier = _code(client, svc["client_id"], sid)
        assert _exchange(client, svc, code, verifier).status_code == 200
        assert _exchange(client, svc, code, verifier).status_code == 400
    assert core.oidc.userinfo(second["access_token"]) is None
    assert _refresh(client, svc, second["refresh_token"]).status_code == 400
    # Another service and another session are not touched.
    assert core.oidc.userinfo(elsewhere["access_token"]) is not None
    assert core.oidc.userinfo(apart["access_token"]) is not None
    assert core.signouts.run() == 1
    assert _verified(client, service.got[0][1])["sid"] == first["claims"]["sid"]
    assert "reason=sign-in" in _audit(core)[0].target
    assert core.signouts.run() == 0


def test_an_old_token_does_not_end_a_later_sign_in(
    core: Core, client: TestClient, service: Service
) -> None:
    svc, _, sid, first, _ = _ready(core, client)
    _refresh(client, svc, first["refresh_token"])
    _refresh(client, svc, first["refresh_token"])
    assert core.signouts.run() == 1
    later = _sign_in(client, svc, sid)
    _refresh(client, svc, first["refresh_token"])
    assert core.oidc.userinfo(later["access_token"]) is not None
    assert core.signouts.run() == 0


def test_a_sign_in_made_before_the_message_goes_ends_with_it(
    core: Core, client: TestClient, service: Service
) -> None:
    """The service ends every session with this ``sid``, so MVD does too."""
    svc, _, sid, first, _ = _ready(core, client)
    _refresh(client, svc, first["refresh_token"])
    _refresh(client, svc, first["refresh_token"])
    between = _sign_in(client, svc, sid)
    assert core.signouts.run() == 1
    assert core.oidc.userinfo(between["access_token"]) is None
    assert core.signouts.run() == 0


# -- upkeep ------------------------------------------------------------------------


def test_the_watch_reads_only_open_sign_ins(core: Core) -> None:
    with core.store.reading() as conn:
        plan = [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + WATCH)]
    assert "SCAN g USING INDEX oidc_grant_open" in plan
    assert not [step for step in plan if step.startswith("SCAN") and " g " not in step]


def test_a_sign_in_whose_session_is_gone_is_no_longer_watched(
    core: Core, client: TestClient, service: Service
) -> None:
    svc = _register(client, _admin(core))  # also without a sign-out address
    who = _person(core, "person-a", "svc")
    sid, live = _passkey_session(core, who.id), _passkey_session(core, who.id)
    _sign_in(client, svc, sid)
    standing = _sign_in(client, svc, live)
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM web_session WHERE hash = ?", (digest(sid),))
    assert core.signouts.run() == 0
    with core.store.reading() as conn:
        rows = conn.execute("SELECT session_hash FROM oidc_grant WHERE logout_at IS NULL")
        assert [str(r[0]) for r in rows] == [digest(live)]
    assert core.oidc.userinfo(standing["access_token"]) is not None


def test_old_messages_are_cleaned_when_nothing_ended(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    assert core.signouts.run() == 1

    def kept() -> int:
        with core.store.reading() as conn:
            return int(conn.execute("SELECT count(*) FROM oidc_logout").fetchone()[0])

    core.signouts.run(now=datetime.now(UTC) + timedelta(days=KEEP_DAYS - 1))
    assert kept() == 1
    core.signouts.run(now=datetime.now(UTC) + timedelta(days=KEEP_DAYS + 1))
    assert kept() == 0


# -- time limits -------------------------------------------------------------------


def test_a_dripping_answer_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))

    def drip() -> None:
        conn, _ = listener.accept()
        with conn, contextlib.suppress(OSError):
            conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            while not stop.wait(0.1):
                conn.sendall(b"x")

    threading.Thread(target=drip, daemon=True).start()
    monkeypatch.setattr("mvd.core.signout.SCHEME", "http://")
    monkeypatch.setattr("mvd.core.signout.TIMEOUT", 0.5)
    # A backstop, so that a missing deadline fails this test instead of hanging it.
    backstop = threading.Timer(5, stop.set)
    backstop.start()
    began = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            http_send(f"http://127.0.0.1:{listener.getsockname()[1]}/logout", "a.b.c")
        assert time.monotonic() - began < 3
    finally:
        stop.set()
        backstop.cancel()
        listener.close()


def test_a_slow_name_lookup_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow(*args: Any, **kwargs: Any) -> Any:
        release.wait(5)
        raise socket.gaierror("no such name")

    monkeypatch.setattr("socket.getaddrinfo", slow)
    monkeypatch.setattr("mvd.core.signout.TIMEOUT", 0.5)
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    began = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            http_send("https://svc.example.test/logout", "a.b.c")
        assert time.monotonic() - began < 3
    finally:
        release.set()


def test_a_send_past_its_deadline_counts_as_failed(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    service.fail = [TimeoutError()] * MAX_TRIES
    now = datetime.now(UTC)
    for hour in range(MAX_TRIES):
        assert core.signouts.run(now=now + timedelta(hours=hour)) == 0
    [entry] = _audit(core)
    assert entry.outcome == "failed"
    assert "TimeoutError" in entry.target


def test_a_round_has_a_time_budget(
    core: Core, client: TestClient, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, who, sid, _, _ = _ready(core, client)
    sessions = [sid, *(_passkey_session(core, who.id) for _ in range(3))]
    for other in sessions[1:]:
        _sign_in(client, svc, other)
    for each in sessions:
        core.sessions.end(each)
    clock = [0.0]
    monkeypatch.setattr("mvd.core.signout.monotonic", lambda: clock[0])

    def slow(url: str, token: str) -> None:
        clock[0] += ROUND_SECONDS * 0.6

    core.signouts.send = slow
    assert core.signouts.run() == 2
    assert core.signouts.run() == 2  # the rest goes in the next round


def test_a_slow_service_does_not_hold_up_the_other_rounds(
    core: Core, client: TestClient, service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    core.sessions.end(sid)
    posting, release, woke = threading.Event(), threading.Event(), threading.Event()

    def stuck(url: str, token: str) -> None:
        posting.set()
        release.wait(10)

    def wakes(core: Core) -> int:
        if posting.wait(5):
            woke.set()
        return 0

    core.signouts.send = stuck
    monkeypatch.setattr("mvd.app.wake_send", wakes)
    with TestClient(create_app(core), base_url=MVD):
        try:
            assert woke.wait(5)
            assert not release.is_set()
        finally:
            release.set()


# -- the upgrade -------------------------------------------------------------------


def test_what_the_first_round_finds_already_without_the_right_is_not_announced(
    core: Core, client: TestClient, service: Service
) -> None:
    """The upgrade cannot weigh rights in SQL, so the first round does it."""
    svc, who, _, signed, _ = _ready(core, client)
    other = _person(core, "person-b", "svc")
    kept_sid = _passkey_session(core, other.id)
    kept = _sign_in(client, svc, kept_sid)
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_grant SET sid = NULL, from_before = 1")
        conn.execute("DELETE FROM grant_entry WHERE principal = ?", (who.id,))
    assert core.signouts.run() == 0
    assert _audit(core) == []
    assert core.oidc.userinfo(signed["access_token"]) is None
    # The one that still stood keeps working and is announced when it ends.
    assert core.oidc.userinfo(kept["access_token"]) is not None
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM grant_entry WHERE principal = ?", (other.id,))
    assert core.signouts.run() == 1


def test_an_end_between_the_upgrade_and_the_first_round_is_announced(
    core: Core, client: TestClient, service: Service
) -> None:
    _, _, sid, _, _ = _ready(core, client)
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_grant SET sid = NULL, from_before = 1")
    core.sessions.end(sid)
    assert core.signouts.run() == 1
