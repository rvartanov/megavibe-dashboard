"""People and agents in detail (design plan step 7): last seen, roles, sign-in methods, OAuth
connections and a one-time sign-in link for another person. Synthetic data."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.concierge import own
from mvd.core.context import Core
from mvd.core.ends import End
from mvd.core.identity import Kind, Principal, Sort
from mvd.core.oauth import digest
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE, SessionError

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
RISKY = ("core.token.issue", "core.grant.manage", "core.role.manage", "core.principal.link")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _admin(core: Core, name: str = "admin", risky: tuple[str, ...] = RISKY) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in risky:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


def _passkey(core: Core, who: Principal) -> str:
    """A token owned by a passkey of this person (synthetic row): a strong sign-in."""
    token_id, _ = core.identities.issue_token(who.id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at)"
            " VALUES (?, ?, ?, x'00', x'00', 'mvd.example.test', 'key', ?, ?)",
            (f"pk_{token_id}", who.id, f"cred_{token_id}", token_id, "2026-01-01T00:00:00+00:00"),
        )
    return token_id


def _strong(core: Core, client: TestClient, who: Principal) -> str:
    sid, _, _ = core.sessions.start(_passkey(core, who))
    client.cookies.clear()
    client.cookies.set(COOKIE, sid)
    return sid


def _bearer(core: Core, who: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 'test')[1]}"}


def _detail(client: TestClient, who: Principal, headers: dict[str, str]) -> dict[str, Any]:
    answer = client.get(f"/api/core/principals/{who.id}", headers=headers)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


# -- last seen, roles, methods --------------------------------------------------------------


def test_the_list_says_when_someone_was_last_seen_and_which_roles_they_fill(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.read")
    agent, assignment, token = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    headers = _bearer(core, admin)
    rows = {r["name"]: r for r in client.get("/api/core/principals", headers=headers).json()}
    assert rows["admin"]["last_seen_at"] is not None  # this very call
    assert rows["agent-a"]["last_seen_at"] is None
    assert rows["agent-a"]["created_at"]
    assert rows["agent-a"]["roles"] == [
        {
            "id": role.id,
            "name": "watcher",
            "assignment": assignment.id,
            "group": None,
            "ends_at": None,
            "unused_days": None,
            "last_end": None,
        }
    ]
    client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"})
    assert _detail(client, agent, headers)["last_seen_at"] is not None
    core.roles.end_assignment(assignment.id, by=admin)
    assert _detail(client, agent, headers)["roles"] == []


def test_last_seen_is_written_at_most_once_a_minute(core: Core) -> None:
    who = core.identities.add("agent-a", Kind.AGENT)
    core.identities.seen(who.id)
    first = core.identities.times()[who.id][1]
    core.identities.seen(who.id)
    assert core.identities.times()[who.id][1] == first
    old = (datetime.now(UTC) - timedelta(minutes=2)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE principal SET last_seen_at = ? WHERE id = ?", (old, who.id))
    core.identities.seen(who.id)
    assert (core.identities.times()[who.id][1] or "") > old


def test_every_key_says_when_it_was_last_used(core: Core, client: TestClient) -> None:
    """Also a person's own and one without an end."""
    admin = _admin(core)
    used, secret = core.identities.issue_token(admin.id, "in use", End())
    idle, _ = core.identities.issue_token(admin.id, "not in use", End())
    pasted, other = core.identities.issue_token(admin.id, "pasted", End())

    def last() -> dict[str | None, str | None]:
        return {t["id"]: t["last_used_at"] for t in core.identities.tokens(admin.id)}

    assert [last()[i] for i in (used, idle, pasted)] == [None, None, None]
    headers = {"Authorization": f"Bearer {secret}"}
    rows = client.get(f"/api/core/principals/{admin.id}/tokens", headers=headers).json()
    told = {r["id"]: r["last_used_at"] for r in rows}
    assert told[used] is not None
    assert (told[idle], told[pasted]) == (None, None)
    # A browser session counts for the key it was started with; a refused key for none.
    origin = {"Origin": str(client.base_url).rstrip("/")}
    answer = client.post("/api/core/session", json={"token": other}, headers=origin)
    assert answer.status_code == 200
    assert last()[pasted] is not None
    # A later call of that session counts, what a page reads by itself does not.
    before = "2026-01-01T00:00:00.000000+00:00"
    for background, counts in ((True, False), (False, True)):
        with core.store.transaction() as conn:
            conn.execute("UPDATE token SET last_used_at = ? WHERE id = ?", (before, pasted))
        assert client.get(
            "/api/core/me", headers={"mvd-background": "1"} if background else {}
        ).is_success
        assert (last()[pasted] != before) is counts
    client.cookies.clear()
    # The two routes of a key about itself count too, also when it is too early to renew.
    asks, own = core.identities.issue_token(admin.id, "asks", 80)
    renews, early = core.identities.issue_token(admin.id, "renews", 80)
    bearer = {"Authorization": f"Bearer {own}"}
    assert client.get("/api/core/token", headers=bearer).status_code == 200
    bearer = {"Authorization": f"Bearer {early}"}
    assert client.post("/api/core/token/rotate", headers=bearer).status_code == 409
    assert None not in (last()[asks], last()[renews])
    core.identities.revoke_token(idle)
    assert core.identities.authenticate(secret + "x") is None
    assert last()[idle] is None


def test_a_key_from_before_its_use_was_kept_says_since_when_it_is(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    old, _ = core.identities.issue_token(admin.id, "old", End())
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE token SET created_at = '2026-01-01T00:00:00+00:00' WHERE id = ?", (old,)
        )
    new, secret = core.identities.issue_token(admin.id, "new", End())
    url = f"/api/core/principals/{admin.id}/tokens"
    rows = client.get(url, headers={"Authorization": f"Bearer {secret}"}).json()
    told = {r["id"]: r for r in rows}
    assert told[old]["last_used_at"] is None
    assert told[old]["uses_since"] == core.identities.uses_since() > told[old]["created_at"]
    assert told[new]["uses_since"] == told[new]["created_at"]


def test_a_refused_credential_is_not_a_visit(core: Core, client: TestClient) -> None:
    who = core.identities.add("agent-a", Kind.AGENT)
    token_id, token = core.identities.issue_token(who.id, "test")
    core.identities.revoke_token(token_id)
    assert client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"}).is_error
    assert core.identities.times()[who.id][1] is None


def test_the_detail_tells_how_a_person_signs_in_without_secrets(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON, created_by=admin.id)
    headers = _bearer(core, admin)
    none = {"passkeys": 0, "password": False, "totp": False, "email_confirmed": False}
    found = _detail(client, person, headers)
    assert found["methods"] == none
    assert found["created_by"] == "admin"
    token_id = _passkey(core, person)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO person_email (principal, address, confirmed_at)"
            " VALUES (?, 'person-a@example.test', '2026-01-01T00:00:00+00:00')",
            (person.id,),
        )
    answer = client.get(f"/api/core/principals/{person.id}", headers=headers)
    assert answer.json()["methods"] == {**none, "passkeys": 1, "email_confirmed": True}
    assert "example.test" not in answer.text
    tokens = client.get(f"/api/core/principals/{person.id}/tokens", headers=headers).json()
    assert [(t["id"], t["passkey"]) for t in tokens] == [(token_id, True)]
    # An agent has no sign-in methods.
    agent = core.identities.add("agent-a", Kind.AGENT)
    assert "methods" not in _detail(client, agent, headers)


def test_the_detail_needs_the_read_right(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    nobody = core.identities.add("person-a", Kind.PERSON)
    refused = client.get(f"/api/core/principals/{admin.id}", headers=_bearer(core, nobody))
    assert refused.status_code == 403
    unknown = client.get("/api/core/principals/p_none", headers=_bearer(core, admin))
    assert unknown.status_code == 404


def test_the_audit_can_be_read_for_one_actor(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    for actor in (
        "agent:a",
        "role:watcher via agent:a",
        "agent:ab",
        "role:x via agent:ab with role:y,role:z",
    ):
        core.audit.append(actor, "core.role.manage", "core", "ok")
    found = client.get(
        "/api/core/audit", params={"actor": "agent:a"}, headers=_bearer(core, admin)
    ).json()
    assert [e["actor"] for e in found] == ["role:watcher via agent:a", "agent:a"]
    assert len(core.audit.recent(10, "role:z")) == 1


# -- OAuth connections ----------------------------------------------------------------------


def _grant(core: Core, admin: Principal, name: str = "agent-a") -> tuple[Principal, str, str]:
    """An OAuth connection with an access token (synthetic rows): entity, id, access token."""
    role = core.roles.role_by_name("watcher") or core.roles.create_role("watcher", by=admin)
    entity, assignment, _ = core.roles.connect(role.id, name, by=admin, days=30, via=None)
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat(timespec="microseconds")
    grant, access = f"og_{name}", f"mvda_{name}"
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO oauth_client (id, kind, name, redirect_uris, created_at)"
            " VALUES ('c1', 'registered', 'Example Client',"
            " '[\"https://client.example.test/callback\"]', ?)",
            (later,),
        )
        conn.execute(
            "INSERT INTO oauth_grant (id, client, principal, assignment, resource, refresh_hash,"
            " expires_at, created_by, created_at) VALUES (?, 'c1', ?, ?, ?, ?, ?, ?, ?)",
            (grant, entity.id, assignment.id, f"{MVD}/mcp", f"r_{name}", later, admin.actor, later),
        )
        conn.execute(
            "INSERT INTO oauth_access (hash, grant_id, expires_at) VALUES (?, ?, ?)",
            (digest(access), grant, later),
        )
    return entity, grant, access


def test_oauth_connections_are_listed_and_ended(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    entity, grant, access = _grant(core, admin)
    other, _, other_access = _grant(core, admin, "agent-b")
    headers = _bearer(core, admin)
    everything = client.get("/api/core/oauth/connections", headers=headers).json()
    assert {c["principal"] for c in everything} == {entity.id, other.id}
    answer = client.get(
        "/api/core/oauth/connections", params={"principal": entity.id}, headers=headers
    )
    [found] = answer.json()
    assert (found["client"], found["host"]) == ("Example Client", "client.example.test")
    assert (found["role"], found["principal_name"]) == ("watcher", "agent-a")
    assert found["live"] is True
    assert found["used"] is True
    assert digest(access) not in answer.text
    assert "r_agent-a" not in answer.text
    assert core.oauth.authenticate(access, issuer=MVD) is not None

    ended = client.delete(f"/api/core/oauth/connections/{grant}", headers=headers)
    assert ended.json() == {"ended": True}
    assert core.oauth.authenticate(access, issuer=MVD) is None
    assert core.roles.live_roles(entity)  # it stays with who it is of
    assert core.oauth.authenticate(other_access, issuer=MVD) is not None
    assert client.delete(f"/api/core/oauth/connections/{grant}", headers=headers).status_code == 404
    assert client.delete("/api/core/oauth/connections/og_none", headers=headers).status_code == 404


def test_a_connection_of_a_paused_agent_is_not_live(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    entity, _, _ = _grant(core, admin)
    core.identities.set_active(entity.id, False)
    [found] = client.get("/api/core/oauth/connections", headers=_bearer(core, admin)).json()
    assert found["live"] is False


def test_ending_a_connection_needs_the_revoke_right(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _, grant, access = _grant(core, admin)
    reader = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(reader, by=admin, pattern="core.principal.read")
    headers = _bearer(core, reader)
    assert client.get("/api/core/oauth/connections", headers=headers).status_code == 200
    assert client.delete(f"/api/core/oauth/connections/{grant}", headers=headers).status_code == 403
    assert core.oauth.authenticate(access, issuer=MVD) is not None


# -- a sign-in link for another person ------------------------------------------------------


def _link(client: TestClient, who: Principal, headers: dict[str, str] = ORIGIN) -> Any:
    return client.post(f"/api/core/principals/{who.id}/link", headers=headers)


def test_a_maintainer_makes_a_one_time_link_for_another_person(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON)
    _strong(core, client, admin)
    made = _link(client, person)
    assert made.status_code == 201, made.text
    path = made.json()["path"]
    assert path.startswith("/#link=")
    secret = path.removeprefix("/#link=")
    assert secret not in "".join(e.target for e in core.audit.recent(20))
    done = core.audit.recent(1)[0]
    assert (done.actor, done.action, done.outcome) == ("person:admin", "core.principal.link", "ok")
    client.cookies.clear()
    signed = client.post("/api/core/session/link", json={"secret": secret}, headers=ORIGIN)
    assert signed.json()["name"] == "person-a"
    client.cookies.clear()
    again = client.post("/api/core/session/link", json={"secret": secret}, headers=ORIGIN)
    assert again.status_code == 401


def test_the_other_person_is_told_about_the_link(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.core import web_principals

    told: list[tuple[str, str]] = []
    monkeypatch.setattr(
        web_principals,
        "method_notice",
        lambda _core, who, _action, _bg, what: told.append((who.name, what)),
    )
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON)
    _strong(core, client, admin)
    assert _link(client, person).status_code == 201
    assert told == [("person-a", "mail.notice.link_for_you")]


def test_a_link_needs_a_fresh_strong_browser_session(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON)
    # A bearer token, also of the maintainer, never makes one.
    assert _link(client, person, {**ORIGIN, **_bearer(core, admin)}).status_code == 403
    # Nor a session from a token.
    sid, _, _ = core.sessions.start(core.identities.issue_token(admin.id, "plain")[0])
    client.cookies.set(COOKIE, sid)
    weak = _link(client, person)
    assert weak.status_code == 403
    assert weak.json()["detail"]["code"] == "strong_sign_in"
    # Nor another site, nor an old session.
    _strong(core, client, admin)
    assert _link(client, person, {"Origin": "https://evil.example.test"}).status_code == 403
    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = ?", (old,))
    assert _link(client, person).status_code == 403
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM signin_link").fetchone()[0] == 0


def test_a_link_never_gives_more_rights_than_the_maker_has(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    helper = _admin(core, "helper", ("core.principal.link",))
    _strong(core, client, helper)
    refused = _link(client, admin)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "more_rights"
    # Rights the other person has through a role count too.
    person = core.identities.add("person-a", Kind.PERSON)
    role = core.roles.create_role("issuer", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.token.issue")
    core.roles.assign(role.id, by=admin, principal=person)
    assert _link(client, person).status_code == 403


def test_a_link_is_only_for_a_person_who_cannot_sign_in_yet(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON)
    _strong(core, client, admin)
    first = _link(client, person).json()["path"].removeprefix("/#link=")
    opened, _, _ = core.sessions.redeem_link(first)
    unused = _link(client, person).json()["path"].removeprefix("/#link=")
    # A newer link ends what an earlier one opened, and an earlier unused link.
    assert core.sessions.lookup(opened) is None
    assert _link(client, person).status_code == 201
    with pytest.raises(SessionError):
        core.sessions.redeem_link(unused)
    token_id = _passkey(core, person)
    # Also when someone revoked the token behind the passkey, so that it no longer works.
    core.identities.revoke_token(token_id)
    refused = _link(client, person)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "has_sign_in"


def test_a_confirmed_mail_address_counts_as_an_account(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO person_email (principal, address, confirmed_at)"
            " VALUES (?, 'person-a@example.test', '2026-01-01T00:00:00+00:00')",
            (person.id,),
        )
    _strong(core, client, admin)
    assert _link(client, person).status_code == 409


def test_a_busy_database_does_not_fail_the_call(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = core.identities.add("agent-a", Kind.AGENT)

    def locked() -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(core.store, "transaction", locked)
    core.identities.seen(who.id)


def test_roles_show_only_with_the_right_to_read_them(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    reader = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(reader, by=admin, pattern="core.principal.read")
    assert _detail(client, admin, _bearer(core, reader))["roles"] is None


def test_a_link_needs_the_right_by_name_and_an_active_other_person(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    plain = _admin(core, "helper", ())  # the admin template does not hold a risky action
    person = core.identities.add("person-a", Kind.PERSON)
    _strong(core, client, plain)
    assert _link(client, person).status_code == 403
    _strong(core, client, admin)
    assert _link(client, admin).status_code == 400
    agent = core.identities.add("agent-a", Kind.AGENT)
    assert _link(client, agent).status_code == 400
    core.identities.set_active(person.id, False)
    assert _link(client, person).status_code == 400
    assert client.post("/api/core/principals/p_none/link", headers=ORIGIN).status_code == 404


def test_a_maintainer_whose_link_right_waits_for_approval_does_not_get_one(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    helper = _admin(core, "helper", ())
    core.permissions.grant(helper, by=admin, pattern="core.principal.link", mode=Mode.APPROVE)
    person = core.identities.add("person-a", Kind.PERSON)
    _strong(core, client, helper)
    assert _link(client, person).status_code == 202


# -- what the Agents page needs (plan step 8) -----------------------------------------------


def _session(core: Core, client: TestClient, who: Principal) -> None:
    _strong(core, client, who)


def test_the_list_says_how_an_agent_connects(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _grant(core, admin)
    role = core.roles.role_by_name("watcher")
    assert role is not None
    core.roles.connect(role.id, "agent-b", by=admin, days=30, via="url")
    rows = client.get("/api/core/principals", headers=_bearer(core, admin)).json()
    assert {r["name"]: r.get("connects") for r in rows} == {
        "admin": None,
        "agent-a": ["oauth"],
        "agent-b": ["url"],
    }


def test_a_preset_gives_a_new_role_its_rights(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _session(core, client, admin)
    body = {"name": "reader", "preset": "viewer"}
    made = client.post("/api/core/estate/roles", json=body, headers=ORIGIN)
    assert made.status_code == 201, made.text
    assert [(g["role"], g["mode"]) for g in made.json()["grants"]] == [("viewer", "free")]


def test_a_token_makes_no_role_with_rights(core: Core, client: TestClient) -> None:
    """The rights of a preset ask the same strong sign-in as rights given one by one."""
    refused = client.post(
        "/api/core/estate/roles",
        json={"name": "reader", "preset": "viewer"},
        headers=_bearer(core, _admin(core)),
    )
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "strong_sign_in")
    assert core.roles.role_by_name("reader") is None


def test_a_preset_gives_nothing_the_maker_may_not_give(core: Core, client: TestClient) -> None:
    helper = _admin(core, "helper", ("core.role.manage",))
    _session(core, client, helper)
    body = {"name": "reader", "preset": "viewer"}
    assert client.post("/api/core/estate/roles", json=body, headers=ORIGIN).status_code == 403
    admin = _admin(core)
    core.permissions.grant(helper, by=admin, pattern="core.grant.manage", mode=Mode.APPROVE)
    refused = client.post("/api/core/estate/roles", json=body, headers=ORIGIN)
    assert refused.json()["detail"]["code"] == "preset_needs_approval"
    # Neither attempt leaves a role behind.
    assert core.roles.role_by_name("reader") is None


def test_a_preset_wider_than_the_maker_leaves_no_role(core: Core, client: TestClient) -> None:
    small = core.identities.add("person-a", Kind.PERSON)
    for action in ("core.role.manage", "core.grant.manage"):
        core.permissions.grant(small, by=small, bootstrap=True, pattern=action)
    _session(core, client, small)
    body = {"name": "reader", "preset": "viewer"}
    assert client.post("/api/core/estate/roles", json=body, headers=ORIGIN).status_code == 400
    assert core.roles.role_by_name("reader") is None


@pytest.mark.parametrize("via", ["bearer", "url"])
def test_a_connection_s_key_is_renewed(core: Core, client: TestClient, via: str) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    _, assignment, old = core.roles.connect(role.id, "agent-a", by=admin, days=30, via=via)
    assert old is not None
    _session(core, client, admin)
    url = f"/api/core/estate/assignments/{assignment.id}/token"
    answer = client.post(url, json={"days": 60, "grace_hours": 0}, headers=ORIGIN)
    assert answer.status_code == 201, answer.text
    made = answer.json()
    assert made["via"] == via
    new = made["path"].rsplit("/", 1)[1] if via == "url" else made["token"]
    assert core.identities.authenticate(new, via=via) is not None
    assert core.identities.authenticate(old, via=via) is None


def test_renewing_asks_what_connecting_asks(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    role = core.roles.create_role("issuer", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.token.issue")
    _, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    url = f"/api/core/estate/assignments/{assignment.id}/token"
    # Never with a bearer token.
    assert client.post(url, json={}, headers=_bearer(core, admin)).status_code == 403
    # Never by someone who does not hold what the role holds.
    helper = _admin(core, "helper", ("core.role.manage",))
    _session(core, client, helper)
    assert client.post(url, json={}, headers=ORIGIN).status_code == 400
    _session(core, client, admin)
    missing = "/api/core/estate/assignments/a_none/token"
    assert client.post(missing, json={}, headers=ORIGIN).status_code == 404
    core.roles.end_assignment(assignment.id, by=admin)
    assert client.post(url, json={}, headers=ORIGIN).status_code == 400


def test_a_key_of_an_ended_role_is_no_way_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.read")
    agent, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    assert core.identities.token_kinds()[agent.id] == {"bearer"}
    core.roles.end_assignment(assignment.id, by=admin)
    assert agent.id not in core.identities.token_kinds()


def test_an_agent_in_a_role_that_is_off_has_no_way_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    own.make_agent(core)
    mvds = own.agent_id(core)

    def connects() -> dict[str, list[str]]:
        rows = client.get("/api/core/principals", headers=_bearer(core, admin)).json()
        return {r["id"]: r["connects"] for r in rows if r["kind"] == "agent"}

    assert connects() == {agent.id: ["bearer"], mvds: ["builtin"]}
    concierge = core.roles.role_by_name("concierge")
    assert concierge is not None
    for one in (role.id, concierge.id):
        core.roles.set_role_active(one, False, by=admin)
    assert connects() == {agent.id: [], mvds: []}


@pytest.mark.parametrize("paused", [False, True])
def test_renewing_a_key_takes_every_role_the_agent_has(
    core: Core, client: TestClient, paused: bool
) -> None:
    admin = _admin(core)
    small = core.roles.create_role("small", by=admin)
    core.permissions.grant_holder(small.holder, by=admin, pattern="core.role.read")
    big = core.roles.create_role("big", by=admin)
    core.permissions.grant_holder(big.holder, by=admin, pattern="core.principal.manage")
    agent, assignment, old = core.roles.connect(small.id, "agent-a", by=admin, days=30)
    core.roles.assign(big.id, by=admin, principal=agent)
    helper = core.identities.add("helper", Kind.PERSON)
    for action in ("core.role.manage", "core.role.read"):
        core.permissions.grant(helper, by=admin, pattern=action)
    core.roles.set_role_active(big.id, not paused, by=admin)
    url = f"/api/core/estate/assignments/{assignment.id}/token"
    _session(core, client, helper)
    assert client.post(url, json={"grace_hours": 0}, headers=ORIGIN).status_code == 400
    assert old is not None
    assert core.identities.authenticate(old) is not None
    _session(core, client, admin)
    assert client.post(url, json={"grace_hours": 0}, headers=ORIGIN).status_code == 201
    assert core.identities.authenticate(old) is None


def test_an_oauth_connection_whose_role_ended_is_no_way_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    entity = _grant(core, admin)[0]
    core.roles.end_assignment(core.roles.live_roles(entity)[0][0].id, by=admin)
    rows = client.get("/api/core/principals", headers=_bearer(core, admin)).json()
    assert next(r["connects"] for r in rows if r["id"] == entity.id) == []


def test_renewing_a_key_asks_a_strong_sign_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.read")
    _, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    sid, _, _ = core.sessions.start(core.identities.issue_token(admin.id, "browser")[0])
    client.cookies.clear()
    client.cookies.set(COOKIE, sid)
    url = f"/api/core/estate/assignments/{assignment.id}/token"
    answer = client.post(url, json={}, headers=ORIGIN)
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "strong_sign_in"


def test_only_the_person_who_connected_an_agent_renews_its_key(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core)
    role = core.roles.create_role("watcher", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.read")
    _, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=30)
    other = _admin(core, "helper")
    url = f"/api/core/estate/assignments/{assignment.id}/token"
    _session(core, client, other)
    answer = client.post(url, json={}, headers=ORIGIN)
    assert answer.status_code == 400
    assert "connected this agent" in answer.text
    _session(core, client, admin)
    assert client.post(url, json={}, headers=ORIGIN).status_code == 201


def test_the_list_says_how_each_person_can_sign_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _passkey(core, admin)
    core.identities.add("person-a", Kind.PERSON)
    rows = client.get("/api/core/principals", headers=_bearer(core, admin)).json()
    found = {r["name"]: r["methods"] for r in rows}
    none = {"password": False, "totp": False, "email_confirmed": False}
    assert found == {"admin": {"passkeys": 1, **none}, "person-a": {"passkeys": 0, **none}}
    assert {r["name"]: (r["has_sign_in"], r["added_by_you"]) for r in rows} == {
        "admin": (True, False),
        "person-a": (False, False),
    }


def test_a_revoked_passkey_still_counts_as_a_way_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    person = core.identities.add("person-a", Kind.PERSON, created_by=admin.id)
    core.identities.revoke_token(_passkey(core, person))
    row = _detail(client, person, _bearer(core, admin))
    assert row["methods"]["passkeys"] == 0
    assert row["has_sign_in"] is True
    rows = client.get("/api/core/principals", headers=_bearer(core, admin)).json()
    assert next(r["added_by_you"] for r in rows if r["id"] == person.id) is True


def test_the_pages_are_in_the_menu_and_served(core: Core, client: TestClient) -> None:
    headers = _bearer(core, _admin(core))
    menu = client.get("/api/core/nav", headers=headers).json()
    paths = [item["path"] for domain in menu for item in domain["items"]]
    assert paths.index("/who") < paths.index("/roles")
    for name in ("access", "agents", "people", "roles", "who"):
        assert client.get(f"/static/{name}.js").status_code == 200


def test_a_token_only_to_look_changes_nothing(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    _session(core, client, admin)
    made = client.post(
        f"/api/core/principals/{admin.id}/tokens",
        json={"label": "backup", "days": 30, "patterns": ["*.read"]},
        headers=ORIGIN,
    )
    assert made.status_code == 201
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {made.json()['token']}"}
    assert client.get("/api/core/principals", headers=headers).status_code == 200
    body = {"name": "person-a", "kind": "person"}
    assert client.post("/api/core/principals", json=body, headers=headers).status_code == 403


def test_a_role_gets_a_name(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    me = _bearer(core, admin)
    role = core.roles.create_role("agent-x", by=admin)
    agent = core.identities.add("agent-x", Kind.AGENT, beside_role=True)
    # A role is renamed in a strong sign-in only, like its other lasting changes.
    path = f"/api/core/estate/roles/{role.id}"
    names = {"name": "devops", "alias": "agent-x", "description": "Keeps things running"}
    assert client.put(path, json=names, headers=me).status_code == 403
    _strong(core, client, admin)
    named = client.put(path, json=names, headers=ORIGIN)
    assert named.status_code == 200, named.text
    assert (named.json()["name"], named.json()["alias"]) == ("devops", "agent-x")
    # What the role is told, in the same strong sign-in; the agent cannot write it.
    told = {"briefing": "Push from the cloud, not from server-a."}
    briefed = client.put(f"{path}/briefing", json=told, headers=ORIGIN)
    assert briefed.json()["briefing"] == told["briefing"]
    listed = client.get("/api/core/estate/roles", headers=ORIGIN).json()
    assert told["briefing"] in [r["briefing"] for r in listed]
    # The log says which text, never the text.
    assert told["briefing"] not in str(core.audit.recent(5))
    # A person who fills the role writes it too, in that sign-in. With a right that waits for an
    # approval nobody does: the text would be kept in the request.
    giver = core.identities.add("person-b", Kind.PERSON)
    for pattern in ("core.role.manage", "core.grant.manage"):
        core.permissions.grant(giver, by=giver, bootstrap=True, pattern=pattern)
    core.roles.assign(role.id, by=giver, principal=admin)
    assert client.put(f"{path}/briefing", json=told, headers=ORIGIN).status_code == 200
    waits_too = core.permissions.grant(
        admin, by=admin, bootstrap=True, pattern="core.role.manage", mode=Mode.APPROVE
    )
    held = client.put(f"{path}/briefing", json={"briefing": "Not kept."}, headers=ORIGIN)
    assert held.status_code == 403, held.text
    assert "Not kept." not in str(core.approvals.history(20))
    core.permissions.revoke(waits_too.id)
    # A reader of the roles does not get it: it can say where things are.
    reader = core.identities.add("agent-r", Kind.AGENT)
    core.permissions.grant(reader, by=admin, pattern="core.role.read")
    client.cookies.clear()
    seen = client.get("/api/core/estate/roles", headers=_bearer(core, reader))
    assert seen.status_code == 200
    assert all("briefing" not in r for r in seen.json())
    # The page is for a person in a strong sign-in: not for an agent, not for a person's token.
    core.permissions.grant(agent, by=admin, pattern="core.role.manage")
    by_agent = client.put(f"{path}/briefing", json=told, headers=_bearer(core, agent))
    assert by_agent.status_code == 403, by_agent.text
    assert client.put(f"{path}/briefing", json=told, headers=me).status_code == 403
    # An agent with the right to write briefings does so through its own route (the tool
    # core_role_tell), without waiting for a person: a briefing grants nothing. The right to
    # manage roles alone is not enough there.
    again = {"briefing": "Report to the maintainer in the general room."}
    waits = client.post(f"{path}/briefing", json=again, headers=_bearer(core, agent))
    assert waits.status_code == 403, waits.text
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.brief")
    core.permissions.grant(agent, by=admin, pattern="core.role.brief")
    by_tool = client.post(f"{path}/briefing", json=again, headers=_bearer(core, agent))
    assert by_tool.status_code == 200, by_tool.text
    assert by_tool.json()["briefing"] == again["briefing"]
    entry = core.audit.recent(1)[0]
    assert (entry.action, entry.outcome) == ("core.role.brief", "ok")
    assert "briefing length=" in entry.target
    assert again["briefing"] not in str(entry)
    # Without the right an agent does not, and a person uses the page.
    assert (
        client.post(f"{path}/briefing", json=again, headers=_bearer(core, reader)).status_code
        == 403
    )
    assert client.post(f"{path}/briefing", json=again, headers=me).status_code == 403


def test_a_display_name_is_set_in_a_strong_sign_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-x", Kind.AGENT)
    role = core.roles.create_role("devops", by=admin)
    _strong(core, client, admin)
    for path, name, wanted in (
        (f"principals/{agent.id}", "agent-x", "Agent X"),
        (f"estate/roles/{role.id}", "devops", "Dev Ops"),
    ):
        spaced = f" {wanted.replace(' ', '  ')} "
        url = f"/api/core/{path}/display-name"
        set_to = client.put(url, json={"display_name": spaced}, headers=ORIGIN)
        assert set_to.status_code == 200, set_to.text
        assert (set_to.json()["name"], set_to.json()["display_name"]) == (name, wanted)
        assert client.put(url, json={"display_name": "<b>"}, headers=ORIGIN).status_code == 400
        cleared = client.put(url, json={"display_name": None}, headers=ORIGIN)
        assert cleared.json()["display_name"] is None
    assert (
        client.put(
            "/api/core/principals/p_unknown/display-name", json={}, headers=ORIGIN
        ).status_code
        == 404
    )


def test_ai_or_program_is_said_by_a_person_and_changes_no_right(
    core: Core, client: TestClient
) -> None:
    admin = _admin(core, risky=(*RISKY, "core.principal.manage"))
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.identities.add("machine.server-a", Kind.AGENT)
    script = core.identities.add("script-a", Kind.AGENT, sort=Sort.PROGRAM)
    _strong(core, client, admin)
    url = f"/api/core/estate/roles/{role.id}/connections"
    ids = {
        name: client.post(url, json={"name": name, **more}, headers=ORIGIN).json()["principal"]
        for name, more in {"agent-a": {}, "agent-b": {"sort": "ai"}}.items()
    }
    wrong = client.post(url, json={"name": "agent-c", "sort": "robot"}, headers=ORIGIN)
    assert wrong.status_code == 422

    def listed() -> dict[str, str | None]:
        rows = client.get("/api/core/principals").json()
        for row in rows:  # the page of one says the same
            alone = client.get(f"/api/core/principals/{row['id']}").json()
            assert alone["sort"] == row["sort"]
        return {row["name"]: row["sort"] for row in rows}

    assert listed() == {
        "admin": "person",
        "agent-a": None,
        "agent-b": "ai",
        "machine.server-a": "machine",
        "script-a": "program",
    }
    agent = core.identities.get(ids["agent-a"])
    assert agent is not None
    before = core.permissions.effective_grants(agent)
    at = f"/api/core/principals/{agent.id}/sort"
    said = client.put(at, json={"sort": "ai"}, headers=ORIGIN)
    assert (said.status_code, said.json()["sort"]) == (200, "ai")
    assert client.put(at, json={"sort": "program"}, headers=ORIGIN).json()["sort"] == "program"
    assert core.permissions.effective_grants(agent) == before
    machine = core.identities.by_name("machine.server-a")
    assert machine is not None
    for never in (machine.id, admin.id):
        there = f"/api/core/principals/{never}/sort"
        assert client.put(there, json={"sort": "ai"}, headers=ORIGIN).status_code == 400
    # Not with a key, whatever it may do.
    client.cookies.clear()
    core.permissions.grant(script, by=admin, bootstrap=True, pattern="core.principal.manage")
    assert client.put(at, json={"sort": "ai"}, headers=_bearer(core, script)).status_code == 403


def test_an_app_that_signs_in_is_an_ai(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    app, _, _ = core.roles.connect(role.id, "app-a", by=admin, days=1, via=None)
    assert core.identities.sorts() == {app.id: Sort.AI}
