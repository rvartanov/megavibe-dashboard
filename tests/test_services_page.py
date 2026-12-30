"""The Services page (product design 2.5): a service as only a link, its display name and
address, changing it, and turning it on again; what a change ends."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.oauth import OAuthError
from mvd.core.oidc import OIDC
from mvd.core.storage import utc_now

MVD = "https://mvd.example.test"
URL = "https://svc.example.test/"
CALLBACK = "https://svc.example.test/callback"
OTHER = "https://svc.example.test/other"
FORWARD = "https://svc.example.test/_mvd/callback"
SERVICES = "/api/core/services"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as c:
        who = core.identities.add("admin", Kind.PERSON)
        core.permissions.grant(who, by=who, bootstrap=True, role="admin")
        core.permissions.grant(who, by=who, bootstrap=True, pattern="core.service.manage")
        token = core.identities.issue_token(who.id, "test")[1]
        c.headers.update(strong_headers(core, token))
        yield c


def _add(client: TestClient, name: str = "svc", **body: Any) -> dict[str, Any]:
    made = client.post(SERVICES, json={"name": name, **body})
    assert made.status_code == 201, made.text
    return dict(made.json())


def _admin(core: Core) -> Principal:
    found = core.identities.by_name("admin")
    assert found is not None
    return found


def _sign_in(core: Core, client_id: str, redirect: str, suffix: str = "a") -> str:
    """A live grant with an unused code and an access token, and an open request, as a
    sign-in leaves them (synthetic rows). Returns the grant id."""
    grant = f"g-{suffix}"
    later = "2099-01-01T00:00:00+00:00"
    person = _admin(core).id
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO oidc_grant (id, client_id, principal, session_hash, issuer, auth_time,"
            " by_passkey, created_at) VALUES (?, ?, ?, 'h', ?, 0, 1, ?)",
            (grant, client_id, person, MVD, utc_now()),
        )
        conn.execute(
            "INSERT INTO oidc_code (hash, grant_id, client_id, redirect_uri, challenge, issuer,"
            " expires_at) VALUES (?, ?, ?, ?, 'c', ?, ?)",
            (f"code-{suffix}", grant, client_id, redirect, MVD, later),
        )
        conn.execute(
            "INSERT INTO oidc_access (hash, grant_id, expires_at) VALUES (?, ?, ?)",
            (f"access-{suffix}", grant, later),
        )
        conn.execute(
            "INSERT INTO oidc_request (id, client_id, redirect_uri, challenge, issuer, created_at,"
            " expires_at) VALUES (?, ?, ?, 'c', ?, ?, ?)",
            (f"oidr_{suffix}", client_id, redirect, MVD, utc_now(), later),
        )
    return grant


def _column(core: Core, sql: str) -> set[str]:
    with core.store.reading() as conn:
        return {str(row[0]) for row in conn.execute(sql).fetchall()}


def _live(core: Core) -> set[str]:
    return _column(core, "SELECT id FROM oidc_grant WHERE revoked_at IS NULL")


def test_a_service_can_be_only_a_link(core: Core, client: TestClient) -> None:
    made = _add(client, label=" Notes ", url=URL)
    assert made["label"] == "Notes"
    assert made["url"] == URL
    assert made["sign_in"] == "none"
    assert made["confidential"] is False
    assert made["client_secret"] is None
    # Nobody signs in to it: no address is known, and it cannot hold a secret.
    params = {"response_type": "code", "client_id": made["client_id"], "redirect_uri": CALLBACK}
    assert client.get("/oidc/authorize", params=params).status_code == 400
    assert client.post(f"{SERVICES}/svc/secret").status_code == 404
    refused = client.post(SERVICES, json={"name": "b", "confidential": True})
    assert refused.status_code == 400
    assert client.post(SERVICES, json={"name": "c", "forward": True}).status_code == 400


@pytest.mark.parametrize(
    "field",
    [
        {"url": "javascript:alert(1)"},
        {"url": "data:text/html,x"},
        {"url": "//svc.example.test"},
        {"url": "svc.example.test"},
        {"url": "https://user:pass@svc.example.test/"},
        {"url": "https://svc.example.test\\@other.example.test/"},
        {"url": "https://svc.example.test/a b"},
        {"url": "https://svc.example.test:port/"},
        {"url": ""},
        {"label": " "},
        {"label": "x" * 81},
        {"label": "two\nlines"},
        {"redirect_uris": ["http://svc.example.test/cb"]},
        {"redirect_uris": [CALLBACK], "logout_uri": "http://svc.example.test/x"},
    ],
)
def test_a_wrong_value_is_refused_and_changes_nothing(
    core: Core, client: TestClient, field: dict[str, Any]
) -> None:
    assert client.post(SERVICES, json={"name": "new", **field}).status_code == 400
    before = _add(client, label="Notes", url=URL, redirect_uris=[CALLBACK])
    assert client.put(f"{SERVICES}/svc", json=field).status_code == 400
    del before["client_secret"]
    assert client.get(SERVICES).json() == [before]


def test_only_the_fields_given_change(core: Core, client: TestClient) -> None:
    made = _add(client, label="Notes", url=URL, redirect_uris=[CALLBACK])
    grant = _sign_in(core, made["client_id"], CALLBACK)
    changed = client.put(f"{SERVICES}/svc", json={"label": None})
    assert changed.status_code == 200, changed.text
    del made["client_secret"]
    assert changed.json() == {**made, "label": None, "client_secret": None}
    assert _live(core) == {grant}
    assert client.put(f"{SERVICES}/svc", json={"name": "other"}).status_code == 422
    assert client.put(f"{SERVICES}/nope", json={"label": "x"}).status_code == 404


def test_a_removed_redirect_address_ends_what_pointed_at_it(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK, OTHER])
    first = _sign_in(core, made["client_id"], CALLBACK, "a")
    second = _sign_in(core, made["client_id"], OTHER, "b")
    assert client.put(f"{SERVICES}/svc", json={"redirect_uris": [OTHER]}).status_code == 200
    assert _column(core, "SELECT id FROM oidc_request") == {"oidr_b"}
    assert _column(core, "SELECT hash FROM oidc_code") == {"code-b"}
    # Someone who is signed in already stays signed in, and the secret still works.
    assert _live(core) == {first, second}
    assert core.oidc.authenticate_client(made["client_id"], made["client_secret"]).name == "svc"


def test_turning_sign_in_off_ends_everything(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    _sign_in(core, made["client_id"], CALLBACK)
    off = client.put(f"{SERVICES}/svc", json={"redirect_uris": []}).json()
    assert (off["sign_in"], off["confidential"]) == ("none", False)
    assert _live(core) == set()
    assert _column(core, "SELECT id FROM oidc_request") == set()
    assert _column(core, "SELECT hash FROM oidc_access") == set()
    with pytest.raises(Exception, match="client authentication"):
        core.oidc.authenticate_client(made["client_id"], made["client_secret"])
    # With a new address comes a new secret, never the old one, and never a public client.
    on = client.put(f"{SERVICES}/svc", json={"redirect_uris": [CALLBACK]}).json()
    assert on["confidential"] is True
    assert on["client_secret"] != made["client_secret"]
    assert core.oidc.authenticate_client(made["client_id"], on["client_secret"]).name == "svc"
    with pytest.raises(Exception, match="client authentication"):
        core.oidc.authenticate_client(made["client_id"], None)
    with pytest.raises(Exception, match="client authentication"):
        core.oidc.authenticate_client(made["client_id"], made["client_secret"])


def test_a_link_becomes_a_public_client_only_when_asked(core: Core, client: TestClient) -> None:
    _add(client)
    body = {"redirect_uris": [CALLBACK], "confidential": False}
    changed = client.put(f"{SERVICES}/svc", json=body).json()
    assert (changed["confidential"], changed["client_secret"]) == (False, None)
    # Later it is no field to flip: a public client gets a secret with "new secret" only.
    assert client.put(f"{SERVICES}/svc", json={"confidential": True}).status_code == 400


def test_an_address_removed_meanwhile_gets_no_code(core: Core, client: TestClient) -> None:
    """An authorize request may land just after its address was taken away."""
    made = _add(client, redirect_uris=[CALLBACK, OTHER])
    client.put(f"{SERVICES}/svc", json={"redirect_uris": [OTHER]})
    _sign_in(core, made["client_id"], CALLBACK, "a" * 24)
    _sign_in(core, made["client_id"], OTHER, "b" * 24)
    assert core.oidc.pending("oidr_" + "a" * 24) is None
    assert core.oidc.pending("oidr_" + "b" * 24) is not None
    with core.store.reading() as conn:
        assert core.oidc._registered(conn, made["client_id"]) == (OTHER,)


def test_a_leaked_secret_is_replaced_while_the_service_is_off(
    core: Core, client: TestClient
) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    client.post(f"{SERVICES}/svc/disable")
    new = client.post(f"{SERVICES}/svc/secret").json()["client_secret"]
    client.post(f"{SERVICES}/svc/enable")
    with pytest.raises(Exception, match="client authentication"):
        core.oidc.authenticate_client(made["client_id"], made["client_secret"])
    assert core.oidc.authenticate_client(made["client_id"], new).name == "svc"


def _works(core: Core, made: dict[str, str], secret: str) -> bool:
    try:
        return core.oidc.authenticate_client(made["client_id"], secret).name == "svc"
    except OAuthError:
        return False


def test_an_old_secret_can_go_on_working_for_a_while(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    first = made["client_secret"]

    def new(**body: int) -> str:
        return str(client.post(f"{SERVICES}/svc/secret", json=body).json()["client_secret"])

    def old_until() -> str | None:
        found = core.oidc.service("svc")
        assert found is not None
        shown = client.get(SERVICES).json()[0]["old_secret_until"]
        assert shown == found.old_secret_until
        return found.old_secret_until

    second = new(grace_hours=24)
    assert _works(core, made, first)
    assert _works(core, made, second)
    left = datetime.fromisoformat(str(old_until())) - datetime.now(UTC)
    assert timedelta(hours=23) < left <= timedelta(hours=24)
    entry = core.audit.recent(1)[0]
    assert "grace_hours=24" in entry.target
    assert second not in entry.target

    # At most two at a time: the first ends as soon as there is a third.
    third = new(grace_hours=1)
    assert [_works(core, made, s) for s in (first, second, third)] == [False, True, True]
    # Its time is over.
    with core.store.transaction() as conn:
        conn.execute("UPDATE oidc_service SET old_secret_until = ?", (utc_now(),))
    assert [_works(core, made, s) for s in (second, third)] == [False, True]
    assert old_until() is None
    # Without a time the last one stops at once, also one that was still on its way out.
    fourth = new(grace_hours=1)
    fifth = new()
    assert [_works(core, made, s) for s in (third, fourth, fifth)] == [False, False, True]


def test_turning_off_ends_an_old_secret_for_good(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    new = client.post(f"{SERVICES}/svc/secret", json={"grace_hours": 24}).json()["client_secret"]
    client.post(f"{SERVICES}/svc/disable")
    assert client.post(f"{SERVICES}/svc/secret", json={"grace_hours": 1}).status_code == 409
    client.post(f"{SERVICES}/svc/enable")
    assert not _works(core, made, made["client_secret"])
    assert _works(core, made, new)


def test_taking_sign_in_away_ends_an_old_secret(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    client.post(f"{SERVICES}/svc/secret", json={"grace_hours": 24})
    # A change that leaves its sign-in alone leaves both secrets alone.
    client.put(f"{SERVICES}/svc", json={"label": "Notes"})
    assert _works(core, made, made["client_secret"])
    client.put(f"{SERVICES}/svc", json={"redirect_uris": []})
    client.put(f"{SERVICES}/svc", json={"redirect_uris": [CALLBACK]})
    assert not _works(core, made, made["client_secret"])


def test_a_wrong_time_for_an_old_secret_changes_nothing(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    for hours in (-1, 169):
        body = {"grace_hours": hours}
        assert client.post(f"{SERVICES}/svc/secret", json=body).status_code == 422
    assert _works(core, made, made["client_secret"])
    # A service without a secret has none to keep.
    client.post(SERVICES, json={"name": "open", "redirect_uris": [OTHER], "confidential": False})
    answer = client.post(f"{SERVICES}/open/secret", json={"grace_hours": 1})
    assert answer.status_code == 409
    unchanged = core.oidc.service("open")
    assert unchanged is not None
    assert unchanged.confidential is False


def test_how_people_sign_in_changes_only_through_off(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    refused = client.put(f"{SERVICES}/svc", json={"redirect_uris": [FORWARD], "forward": True})
    assert refused.status_code == 400
    assert core.oidc.services()[0].redirect_uris == (CALLBACK,)
    client.put(f"{SERVICES}/svc", json={"redirect_uris": []})
    on = client.put(f"{SERVICES}/svc", json={"redirect_uris": [FORWARD], "forward": True}).json()
    assert (on["sign_in"], on["forward_host"]) == ("forward", "svc.example.test")
    # A new host is a new place: whoever was signed in at the old one is not any more.
    _sign_in(core, made["client_id"], FORWARD)
    moved = client.put(
        f"{SERVICES}/svc", json={"redirect_uris": ["https://new.example.test/_mvd/callback"]}
    )
    assert moved.json()["forward_host"] == "new.example.test"
    assert _live(core) == set()
    # Two services never share a host.
    _add(client, "second", redirect_uris=[FORWARD], forward=True)
    taken = client.put(f"{SERVICES}/svc", json={"redirect_uris": [FORWARD]})
    assert taken.status_code == 400
    assert client.put(f"{SERVICES}/svc", json={"redirect_uris": [CALLBACK]}).status_code == 400


def test_a_service_can_be_turned_on_again(core: Core, client: TestClient) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    _sign_in(core, made["client_id"], CALLBACK)
    assert client.post(f"{SERVICES}/svc/enable").json() == {"disabled": False, "changed": False}
    client.post(f"{SERVICES}/svc/disable")
    assert client.post(f"{SERVICES}/svc/enable").json() == {"disabled": False, "changed": True}
    assert client.get(SERVICES).json()[0]["disabled"] is False
    assert _live(core) == set()
    assert client.post(f"{SERVICES}/nope/enable").status_code == 404


def test_changing_needs_the_right_and_the_audit_names_no_address(
    core: Core, client: TestClient
) -> None:
    _add(client, redirect_uris=[CALLBACK])
    reader = core.identities.add("reader", Kind.PERSON)
    core.permissions.grant(reader, by=_admin(core), bootstrap=True, pattern="core.service.read")
    token = core.identities.issue_token(reader.id, "t")[1]
    other = {"Authorization": f"Bearer {token}"}
    assert client.get(SERVICES, headers=other).status_code == 200
    changed = client.put(f"{SERVICES}/svc", json={"label": "x"}, headers=other)
    assert changed.status_code == 403
    assert client.post(f"{SERVICES}/svc/enable", headers=other).status_code == 403
    client.put(f"{SERVICES}/svc", json={"redirect_uris": [OTHER], "url": URL})
    entries = [e for e in core.audit.recent(20) if e.action == "core.service.manage"]
    assert "update redirect_uris,url" in entries[0].target
    assert not any("example.test" in e.target for e in entries)


def test_the_menu_shows_services_to_who_may_read_them(core: Core, client: TestClient) -> None:
    items = [i for d in client.get("/api/core/nav").json() for i in d["items"]]
    found = [i for i in items if i["path"] == "/services"]
    assert found
    assert found[0]["group"] == "estate"


def test_services_from_before_get_no_name_or_address(core: Core) -> None:
    """Migration 4 only adds two empty columns: an old row keeps its sign-in."""
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO oidc_service (name, client_id, redirect_uris, salt, created_at,"
            " created_by) VALUES ('old', 'mvdsvc_old', ?, 's', ?, 'x')",
            (f'["{CALLBACK}"]', utc_now()),
        )
    assert isinstance(core.oidc, OIDC)
    old = core.oidc.service("old")
    assert old is not None
    assert (old.label, old.url, old.sign_in) == (None, None, "oidc")


def test_the_page_is_valid_javascript() -> None:
    page = Path(__file__).parent.parent / "mvd" / "ui" / "static" / "services.js"
    subprocess.run(["node", "--check", str(page)], check=True, timeout=30)  # noqa: S607


def test_connecting_says_what_the_app_needs_and_who_may_sign_in(
    core: Core, client: TestClient
) -> None:
    _add(client, redirect_uris=[CALLBACK])
    _add(client, "link")
    path = f"{SERVICES}/svc/connect"
    assert client.get(path).json() == {
        "issuer": MVD,
        "discovery": f"{MVD}/.well-known/openid-configuration",
        "people": ["admin"],
    }
    may = core.identities.add("person-a", Kind.PERSON)
    core.identities.add("person-b", Kind.PERSON)
    agent = core.identities.add("agent-a", Kind.AGENT)
    gone = core.identities.add("person-c", Kind.PERSON)
    for who in (may, agent, gone):
        core.permissions.grant(
            who, by=_admin(core), bootstrap=True, pattern="core.service.use", scope="service:svc"
        )
    core.identities.set_active(gone.id, False)
    assert client.get(path).json()["people"] == ["admin", "person-a"]
    # A link has no sign-in to connect to, and an unknown service is not there.
    assert client.get(f"{SERVICES}/link/connect").json()["issuer"] is None
    assert client.get(f"{SERVICES}/nope/connect").status_code == 404
    # Who has which rights is only for who may read that; without core.service.read: nothing.
    reader = core.identities.add("reader", Kind.PERSON)
    token = core.identities.issue_token(reader.id, "t")[1]
    other = {"Authorization": f"Bearer {token}"}
    assert client.get(path, headers=other).status_code == 403
    core.permissions.grant(reader, by=_admin(core), bootstrap=True, pattern="core.service.read")
    seen = client.get(path, headers=other).json()
    assert (seen["issuer"], seen["people"]) == (MVD, None)
    core.permissions.grant(reader, by=_admin(core), bootstrap=True, pattern="core.role.read")
    assert client.get(path, headers=other).json()["people"] is None
    core.permissions.grant(reader, by=_admin(core), bootstrap=True, pattern="core.principal.read")
    assert client.get(path, headers=other).json()["people"] == ["admin", "person-a"]


@pytest.mark.parametrize(
    ("params", "words"),
    [
        ({"client_id": "mvdsvc_<b>x</b>"}, "does not know this service"),
        ({"redirect_uri": "https://evil.example.test/<script>"}, "an address that MVD does not"),
        ({"state": "x" * 2001}, "cannot read"),
    ],
)
def test_a_person_reads_why_a_sign_in_stops(
    client: TestClient, params: dict[str, str], words: str
) -> None:
    made = _add(client, redirect_uris=[CALLBACK])
    query = {"client_id": made["client_id"], "redirect_uri": CALLBACK, **params}
    browser = {"Accept": "text/html,*/*;q=0.8", "Accept-Language": "en-GB,en;q=0.9"}
    page = client.get("/oidc/authorize", params=query, headers=browser)
    assert page.status_code == 400
    assert "location" not in page.headers
    assert page.headers["content-type"].startswith("text/html")
    assert words in page.text
    # Nothing of the request comes back, so nobody else can put words on MVD's page.
    assert "evil" not in page.text
    assert "<b>" not in page.text
    dutch = client.get(
        "/oidc/authorize", params=query, headers={**browser, "Accept-Language": "nl"}
    )
    assert '<html lang="nl">' in dutch.text
    # A program still gets JSON.
    for accept in ("application/json", "application/json, text/html;q=0", "*/*"):
        plain = client.get("/oidc/authorize", params=query, headers={"Accept": accept})
        assert plain.status_code == 400
        assert "detail" in plain.json()


def test_an_expired_request_is_told_in_the_browser(client: TestClient) -> None:
    browser = {"Accept": "text/html", "Accept-Language": "en"}
    page = client.get("/oidc/resume?request=oidr_x", headers=browser)
    assert page.status_code == 404
    assert "took too long" in page.text
