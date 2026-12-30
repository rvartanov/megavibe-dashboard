"""Staying signed in on a device: how long it lasts, what it can no longer do after a while, and
the person's own list of devices. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_credentials import MVD, ORIGIN, PASSWORD, browser, ready
from test_passkeys import SESSION, SESSION_COOKIE, Device, add_passkey, sign_in_token, sql

from mvd.app import build_core, create_app, database_schemas
from mvd.core.approvals import RequestContext, request_digest, serving
from mvd.core.context import Core, SignInAgain
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import digest, iso
from mvd.core.web import device_name

DEVICES = "/api/core/account/devices"
PHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like"
    " Gecko) Version/19.0 Mobile/15E148 Safari/604.1"
)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def with_passkey(core: Core, name: str = "person-a", tag: int = 0) -> tuple[Principal, Device]:
    who = core.identities.add(name, Kind.PERSON)
    client = browser(core)
    link = {"secret": core.sessions.new_link(who.id)}
    assert client.post(f"{SESSION}/link", json=link, headers=ORIGIN).is_success
    device = Device(tag=tag)
    add_passkey(client, device)
    assert client.delete(SESSION, headers=ORIGIN).is_success
    return who, device


def sign_in(client: TestClient, device: Device, remember: bool | None = True) -> Any:
    options = client.post(f"{SESSION}/passkey/options", headers=ORIGIN).json()
    body: dict[str, Any] = {"credential": device.get(options)}
    if remember is not None:
        body["remember"] = remember
    headers = {**ORIGIN, "User-Agent": PHONE}
    answer = client.post(f"{SESSION}/passkey", json=body, headers=headers)
    assert answer.status_code == 200, answer.text
    return answer


def age(core: Core, *, seen: timedelta, started: timedelta | None = None) -> None:
    now = datetime.now(UTC)
    sql(core, "UPDATE web_session SET last_seen_at = ?", iso(now - seen))
    if started is not None:
        sql(core, "UPDATE web_session SET created_at = ?", iso(now - started))


def session(client: TestClient) -> dict[str, Any]:
    found: dict[str, Any] = client.get("/api/core/me").json()["session"]
    return found


def test_a_remembered_device_stays_signed_in_and_the_cookie_lasts(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    cookie = sign_in(client, key).headers["set-cookie"]
    seconds = int(cookie.lower().split("max-age=")[1].split(";")[0])
    assert timedelta(days=89) < timedelta(seconds=seconds) <= timedelta(days=90)
    age(core, seen=timedelta(days=29), started=timedelta(days=29))
    assert client.get("/api/core/me").status_code == 200
    age(core, seen=timedelta(days=31))
    assert client.get("/api/core/me").status_code == 401


def test_without_the_choice_nothing_changes(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key, remember=None)
    assert session(client)["remembered"] is False
    age(core, seen=timedelta(minutes=31))
    assert client.get("/api/core/me").status_code == 401


def test_after_a_pause_it_is_no_strong_sign_in_until_the_passkey_again(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    assert session(client) | {"started_at": ""} == {
        "started_at": "",
        "strong": True,
        "remembered": True,
        "lapsed": False,
    }
    age(core, seen=timedelta(minutes=31))
    # The visit itself must not make it look as if the session had been in use all along.
    for _ in range(3):
        assert session(client)["lapsed"] is True
        assert session(client)["strong"] is False
    sign_in(client, key)
    assert session(client)["strong"] is True


def test_in_use_all_day_it_still_lapses_after_twelve_hours(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    age(core, seen=timedelta(minutes=1), started=timedelta(hours=11))
    assert session(client)["strong"] is True
    age(core, seen=timedelta(minutes=1), started=timedelta(hours=13))
    assert session(client)["strong"] is False


def test_a_lapsed_device_manages_no_sign_in_methods(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    age(core, seen=timedelta(minutes=31), started=timedelta(minutes=5))
    refused = client.post("/api/core/passkeys/options", headers=ORIGIN)
    assert refused.status_code == 403


def test_a_lapsed_device_does_nothing_risky_and_the_rest_goes_on(core: Core) -> None:
    who, key = with_passkey(core)
    core.permissions.grant(who, by=who, role="admin", bootstrap=True)
    for name in ("system.machine.ssh", "core.service.manage"):
        core.permissions.grant(who, by=who, pattern=name, bootstrap=True)
    client = browser(core)
    sign_in(client, key)
    age(core, seen=timedelta(hours=1))
    live = core.sessions.lookup(client.cookies[SESSION_COOKIE])
    assert live is not None
    ran: list[str] = []
    with pytest.raises(SignInAgain):
        core.perform(live.principal, "system.machine.ssh", lambda: ran.append("x"))
    assert ran == []
    wanted = {"right": "ssh", "minutes": 5, "reason": "look"}
    refused = client.post("/api/system/machines/server-a/sessions", json=wanted, headers=ORIGIN)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    assert client.get("/api/core/principals").status_code == 200
    sign_in(client, key)
    after = client.post("/api/system/machines/server-a/sessions", json=wanted, headers=ORIGIN)
    assert after.status_code != 403  # no such machine here, but no longer the sign-in


def grant_at_a_service(core: Core, sid: str, who: Principal) -> None:
    sql(
        core,
        "INSERT INTO oidc_service (client_id, name, redirect_uris, created_at, created_by, salt)"
        " VALUES ('c', 'svc', '[]', '2026-01-01T00:00:00+00:00', 'x', '')",
    )
    sql(
        core,
        "INSERT INTO oidc_grant (id, client_id, principal, session_hash, issuer, auth_time,"
        " by_passkey, created_at) VALUES ('g', 'c', ?, ?, 'i', 1, 1, '2026-01-01T00:00:00+00:00')",
        who.id,
        digest(sid),
    )


def test_confirming_keeps_the_device_and_its_sign_ins_at_services(core: Core) -> None:
    who, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    old = client.cookies[SESSION_COOKIE]
    ref = core.sessions.devices(who)[0].ref
    grant_at_a_service(core, old, who)
    age(core, seen=timedelta(days=2), started=timedelta(days=2))
    sign_in(client, key)
    new = client.cookies[SESSION_COOKIE]
    assert new != old
    assert core.sessions.lookup(old) is None
    assert [d.ref for d in core.sessions.devices(who)] == [ref]
    assert session(client)["strong"] is True
    with core.store.reading() as conn:
        assert conn.execute("SELECT session_hash FROM oidc_grant").fetchone()[0] == digest(new)


def test_confirming_without_remember_keeps_the_services_for_an_ordinary_session(
    core: Core,
) -> None:
    who, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    grant_at_a_service(core, client.cookies[SESSION_COOKIE], who)
    sign_in(client, key, remember=False)
    new = client.cookies[SESSION_COOKIE]
    assert [d.remembered for d in core.sessions.devices(who)] == [False]
    with core.store.reading() as conn:
        assert conn.execute("SELECT session_hash FROM oidc_grant").fetchone()[0] == digest(new)
    age(core, seen=timedelta(hours=1))
    assert core.sessions.lookup(new) is None


def test_a_lapsed_device_files_no_proposal(core: Core) -> None:
    _who, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    age(core, seen=timedelta(hours=1))
    live = core.sessions.lookup(client.cookies[SESSION_COOKIE])
    assert live is not None
    asking = RequestContext(request_digest("POST", "/x", "", b""), "POST /x", propose=True)
    # Not for a risky action, and not for any other either.
    for action in ("monitoring.registry.manage", "core.principal.manage"):
        with serving(asking), pytest.raises(SignInAgain):
            core.perform(live.principal, action, lambda: None)
    using = RequestContext(
        request_digest("POST", "/x", "", b""), "POST /x", proposal="pr_" + "0" * 24
    )
    with serving(using), pytest.raises(SignInAgain):
        core.perform(live.principal, "core.principal.manage", lambda: None)
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM proposal").fetchone()[0] == 0


def test_a_lapsed_device_adds_no_push_device(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    body = {"endpoint": "https://push.example.test/x", "keys": {"p256dh": "x", "auth": "y"}}
    assert client.post("/api/core/push/devices", json=body, headers=ORIGIN).status_code == 422
    age(core, seen=timedelta(hours=1))
    refused = client.post("/api/core/push/devices", json=body, headers=ORIGIN)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    assert client.get("/api/core/push/devices").json() == []


def test_a_remembered_session_does_not_count_on_a_public_entrance(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    sid = client.cookies[SESSION_COOKIE]
    outside = TestClient(create_app(core, public_listener=True), base_url=MVD)
    for cookie in (
        f"{SESSION_COOKIE}={sid}",
        f"a=b; {SESSION_COOKIE}={sid}; c=d",
        f"{SESSION_COOKIE} ={sid}",
        f"a=b;\t{SESSION_COOKIE}\t= {sid}",
        f"{SESSION_COOKIE}\xa0={sid}",
        f"{SESSION_COOKIE}=x; {SESSION_COOKIE} ={sid}",
    ):
        sent = {b"Cookie": cookie.encode("latin-1")}
        assert outside.get("/api/core/me", headers=sent).status_code == 401, cookie
    assert client.get("/api/core/me").status_code == 200
    # A session that is not remembered is as before.
    sign_in(client, key, remember=False)
    cookie = f"{SESSION_COOKIE}={client.cookies[SESSION_COOKIE]}"
    assert outside.get("/api/core/me", headers={"Cookie": cookie}).status_code == 200


def test_someone_else_in_the_same_browser_starts_afresh(core: Core) -> None:
    who, key = with_passkey(core)
    other, other_key = with_passkey(core, "person-b", tag=1)
    client = browser(core)
    sign_in(client, key)
    old = client.cookies[SESSION_COOKIE]
    grant_at_a_service(core, old, who)
    sign_in(client, other_key)
    assert core.sessions.devices(who) == []
    assert len(core.sessions.devices(other)) == 1
    with core.store.reading() as conn:
        assert conn.execute("SELECT session_hash FROM oidc_grant").fetchone()[0] == digest(old)


def test_a_signed_out_device_does_not_come_back_by_signing_in(core: Core) -> None:
    who, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    ref = core.sessions.devices(who)[0].ref
    assert core.sessions.end_device(who, ref)
    sign_in(client, key)
    assert core.sessions.devices(who)[0].ref != ref


def test_a_database_with_open_sessions_moves_on(tmp_path: Path) -> None:
    from mvd.core import sessions
    from mvd.core.storage import Schema, Store

    path = tmp_path / "mvd.db"
    names = [s for s in database_schemas() if s.name in ("identity",)]
    older = Schema("sessions", sessions.SCHEMA.migrations[:2])
    store = Store(path, [*names, older])
    with store.transaction() as conn:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        conn.execute(
            "INSERT INTO principal (id, name, kind, active, created_at) VALUES"
            " ('p', 'person-a', 'person', 1, 't')"
        )
        conn.execute(
            "INSERT INTO token (id, principal, hash, label, created_at) VALUES"
            " ('t', 'p', 'h', 'l', 't')"
        )
        for key in ("a", "b"):
            conn.execute(
                "INSERT INTO web_session (hash, principal, token, created_at, last_seen_at,"
                " expires_at) VALUES (?, 'p', 't', 't', 't', 't')",
                (key,),
            )
    store.close()
    store = Store(path, [*names, sessions.SCHEMA])
    try:
        with store.reading() as conn:
            rows = conn.execute("SELECT remembered, lapsed_at, device, ref FROM web_session")
            found = [tuple(r) for r in rows]
    finally:
        store.close()
    assert [r[:3] for r in found] == [(0, None, ""), (0, None, "")]
    assert len({r[3] for r in found}) == 2


def test_a_background_check_sees_the_lapse_without_a_visit(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    stored = digest(client.cookies[SESSION_COOKIE])
    age(core, seen=timedelta(hours=2))
    live = core.sessions.live_by_digest(stored)
    assert live is not None
    assert live.lapsed
    assert not live.strong
    assert not core.sessions.ran_out(stored)


def test_a_token_or_a_link_is_never_remembered(core: Core) -> None:
    who = core.identities.add("person-b", Kind.PERSON)
    token_id, token = core.identities.issue_token(who.id, "test")
    core.sessions.start(token_id, remember=True)
    client = browser(core)
    sent = client.post(SESSION, json={"token": token, "remember": True}, headers=ORIGIN)
    assert sent.status_code == 200
    with core.store.reading() as conn:
        assert {r[0] for r in conn.execute("SELECT remembered FROM web_session")} == {0}


def test_a_password_with_a_second_step_can_be_remembered(core: Core) -> None:
    who, phone = ready(core)
    client = browser(core)
    body = {"name": who.name, "password": PASSWORD}
    assert client.post(f"{SESSION}/password", json=body, headers=ORIGIN).is_success
    step = {"code": phone.code(), "remember": True}
    assert client.post(f"{SESSION}/second-step", json=step, headers=ORIGIN).status_code == 200
    age(core, seen=timedelta(days=3), started=timedelta(days=3))
    assert session(client)["remembered"] is True
    row = core.sessions.devices(who)[0]
    assert datetime.fromisoformat(row.expires_at) > datetime.now(UTC) + timedelta(days=80)


def test_the_list_shows_your_devices_and_signs_one_out(core: Core) -> None:
    who, key = with_passkey(core)
    other, other_key = with_passkey(core, "person-b", tag=1)
    here, phone, stranger = browser(core), browser(core), browser(core)
    sign_in(here, key, remember=False)
    sign_in(phone, key)
    sign_in(stranger, other_key)
    shown = here.get(DEVICES).json()["devices"]
    assert len(shown) == 2
    assert [d["remembered"] for d in shown if d["current"]] == [False]
    lost = next(d for d in shown if not d["current"])
    assert lost["device"] == "Safari / iPhone"
    assert lost["remembered"] is True
    assert client_id(phone) not in here.get(DEVICES).text  # the digest stays in the store
    assert here.delete(f"{DEVICES}/{lost['id']}", headers=ORIGIN).status_code == 200
    assert phone.get("/api/core/me").status_code == 401
    assert here.get("/api/core/me").status_code == 200
    theirs = core.sessions.devices(other)[0].ref
    assert here.delete(f"{DEVICES}/{theirs}", headers=ORIGIN).status_code == 404
    assert stranger.get("/api/core/me").status_code == 200
    ends = [e for e in core.audit.entries() if e.action == "core.session.end"]
    assert [(e.actor, e.outcome) for e in ends] == [(who.actor, "ok")]


def client_id(client: TestClient) -> str:
    return digest(client.cookies[SESSION_COOKIE])


def test_sign_out_everywhere_else_also_from_a_lapsed_device(core: Core) -> None:
    _, key = with_passkey(core)
    here, first, second = browser(core), browser(core), browser(core)
    for client in (here, first, second):
        sign_in(client, key)
    age(core, seen=timedelta(days=2), started=timedelta(days=2))
    assert session(here)["strong"] is False
    assert here.delete(DEVICES, headers=ORIGIN).json() == {"ended": 2}
    assert [c.get("/api/core/me").status_code for c in (here, first, second)] == [200, 401, 401]


def test_a_token_neither_sees_nor_ends_devices(core: Core) -> None:
    who, key = with_passkey(core)
    phone = browser(core)
    sign_in(phone, key)
    ref = core.sessions.devices(who)[0].ref
    token = core.identities.issue_token(who.id, "test")[1]
    pasted = browser(core)
    assert sign_in_token(pasted, token).status_code == 200
    bearer = {"Authorization": f"Bearer {token}"}
    for client, headers in ((pasted, ORIGIN), (browser(core), {**ORIGIN, **bearer})):
        assert client.get(DEVICES, headers=headers).status_code == 403
        assert client.delete(f"{DEVICES}/{ref}", headers=headers).status_code == 403
        assert client.delete(DEVICES, headers=headers).status_code == 403
    assert phone.get("/api/core/me").status_code == 200


def test_another_origin_cannot_sign_a_device_out(core: Core) -> None:
    _, key = with_passkey(core)
    client = browser(core)
    sign_in(client, key)
    foreign = {"Origin": "https://evil.example.test"}
    assert client.delete(DEVICES, headers=foreign).status_code == 403


def test_removing_the_passkey_ends_what_it_remembered(core: Core) -> None:
    who, key = with_passkey(core)
    phone, laptop = browser(core), browser(core)
    sign_in(phone, key)
    sign_in(laptop, key)
    second = Device(tag=2)
    add_passkey(laptop, second)
    sign_in(laptop, second)
    oldest = min(core.passkeys.list_own(who), key=lambda p: p["created_at"])
    assert laptop.delete(f"/api/core/passkeys/{oldest['id']}", headers=ORIGIN).is_success
    assert phone.get("/api/core/me").status_code == 401
    assert laptop.get("/api/core/me").status_code == 200


@pytest.mark.parametrize(
    ("sent", "shown"),
    [
        (PHONE, "Safari / iPhone"),
        ("Mozilla/5.0 (Macintosh) Chrome/140.0 Safari/537.36", "Chrome / Mac"),
        ("Mozilla/5.0 (Windows NT 10.0) Chrome/140.0 Safari/537.36 Edg/140.0", "Edge / Windows"),
        ("<script>alert(1)</script>", ""),
        (None, ""),
    ],
)
def test_the_device_name_only_holds_known_words(sent: str | None, shown: str) -> None:
    assert device_name(sent) == shown
