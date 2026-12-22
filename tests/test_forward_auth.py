"""Forward sign-in for services without sign-in code (ADR 0005 decision 4): the estate proxy
asks MVD before every request, the browser signs in at MVD once, and the service's host gets
its own cookie through a one-time code; MVD's session cookie never leaves MVD."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.oauth import digest
from mvd.core.oidc import ServiceError
from mvd.core.sessions import COOKIE
from mvd.core.web_oidc import BROWSER_COOKIE, FORWARD_AUTH, FORWARD_COOKIE

MVD = "https://mvd.example.test"
HOST = "svc.example.test"
OTHER = "other.example.test"
HTML = "text/html,application/xhtml+xml"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        yield c


def _admin(core: Core) -> dict[str, str]:
    who = core.identities.by_name("admin")
    if who is None:
        who = core.identities.add("admin", Kind.PERSON)
        core.permissions.grant(who, by=who, bootstrap=True, role="admin")
        core.permissions.grant(who, by=who, bootstrap=True, pattern="core.service.manage")
    return strong_headers(core, core.identities.issue_token(who.id, "test")[1])


def _register(client: TestClient, core: Core, name: str = "svc", host: str = HOST) -> Any:
    made = client.post(
        "/api/core/services",
        json={"name": name, "redirect_uris": [f"https://{host}/_mvd/callback"], "forward": True},
        headers=_admin(core),
    )
    assert made.status_code == 201, made.text
    return made.json()


def _person(core: Core, name: str = "person-a", *services: str) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    for service in services:
        core.permissions.grant(
            who, by=who, bootstrap=True, pattern="core.service.use", scope=f"service:{service}"
        )
    return who


def _passkey_session(core: Core, person_id: str) -> str:
    token_id, _ = core.identities.issue_token(person_id, "passkey")
    key = secrets.token_hex(4)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (f"pk_{key}", person_id, f"cred-{key}", token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    return sid


def _ask(
    client: TestClient,
    uri: str = "/page?x=1",
    *,
    host: str = HOST,
    cookies: dict[str, str] | None = None,
    method: str = "GET",
    accept: str = HTML,
    proto: str = "https",
    extra: dict[str, str] | None = None,
) -> Any:
    """What the proxy sends for one request to the service."""
    client.cookies.clear()
    headers = {
        "X-Forwarded-Host": host,
        "X-Forwarded-Proto": proto,
        "X-Forwarded-Uri": uri,
        "X-Forwarded-Method": method,
        "Accept": accept,
        **(extra or {}),
    }
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return client.get(FORWARD_AUTH, headers=headers)


def _set_cookies(answer: Any) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in answer.headers.get_list("set-cookie"):
        name, _, rest = line.partition("=")
        found[name] = line if not rest.split(";")[0] else rest.split(";")[0]
    return found


def _cookie_line(answer: Any, name: str) -> str:
    lines: list[str] = answer.headers.get_list("set-cookie")
    return next(c for c in lines if c.startswith(name + "="))


def _sign_in(
    client: TestClient, sid: str, uri: str = "/page?x=1", host: str = HOST
) -> tuple[str, Any]:
    """The whole forward sign-in: ``(service cookie, callback answer)``."""
    start = _ask(client, uri, host=host)
    assert start.status_code == 302, start.text
    browser = _set_cookies(start)[BROWSER_COOKIE]
    target = urlsplit(start.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == MVD + "/oidc/authorize"
    client.cookies.clear()
    back = client.get(target.path + "?" + target.query, headers={"Cookie": f"{COOKIE}={sid}"})
    assert back.status_code == 303, back.text
    callback = urlsplit(back.headers["location"])
    assert callback.netloc == host
    assert callback.path == "/_mvd/callback"
    done = _ask(
        client,
        callback.path + "?" + callback.query,
        host=host,
        cookies={BROWSER_COOKIE: browser},
    )
    return _set_cookies(done).get(FORWARD_COOKIE, ""), done


def test_a_forward_service_has_one_callback_and_no_secret(core: Core, client: TestClient) -> None:
    made = _register(client, core)
    assert made["client_secret"] is None
    assert made["forward_host"] == HOST
    admin = _admin(core)
    for body in (
        {"redirect_uris": [f"https://{HOST}/callback"]},
        {"redirect_uris": [f"https://{OTHER}/_mvd/callback", f"https://{OTHER}/x"]},
        {"redirect_uris": [f"https://{OTHER}/_mvd/callback?x=1"]},
        {"redirect_uris": [f"https://{OTHER}/_mvd/callback"], "confidential": True},
        {"redirect_uris": [f"https://{HOST}/_mvd/callback"]},  # the host is taken
    ):
        refused = client.post(
            "/api/core/services", json={"name": "svc2", "forward": True, **body}, headers=admin
        )
        assert refused.status_code == 400, body
    rotate = client.post("/api/core/services/svc/secret", headers=admin)
    assert rotate.status_code == 404


def test_a_full_forward_sign_in_gives_the_service_its_own_cookie(
    core: Core, client: TestClient
) -> None:
    made = _register(client, core)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    cookie, done = _sign_in(client, sid)
    assert done.status_code == 303
    assert done.headers["location"] == f"https://{HOST}/page?x=1"
    line = _cookie_line(done, FORWARD_COOKIE).lower()
    for part in ("secure", "httponly", "samesite=lax", "max-age=3600", "path=/"):
        assert part in line
    assert "domain=" not in line
    assert sid not in str(done.headers)  # MVD's session never reaches the service's host

    answer = _ask(client, cookies={FORWARD_COOKIE: cookie})
    assert answer.status_code == 200
    assert answer.headers["x-mvd-user"] == core.oidc.subject(made["client_id"], who.id)
    assert answer.headers["x-mvd-user"] != who.id
    assert answer.headers["x-mvd-name"] == "person-a"
    assert answer.headers["x-mvd-amr"] == "pop user"
    assert int(answer.headers["x-mvd-auth-time"]) > 0
    assert answer.headers["cache-control"] == "no-store"
    # The sign-in itself is audited once as the use of the service.
    uses = [e for e in core.audit.recent(50) if e.action == "core.service.use"]
    assert len(uses) == 1


def test_a_forward_password_sign_in_never_claims_a_passkey(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    token_id, _ = core.identities.issue_token(who.id, "password sign-in")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO password_token (token, principal, second_step) VALUES (?, ?, 'totp')",
            (token_id, who.id),
        )
    sid, _, _ = core.sessions.start(token_id)
    cookie, _ = _sign_in(client, sid)
    answer = _ask(client, cookies={FORWARD_COOKIE: cookie})
    assert answer.status_code == 200
    assert answer.headers["x-mvd-amr"] == "pwd otp mfa"


def test_signing_out_of_mvd_ends_the_service_session_at_once(
    core: Core, client: TestClient
) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    cookie, _ = _sign_in(client, sid)
    assert _ask(client, cookies={FORWARD_COOKIE: cookie}).status_code == 200
    core.sessions.end(sid)
    assert _ask(client, cookies={FORWARD_COOKIE: cookie}).status_code == 302
    assert _ask(client, cookies={FORWARD_COOKIE: cookie}, accept="*/*").status_code == 401


def test_losing_the_grant_or_disabling_the_service_ends_it(core: Core, client: TestClient) -> None:
    _register(client, core)
    _register(client, core, "svc-b", OTHER)
    who = _person(core, "person-a", "svc", "svc-b")
    sid = _passkey_session(core, who.id)
    cookie, _ = _sign_in(client, sid)
    other, _ = _sign_in(client, sid, host=OTHER)
    for grant in core.permissions.grants(who):
        if grant.scope == "service:svc":
            core.permissions.revoke(grant.id)
    disabled = client.post("/api/core/services/svc-b/disable", headers=_admin(core))
    assert disabled.status_code == 200
    assert _ask(client, host=OTHER, cookies={FORWARD_COOKIE: other}).status_code == 403
    with core.store.reading() as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM oidc_forward_session f JOIN oidc_service s"
            " ON s.client_id = f.client_id WHERE s.name = 'svc-b'"
        ).fetchone()[0]
    assert left == 0
    assert _ask(client, cookies={FORWARD_COOKIE: cookie}).status_code == 302


def test_a_cookie_of_one_service_does_not_open_another(core: Core, client: TestClient) -> None:
    _register(client, core)
    _register(client, core, "svc-b", OTHER)
    who = _person(core, "person-a", "svc", "svc-b")
    sid = _passkey_session(core, who.id)
    cookie, _ = _sign_in(client, sid)
    assert _ask(client, host=OTHER, cookies={FORWARD_COOKIE: cookie}).status_code == 302


def test_a_code_for_another_browser_signs_no_one_in(core: Core, client: TestClient) -> None:
    """Login cross-site request forgery: an attacker's own callback link, opened in the
    victim's browser, fails because the start belongs to the attacker's browser."""
    _register(client, core)
    attacker = _person(core, "person-b", "svc")
    sid = _passkey_session(core, attacker.id)
    start = _ask(client)
    target = urlsplit(start.headers["location"])
    client.cookies.clear()
    back = client.get(target.path + "?" + target.query, headers={"Cookie": f"{COOKIE}={sid}"})
    callback = urlsplit(back.headers["location"])
    uri = callback.path + "?" + callback.query
    victim = _ask(client, uri, cookies={BROWSER_COOKIE: secrets.token_urlsafe(32)})
    assert victim.status_code == 403
    assert FORWARD_COOKIE not in _set_cookies(victim)
    # The start is spent: the attacker's own browser cannot finish it afterwards either.
    browser = _set_cookies(start)[BROWSER_COOKIE]
    assert _ask(client, uri, cookies={BROWSER_COOKIE: browser}).status_code == 403
    refused = [e for e in core.audit.recent(50) if e.target == "forward-sign-in"]
    assert refused


def test_without_the_grant_the_callback_refuses_quietly(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a")
    sid = _passkey_session(core, who.id)
    cookie, done = _sign_in(client, sid)
    assert done.status_code == 403
    assert cookie == ""


def test_a_script_or_a_form_gets_401_not_a_redirect(core: Core, client: TestClient) -> None:
    _register(client, core)
    assert _ask(client, accept="application/json").status_code == 401
    assert _ask(client, method="POST").status_code == 401
    assert _ask(client, method="HEAD").status_code == 302


@pytest.mark.parametrize(
    "change",
    [
        {"host": "unknown.example.test"},
        {"proto": "http"},
        {"uri": "//evil.example.test/x"},
        {"uri": "no-slash"},
        {"extra": {"X-Forwarded-Host": f"{HOST}, {OTHER}"}},
    ],
)
def test_an_unknown_or_odd_request_is_refused(
    core: Core, client: TestClient, change: dict[str, Any]
) -> None:
    _register(client, core)
    assert _ask(client, **change).status_code == 403


def test_the_default_https_port_names_the_same_service(core: Core, client: TestClient) -> None:
    _register(client, core)
    named = _ask(client, host=f"{HOST}:443")
    assert named.status_code == 302
    # MVD's own address may carry it too: the request is judged (403), not unknown (404).
    assert client.get(FORWARD_AUTH, headers={"Host": "mvd.example.test:443"}).status_code == 403
    for host in (f"{HOST}:8443", f"{HOST}:80", f"{HOST}:443:443", ":443"):
        assert _ask(client, host=host).status_code == 403, host
    who = _person(core, "person-a", "svc")
    _, done = _sign_in(client, _passkey_session(core, who.id), uri="/page")
    assert done.headers["location"] == f"https://{HOST}/page"
    # It is one address, so it is one service.
    again = client.post(
        "/api/core/services",
        json={
            "name": "svc-b",
            "redirect_uris": [f"https://{HOST}:443/_mvd/callback"],
            "forward": True,
        },
        headers=_admin(core),
    )
    assert again.status_code == 400


def test_a_service_registered_with_the_default_port_answers_without_it(
    core: Core, client: TestClient
) -> None:
    _register(client, core, host=f"{HOST}:443")
    assert _ask(client).status_code == 302
    assert _ask(client, host=f"{HOST}:443").status_code == 302
    # A row from before the port was left out of the stored host.
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_service SET forward_host = ?", (f"{HOST}:443",))
    assert _ask(client).status_code == 302
    assert _ask(client, host=f"{HOST}:443").status_code == 302


def test_a_disabled_row_does_not_hide_the_same_host_stored_with_its_port(
    core: Core, client: TestClient
) -> None:
    """Before both forms were one address, one could be disabled and the other registered."""
    _register(client, core)
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE oidc_service SET forward_host = ?, disabled_at = '2026-01-01T00:00:00Z'"
            " WHERE name = ?",
            ("parked.example.test", "svc"),
        )
    _register(client, core, name="svc-new")
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE oidc_service SET forward_host = ? WHERE name = ?", (f"{HOST}:443", "svc-new")
        )
        conn.execute("UPDATE oidc_service SET forward_host = ? WHERE name = ?", (HOST, "svc"))
    assert _ask(client).status_code == 302


def test_another_service_cannot_change_to_a_host_stored_with_its_port(
    core: Core, client: TestClient
) -> None:
    _register(client, core)
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_service SET forward_host = ?", (f"{HOST}:443",))
    _register(client, core, name="svc-other", host="other.example.test")
    with pytest.raises(ServiceError, match="exists"):
        core.oidc.update("svc-other", {"redirect_uris": [f"https://{HOST}/_mvd/callback"]})


def test_a_service_on_another_port_is_not_reached_through_the_default_one(
    core: Core, client: TestClient
) -> None:
    _register(client, core, host=f"{HOST}:8443")
    assert _ask(client, host=f"{HOST}:8443").status_code == 302
    for host in (HOST, f"{HOST}:443", f"{HOST}:8443:443"):
        assert _ask(client, host=host).status_code == 403, host


def test_forward_auth_is_off_on_an_address_that_is_not_mvd(core: Core) -> None:
    with TestClient(
        create_app(core), base_url="https://svc.example.test", follow_redirects=False
    ) as other:
        assert _ask(other).status_code == 404


def test_the_return_address_stays_on_the_service_host(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    _, done = _sign_in(client, sid, uri="/deep/page?a=1&b=2")
    assert done.headers["location"] == f"https://{HOST}/deep/page?a=1&b=2"


def test_an_expired_service_session_signs_in_again(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    cookie, _ = _sign_in(client, sid)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE oidc_forward_session SET expires_at = ? WHERE hash = ?", (past, digest(cookie))
        )
    assert _ask(client, cookies={FORWARD_COOKIE: cookie}).status_code == 302


def test_a_name_never_breaks_a_header(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    with core.store.transaction() as conn:
        conn.execute("UPDATE principal SET name = ? WHERE id = ?", ("Zoë Ångström", who.id))
    sid = _passkey_session(core, who.id)
    cookie, _ = _sign_in(client, sid)
    answer = _ask(client, cookies={FORWARD_COOKIE: cookie})
    assert answer.headers["x-mvd-name"] == quote("Zoë Ångström", safe=" ")


def test_the_token_endpoint_refuses_a_forward_service(core: Core, client: TestClient) -> None:
    made = _register(client, core)
    answer = client.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": "mvdoc_x",
            "client_id": made["client_id"],
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert answer.status_code == 401
    assert answer.json()["error"] == "invalid_client"


def test_the_start_keeps_the_verifier_at_mvd(core: Core, client: TestClient) -> None:
    _register(client, core)
    start = _ask(client)
    params = {k: v[0] for k, v in parse_qs(urlsplit(start.headers["location"]).query).items()}
    assert params["code_challenge_method"] == "S256"
    assert "code_verifier" not in params
    assert params["redirect_uri"] == f"https://{HOST}/_mvd/callback"
    line = _cookie_line(start, BROWSER_COOKIE).lower()
    for part in ("secure", "httponly", "samesite=lax", "path=/"):
        assert part in line


def test_a_comma_in_the_address_is_a_plain_character(core: Core, client: TestClient) -> None:
    _register(client, core)
    who = _person(core, "person-a", "svc")
    sid = _passkey_session(core, who.id)
    cookie, done = _sign_in(client, sid, uri="/api/items?ids=1,2")
    assert done.headers["location"] == f"https://{HOST}/api/items?ids=1,2"
    answer = _ask(client, "/api/items?ids=1,2", cookies={FORWARD_COOKIE: cookie}, accept="*/*")
    assert answer.status_code == 200
