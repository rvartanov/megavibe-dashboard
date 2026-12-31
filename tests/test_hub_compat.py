"""The hub's ``/v0`` on its old address (ADR 0013 decision 12, ``docs/migration/hub.md``).

A synthetic hub database (``fixtures/hub_schema_v18.sql``) with made-up participants and
tokens is imported with ``mvd hub import``; then agents call the compatibility app with their
old hub tokens. The tokens below are made up for these tests and exist nowhere else.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import cli
from mvd.app import build_core, create_app, hub_compat_app, hub_import, hub_token_revoke
from mvd.communication import Service, hub_compat
from mvd.communication.conversations import (
    CREATE,
    MANAGE,
    READ,
    SIGNAL,
    TASK_ASSIGN,
    TASK_STATUS,
    WAITS_PER_PRINCIPAL,
    WRITE,
)
from mvd.concierge.cases import Cases
from mvd.core.context import Core
from mvd.core.i18n import catalogue, placeholders
from mvd.core.identity import Kind, Principal
from mvd.docs.log import LOG_READ, LOG_WRITE
from mvd.docs.pages import PAGE_READ, PAGE_WRITE
from mvd.docs.registers import REGISTER_DEFINE, REGISTER_READ, REGISTER_WRITE, Registers
from mvd.docs.values import VALUE_READ, VALUE_WRITE

SCHEMA = (Path(__file__).parent / "fixtures" / "hub_schema_v18.sql").read_text()
T0 = "2026-11-01T08:00:00.000000Z"
ALEX, BOT, EVE, OLD = (
    "p_00000000000000a1",
    "p_00000000000000b2",
    "p_00000000000000e5",
    "p_00000000000000c3",
)
CIRCLE, PRIVATE = "c_00000000000000c1", "c_00000000000000c2"


def token(letter: str) -> str:
    return "hub_" + letter * 43


BOT_TOKEN, EVE_TOKEN, OLD_TOKEN = token("b"), token("e"), token("o")
REVOKED, EXPIRED, OAUTH = token("r"), token("x"), token("a")
MEMBER = (READ, CREATE, WRITE, TASK_STATUS)
WIKI = (
    PAGE_READ,
    PAGE_WRITE,
    LOG_READ,
    LOG_WRITE,
    REGISTER_READ,
    REGISTER_WRITE,
    VALUE_READ,
    VALUE_WRITE,
)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hub_db(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany(
        "INSERT INTO participant (id, name, kind, role, active, created_at) VALUES (?,?,?,?,?,?)",
        [
            (ALEX, "Alex Example", "human", "admin", 1, T0),
            (BOT, "Ops Bot", "agent", "trusted", 1, T0),
            (EVE, "Eve Agent", "agent", "member", 1, T0),
            (OLD, "Old Helper", "agent", "member", 0, T0),
        ],
    )
    db.executemany("INSERT INTO domain VALUES (?, ?)", [("ops", T0)])
    db.executemany(
        "INSERT INTO token (id, participant, hash, label, created_at, expires_at, revoked_at,"
        " parent) VALUES (?,?,?,?,?,?,?,?)",
        [
            ("t_bot", BOT, digest(BOT_TOKEN), "bot", T0, "2099-01-01T00:00:00Z", None, None),
            ("t_eve", EVE, digest(EVE_TOKEN), "eve", T0, None, None, None),
            ("t_old", OLD, digest(OLD_TOKEN), "old", T0, None, None, None),
            ("t_rev", BOT, digest(REVOKED), "gone", T0, None, "2026-11-02T00:00:00Z", None),
            ("t_exp", BOT, digest(EXPIRED), "late", T0, "2026-11-03T00:00:00Z", None, None),
            # An OAuth access token hangs on the token that approved it: not imported.
            ("t_app", BOT, digest(OAUTH), "app", T0, None, None, "t_bot"),
        ],
    )
    db.executemany(
        "INSERT INTO conversation (id, domain, visibility, title, created_by, created_at)"
        " VALUES (?, 'ops', ?, ?, ?, ?)",
        [(CIRCLE, "circle", "Planning", ALEX, T0), (PRIVATE, "private", "Just us", ALEX, T0)],
    )
    db.executemany(
        "INSERT INTO conversation_member (conversation, participant, added_by, added_at)"
        " VALUES (?, ?, ?, ?)",
        [
            (CIRCLE, ALEX, ALEX, T0),
            (CIRCLE, BOT, ALEX, T0),
            (PRIVATE, ALEX, ALEX, T0),
            (PRIVATE, EVE, ALEX, T0),
        ],
    )
    db.execute(
        "INSERT INTO message (seq, id, conversation, sender, sender_layer, sender_role, kind,"
        " text, mentions, created_at) VALUES (1, 'm_0000000000000001', ?, ?, 3, 'admin',"
        " 'normal', 'hello @ops-bot', ?, ?)",
        (CIRCLE, ALEX, f'["{BOT}"]', T0),
    )
    db.commit()
    db.close()
    return path


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    hub_import(built, hub_db(tmp_path / "hub.sqlite3"), apply=True)
    yield built
    built.store.close()


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    return who


def principal(core: Core, name: str) -> Principal:
    found = core.identities.by_name(name)
    assert found is not None
    return found


def grant(core: Core, admin: Principal, name: str, patterns: tuple[str, ...]) -> Principal:
    who = principal(core, name)
    for pattern in patterns:
        core.permissions.grant(who, by=admin, pattern=pattern)
    return who


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(hub_compat_app(core), client=("127.0.0.1", 50000))


def call(client: TestClient, method: str, path: str, value: str | None, **kw: Any) -> Any:
    headers = kw.pop("headers", {})
    if value is not None:
        headers["Authorization"] = f"Bearer {value}"
    return client.request(method, f"/v0{path}", headers=headers, **kw)


def denied(core: Core, action: str) -> list[str]:
    return [e.actor for e in core.audit.entries() if e.action == action and e.outcome == "denied"]


# -- the import ----------------------------------------------------------------


def test_the_import_keeps_hashes_only_and_leaves_out_oauth(core: Core) -> None:
    with core.store.reading() as db:
        rows = db.execute("SELECT id, hash, revoked_at FROM comm_hub_token ORDER BY id").fetchall()
        dump = "\n".join(db.iterdump())
        core_tokens = db.execute("SELECT count(*) FROM token").fetchone()[0]
    assert [r[0] for r in rows] == ["t_bot", "t_eve", "t_exp", "t_old", "t_rev"]
    assert {r[1] for r in rows} == {
        digest(t) for t in (BOT_TOKEN, EVE_TOKEN, EXPIRED, OLD_TOKEN, REVOKED)
    }
    for plain in (BOT_TOKEN, EVE_TOKEN, OLD_TOKEN, REVOKED, EXPIRED, OAUTH):
        assert plain not in dump
    assert digest(OAUTH) not in dump
    assert core_tokens == 0  # a hub token is no MVD token


def test_the_cli_prints_token_counts_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = hub_db(tmp_path / "hub.sqlite3")
    code = cli.main(["hub", "import", "--data", str(tmp_path / "d"), "--hub-db", str(source)])
    out = capsys.readouterr().out
    assert code == 0
    assert "Hub tokens: 5 for the /v0 compatibility listener (2 revoked, 1 expired)" in out
    assert "1 OAuth, passkey and link rows left out" in out
    assert "t_bot" not in out
    assert digest(BOT_TOKEN) not in out


# -- who may call ----------------------------------------------------------------


def test_health_needs_no_token(client: TestClient) -> None:
    assert call(client, "GET", "/health", None).json() == {"ok": True}


@pytest.mark.parametrize(
    "value",
    [None, token("z"), REVOKED, EXPIRED, OLD_TOKEN, OAUTH, "mvd_" + "m" * 43, "not-a-token"],
)
def test_unknown_revoked_expired_inactive_and_other_tokens_are_refused(
    client: TestClient, value: str | None
) -> None:
    answer = call(client, "GET", "/me", value)
    assert answer.status_code == 401
    assert answer.json()["error"] == "unauthorized"


def test_a_switched_off_participant_stays_off_on_a_reused_principal(tmp_path: Path) -> None:
    # An active MVD principal of the same name is reused for the hub's switched-off one:
    # its old token comes in revoked and does not authenticate.
    built = build_core(tmp_path / "data")
    built.identities.add("old-helper", Kind.AGENT)
    hub_import(built, hub_db(tmp_path / "hub.sqlite3"), apply=True)
    reused = principal(built, "old-helper")
    assert reused.active
    compat = TestClient(hub_compat_app(built), client=("127.0.0.1", 50000))
    assert call(compat, "GET", "/me", OLD_TOKEN).status_code == 401
    built.store.close()


def test_other_credentials_are_refused(client: TestClient) -> None:
    for headers in (
        {"Authorization": f"Basic {BOT_TOKEN}"},
        {"Authorization": f"bearer {BOT_TOKEN}"},
        {"Cookie": f"hub_session={BOT_TOKEN}"},
    ):
        assert client.get("/v0/me", headers=headers).status_code == 401


def test_an_mvd_token_is_refused_here(core: Core, client: TestClient, admin: Principal) -> None:
    bot = grant(core, admin, "ops-bot", MEMBER)
    _, mvd_token = core.identities.issue_token(bot.id, "mvd")
    assert call(client, "GET", "/me", mvd_token).status_code == 401


def test_a_hub_token_is_refused_on_mvd(core: Core, admin: Principal) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    with TestClient(create_app(core), base_url="http://127.0.0.1") as main:
        answer = main.get(
            "/api/communication/conversations", headers={"Authorization": f"Bearer {BOT_TOKEN}"}
        )
    assert answer.status_code == 401


def test_revoked_in_mvd_is_refused_at_once(core: Core, client: TestClient) -> None:
    assert call(client, "GET", "/me", BOT_TOKEN).status_code == 200
    assert hub_token_revoke(core, "t_bot") is True
    assert call(client, "GET", "/me", BOT_TOKEN).status_code == 401
    assert hub_token_revoke(core, "t_bot") is False
    assert any(e.action == "communication.hub_token.revoke" for e in core.audit.entries())


def test_mvd_tells_which_old_keys_are_still_used(
    core: Core, client: TestClient, admin: Principal
) -> None:
    def keys(who: Principal) -> Any:
        token = core.identities.issue_token(who.id, "test")[1]
        with TestClient(create_app(core), base_url="http://127.0.0.1") as main:
            return main.get(
                "/api/communication/hub-keys", headers={"Authorization": f"Bearer {token}"}
            )

    before = keys(admin).json()
    # Only what still works: not the revoked and expired ones, nor of who is switched off.
    assert [(k["id"], k["last_used_at"]) for k in before["keys"]] == [
        ("t_eve", None),
        ("t_bot", None),
    ]
    assert call(client, "GET", "/me", BOT_TOKEN).status_code == 200
    assert call(client, "GET", "/me", REVOKED).status_code == 401
    after = keys(admin)
    assert [k["id"] for k in after.json()["keys"]] == ["t_bot", "t_eve"]
    first, second = after.json()["keys"]
    assert first["last_used_at"] >= before["since"]
    assert second["last_used_at"] is None
    assert BOT_TOKEN not in after.text
    assert digest(BOT_TOKEN) not in after.text
    # Written once a minute, and a second look within a long wait is no new use.
    assert call(client, "GET", "/me", BOT_TOKEN).status_code == 200
    assert hub_compat.authenticate(core, [f"Bearer {EVE_TOKEN}"], again=True) is not None
    assert keys(admin).json()["keys"] == after.json()["keys"]
    # Only for whoever may read people and agents.
    assert keys(principal(core, "eve-agent")).status_code == 403


def test_the_cli_revokes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "d"
    source = hub_db(tmp_path / "hub.sqlite3")
    assert cli.main(["hub", "import", "--data", str(data), "--hub-db", str(source), "--apply"]) == 0
    assert cli.main(["hub", "token", "revoke", "--data", str(data), "--id", "t_eve"]) == 0
    assert cli.main(["hub", "token", "revoke", "--data", str(data), "--id", "t_eve"]) == 1
    built = build_core(data)
    try:
        assert hub_compat.authenticate(built, [f"Bearer {EVE_TOKEN}"]) is None
    finally:
        built.store.close()


def test_a_deactivated_principal_is_refused(core: Core, client: TestClient) -> None:
    core.identities.set_active(principal(core, "ops-bot").id, False)
    assert call(client, "GET", "/me", BOT_TOKEN).status_code == 401


def test_a_call_with_a_hub_token_counts_as_seen_after_a_wake(
    core: Core, client: TestClient, admin: Principal
) -> None:
    bot = principal(core, "ops-bot")
    core.wakes.set_webhook(bot.id, "https://hooks.example.test/wake", admin)
    before = core.wakes.get(bot.id)
    assert before is not None
    assert before.seen_at is None
    assert call(client, "GET", "/me", "hub_" + "z" * 43).status_code == 401
    after = core.wakes.get(bot.id)
    assert after is not None
    assert after.seen_at is None
    # A look again within a long wait is not a new call.
    assert hub_compat.authenticate(core, [f"Bearer {BOT_TOKEN}"], again=True) is not None
    after = core.wakes.get(bot.id)
    assert after is not None
    assert after.seen_at is None
    call(client, "GET", "/me", BOT_TOKEN)
    after = core.wakes.get(bot.id)
    assert after is not None
    assert after.seen_at is not None


def test_failed_attempts_are_limited_per_address(client: TestClient) -> None:
    for _ in range(hub_compat.FAILED_LIMIT):
        assert call(client, "GET", "/me", token("z")).status_code == 401
    blocked = call(client, "GET", "/me", BOT_TOKEN)
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "too_many_attempts"
    assert blocked.headers["Retry-After"] == "600"


# -- never more than the principal ---------------------------------------------------


def test_without_a_grant_the_token_is_refused_and_audited(core: Core, client: TestClient) -> None:
    # The hub called this participant "trusted": in MVD it has no grant yet.
    answer = call(client, "GET", "/conversations", BOT_TOKEN)
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert "agent:ops-bot" in denied(core, READ)
    page = call(client, "GET", "/handbook/page", BOT_TOKEN, params={"path": "rules"})
    assert page.status_code == 403
    assert "agent:ops-bot" in denied(core, PAGE_READ)


def test_a_read_grant_does_not_let_it_write(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", (READ, PAGE_READ))
    assert call(client, "GET", "/conversations", BOT_TOKEN).status_code == 200
    post = call(client, "POST", f"/conversations/{CIRCLE}/messages", BOT_TOKEN, json={"text": "x"})
    assert post.status_code == 403
    assert "agent:ops-bot" in denied(core, WRITE)
    page = call(
        client, "PUT", "/handbook/page", BOT_TOKEN, json={"path": "a", "body": "# A", "reason": "r"}
    )
    assert page.status_code == 403
    assert "agent:ops-bot" in denied(core, PAGE_WRITE)


def test_a_non_member_gets_not_found(core: Core, client: TestClient, admin: Principal) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    for path in (
        f"/conversations/{PRIVATE}/messages",
        "/conversations/c_00000000000000ff/messages",
    ):
        answer = call(client, "GET", path, BOT_TOKEN)
        assert (answer.status_code, answer.json()["error"]) == (404, "not_found")
    post = call(client, "POST", f"/conversations/{PRIVATE}/messages", BOT_TOKEN, json={"text": "x"})
    assert post.status_code == 404


def test_me_shows_what_mvd_grants(core: Core, client: TestClient, admin: Principal) -> None:
    me = call(client, "GET", "/me", BOT_TOKEN).json()
    assert me["id"] == BOT
    assert (me["name"], me["kind"], me["role"], me["domains"]) == ("ops-bot", "agent", "member", {})
    grant(core, admin, "ops-bot", MEMBER)
    assert call(client, "GET", "/me", BOT_TOKEN).json()["domains"] == {"ops": "advise"}
    grant(core, admin, "ops-bot", (MANAGE,))
    assert call(client, "GET", "/me", BOT_TOKEN).json()["domains"] == {"ops": "manage"}


# -- the kept routes -----------------------------------------------------------------


def test_conversations_with_the_hubs_ids(core: Core, client: TestClient, admin: Principal) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    listed = call(client, "GET", "/conversations", BOT_TOKEN).json()
    assert [c["id"] for c in listed] == [CIRCLE]
    assert {m["id"] for m in listed[0]["members"]} == {ALEX, BOT}
    assert sorted(call(client, "GET", f"/conversations/{CIRCLE}/members", BOT_TOKEN).json()) == [
        ALEX,
        BOT,
    ]
    messages = call(client, "GET", f"/conversations/{CIRCLE}/messages?after=0", BOT_TOKEN).json()
    assert [(m["seq"], m["sender"], m["conversation"]) for m in messages] == [(1, ALEX, CIRCLE)]
    inbox = call(client, "GET", "/inbox", BOT_TOKEN).json()
    assert inbox["conversations"][0]["id"] == CIRCLE
    attention = call(client, "GET", "/attention", BOT_TOKEN).json()
    assert attention["items"][0]["id"] == f"conv:{CIRCLE}"

    posted = call(
        client,
        "POST",
        f"/conversations/{CIRCLE}/messages",
        BOT_TOKEN,
        json={"text": "on it", "mentions": [ALEX], "reply_to": "m_0000000000000001"},
    )
    assert posted.status_code == 200
    body = posted.json()
    assert (body["sender"], body["mentions"], body["conversation"]) == (BOT, [ALEX], CIRCLE)
    assert call(client, "POST", "/inbox/seen", BOT_TOKEN, json={"up_to": 2}).json() == {"ok": True}
    read = call(client, "POST", f"/conversations/{CIRCLE}/read", BOT_TOKEN, json={})
    assert read.json() == {"ok": True}
    # The audit names the principal, as for every MVD call.
    assert any(
        e.action == WRITE and e.actor == "agent:ops-bot" and e.outcome == "ok"
        for e in core.audit.entries()
    )


def test_start_and_tasks(core: Core, client: TestClient, admin: Principal) -> None:
    grant(core, admin, "ops-bot", (*MEMBER, MANAGE, "communication.task.assign"))
    grant(core, admin, "eve-agent", MEMBER)
    started = call(
        client,
        "POST",
        "/conversations",
        BOT_TOKEN,
        json={"domain": "ops", "visibility": "circle", "title": "Backups", "members": [EVE]},
    )
    assert started.status_code == 200
    made = started.json()
    assert made["id"].startswith("c_")
    assert made["domain"] == "ops"
    public = call(
        client,
        "POST",
        "/conversations",
        BOT_TOKEN,
        json={"domain": "ops", "visibility": "public", "title": "x"},
    )
    assert public.status_code == 400
    task = call(
        client,
        "POST",
        f"/conversations/{made['id']}/messages",
        BOT_TOKEN,
        json={"text": "check server-a", "kind": "task", "assignee": EVE},
    ).json()
    assert (task["assignee"], task["status"]) == (EVE, "open")
    refused = call(
        client, "POST", f"/messages/{task['id']}/status", BOT_TOKEN, json={"status": "done"}
    )
    # Only the assignee moves a task: the hub's code for "not yours to do".
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    by_item = call(
        client,
        "POST",
        "/attention/act",
        BOT_TOKEN,
        json={"item": f"task:{task['id']}", "action": "done"},
    )
    assert (by_item.status_code, by_item.json()["error"]) == (403, "forbidden")
    unknown = call(
        client, "POST", f"/messages/{task['id']}/status", EVE_TOKEN, json={"status": "bogus"}
    )
    assert (unknown.status_code, unknown.json()["error"]) == (400, "invalid")
    done = call(
        client, "POST", f"/messages/{task['id']}/status", EVE_TOKEN, json={"status": "done"}
    )
    assert done.json() == {"ok": True}


def test_the_handbook_log_and_registers(core: Core, client: TestClient, admin: Principal) -> None:
    grant(core, admin, "ops-bot", (*WIKI, REGISTER_DEFINE))
    written = call(
        client,
        "PUT",
        "/handbook/page",
        BOT_TOKEN,
        json={"path": "services/backups", "body": "# Backups\nNightly.", "reason": "start"},
    )
    assert (written.status_code, written.json()["version"]) == (200, 1)
    stale = call(
        client,
        "PUT",
        "/handbook/page",
        BOT_TOKEN,
        json={"path": "services/backups", "body": "# B", "base_version": 0},
    )
    assert (stale.status_code, stale.json()["error"]) == (409, "conflict")
    page = call(client, "GET", "/handbook/page", BOT_TOKEN, params={"path": "services/backups"})
    assert (page.json()["body"], page.json()["author"]) == ("# Backups\nNightly.", BOT)
    missing = call(client, "GET", "/handbook/page", BOT_TOKEN, params={"path": "nothing"})
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert call(client, "GET", "/handbook/page", BOT_TOKEN).status_code == 400
    hits = call(client, "GET", "/handbook/search", BOT_TOKEN, params={"q": "nightly"}).json()
    assert hits["hits"][0]["path"] == "services/backups"
    assert call(client, "GET", "/handbook?prefix=services/", BOT_TOKEN).json()["pages"]

    line = call(client, "POST", "/handbook/log", BOT_TOKEN, json={"kind": "change", "text": "ok"})
    assert line.status_code == 200
    lines = call(client, "GET", "/handbook/log?limit=5", BOT_TOKEN).json()["lines"]
    assert [entry["text"] for entry in lines] == ["ok"]

    fields = [{"name": "owner", "type": "participant"}, {"name": "note", "type": "text"}]
    defined = call(
        client, "PUT", "/registers/waiting", BOT_TOKEN, json={"title": "Waiting", "fields": fields}
    )
    assert defined.status_code == 200
    put = call(
        client,
        "PUT",
        "/registers/waiting/entries/review",
        BOT_TOKEN,
        json={"data": {"owner": ALEX, "note": ALEX}, "base_version": 0},
    )
    assert put.status_code == 200
    history = call(client, "GET", "/registers/waiting/entries/review", BOT_TOKEN).json()
    assert history["versions"][0]["data"]["owner"] == ALEX
    # Only a participant field is translated: text that looks like an id stays as given.
    kept = {e.key: e.data for e in Registers(core.store).entries("waiting")}["review"]
    assert kept["note"] == ALEX
    assert kept["owner"] == principal(core, "alex-example").id
    # On the way out too: only the participant field is translated back.
    alex_id = principal(core, "alex-example").id
    odd = call(
        client,
        "PUT",
        "/registers/waiting/entries/odd",
        BOT_TOKEN,
        json={"data": {"owner": ALEX, "note": alex_id + " cv_00000000000000c1"}, "base_version": 0},
    )
    assert odd.status_code == 200
    plain = call(
        client,
        "PUT",
        "/registers/waiting/entries/plain",
        BOT_TOKEN,
        json={"data": {"note": alex_id}, "base_version": 0},
    )
    assert plain.status_code == 200
    shown = call(client, "GET", "/registers/waiting", BOT_TOKEN).json()
    by_key = {e["key"]: e["data"] for e in shown["entries"]}
    assert by_key["plain"]["note"] == alex_id
    assert by_key["odd"]["owner"] == ALEX
    odd_kind = "cv_00000000000000c1"
    stored = call(
        client, "PUT", "/handbook/values", BOT_TOKEN, json={"key": odd_kind, "value": "x"}
    )
    assert stored.status_code == 200, stored.text
    listed_values = call(client, "GET", "/handbook/values", BOT_TOKEN).json()
    for answer in (stored.json(), listed_values):
        assert odd_kind in json.dumps(answer)
        assert '"c_00000000000000c1"' not in json.dumps(answer)
    kinds = [{"name": "kind", "type": "enum", "options": [odd_kind, "plain"]}]
    made = call(client, "PUT", "/registers/kinds", BOT_TOKEN, json={"title": "K", "fields": kinds})
    assert made.status_code == 200
    listed = call(client, "GET", "/registers/kinds", BOT_TOKEN).json()
    assert listed["fields"][0]["options"] == [odd_kind, "plain"]
    chosen = call(
        client,
        "PUT",
        "/registers/kinds/entries/one",
        BOT_TOKEN,
        json={"data": {"kind": odd_kind}, "base_version": 0},
    )
    assert chosen.status_code == 200, chosen.text
    again = call(client, "GET", "/registers/waiting/entries/plain", BOT_TOKEN).json()
    assert again["versions"][0]["data"]["note"] == alex_id
    long_key = "k" + "-x" * 39  # 79 characters: longer than other ids on these routes
    longer = call(
        client,
        "PUT",
        f"/registers/waiting/entries/{long_key}",
        BOT_TOKEN,
        json={"data": {"owner": ALEX}, "base_version": 0},
    )
    assert longer.status_code == 200
    assert call(client, "GET", "/registers", BOT_TOKEN).status_code == 200
    assert call(client, "GET", "/registers/checks", BOT_TOKEN).status_code == 200
    assert call(client, "GET", "/registers/nothing", BOT_TOKEN).status_code == 404


def test_routes_not_kept_answer_not_found(core: Core, client: TestClient) -> None:
    for method, path in (
        ("GET", "/aria/check"),
        ("GET", "/wake/beacons"),
        ("POST", "/participants/x/tokens"),
        ("POST", "/session"),
        ("GET", "/passkeys"),
    ):
        assert call(client, method, path, BOT_TOKEN).status_code == 404
    assert call(client, "DELETE", "/me", BOT_TOKEN).status_code == 405
    assert client.get("/mcp").status_code == 404


def test_an_entry_write_needs_no_read_grant(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", (REGISTER_DEFINE, REGISTER_WRITE))
    fields = [{"name": "owner", "type": "participant"}]
    made = call(
        client, "PUT", "/registers/waiting", BOT_TOKEN, json={"title": "W", "fields": fields}
    )
    assert made.status_code == 200, made.text
    put = call(
        client,
        "PUT",
        "/registers/waiting/entries/one",
        BOT_TOKEN,
        json={"data": {"owner": ALEX}, "base_version": 0},
    )
    assert put.status_code == 200, put.text
    entry = Registers(core.store).entries("waiting")[0]
    assert entry.data["owner"] == principal(core, "alex-example").id


# -- waiting (GET /v0/wait) ----------------------------------------------------------


def alex_posts(core: Core, admin: Principal, conversation: str, text: str, **kw: Any) -> Any:
    alex = grant(core, admin, "alex-example", MEMBER)
    return Service(core, core.perform).post(alex, conversation, text, **kw)


def wait_in_thread(client: TestClient, query: str, value: str = BOT_TOKEN) -> dict[str, Any]:
    """Start ``GET /v0/wait?query`` in a thread; the dict gets the answer and its time."""
    out: dict[str, Any] = {}

    def run() -> None:
        began = time.monotonic()
        out["answer"] = call(client, "GET", f"/wait?{query}", value)
        out["seconds"] = time.monotonic() - began

    out["thread"] = threading.Thread(target=run, daemon=True)
    out["thread"].start()
    return out


def test_wait_answers_as_soon_as_a_message_for_the_caller_arrives(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    waiting = wait_in_thread(client, "after=1&timeout=30")
    time.sleep(0.3)
    alex_posts(core, admin, "cv_00000000000000c1", "a question for @ops-bot")
    waiting["thread"].join(15)
    answer = waiting["answer"]
    assert answer.status_code == 200, answer.text
    assert waiting["seconds"] < 15
    body = answer.json()
    assert [m["text"] for m in body["messages"]] == ["a question for @ops-bot"]
    message = body["messages"][0]
    assert (message["conversation"], message["sender"], message["mentions"]) == (
        CIRCLE,
        ALEX,
        [BOT],
    )
    assert body["up_to"] == message["seq"]


def test_wait_answers_empty_after_the_timeout(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    began = time.monotonic()
    answer = call(client, "GET", "/wait?timeout=1", BOT_TOKEN)
    assert answer.status_code == 200
    assert answer.json() == {"messages": [], "up_to": 1}
    assert 0.9 <= time.monotonic() - began < 5
    # Without after it starts at the newest message: the old mention is not returned.
    assert call(client, "GET", "/wait?timeout=0", BOT_TOKEN).json()["messages"] == []
    # From the start, the imported mention is there at once.
    old = call(client, "GET", "/wait?after=0", BOT_TOKEN).json()
    assert [m["id"] for m in old["messages"]] == ["m_0000000000000001"]


def test_wait_scope_direct_leaves_out_what_is_not_for_the_caller(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    alex_posts(core, admin, "cv_00000000000000c1", "general news for the circle")
    direct = call(client, "GET", "/wait?after=1&timeout=1", BOT_TOKEN).json()
    assert direct["messages"] == []
    assert direct["up_to"] == 2  # the cursor moves past it
    everything = call(client, "GET", "/wait?after=1&scope=all&timeout=1", BOT_TOKEN).json()
    assert [m["text"] for m in everything["messages"]] == ["general news for the circle"]


def test_wait_never_shows_a_conversation_the_caller_cannot_read(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    grant(core, admin, "eve-agent", MEMBER)
    # The bot has the grant on the space but is no member of the private conversation.
    alex_posts(core, admin, "cv_00000000000000c2", "only for eve")
    answer = call(client, "GET", "/wait?after=1&scope=all&timeout=1", BOT_TOKEN).json()
    assert answer == {"messages": [], "up_to": 2}
    eve = call(client, "GET", "/wait?after=1&timeout=1", EVE_TOKEN).json()
    assert [m["text"] for m in eve["messages"]] == ["only for eve"]
    assert eve["messages"][0]["conversation"] == PRIVATE


def test_wait_without_a_read_grant_is_refused(core: Core, client: TestClient) -> None:
    answer = call(client, "GET", "/wait?timeout=1", BOT_TOKEN)
    assert answer.status_code == 403
    assert "ops-bot" in " ".join(denied(core, READ))


@pytest.mark.parametrize(
    "query", ["after=abc", "after=-1", "timeout=soon", "timeout=-5", "scope=everything"]
)
def test_wait_rejects_bad_parameters(
    core: Core, client: TestClient, admin: Principal, query: str
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    answer = call(client, "GET", f"/wait?{query}", BOT_TOKEN)
    assert answer.status_code == 400
    assert answer.json()["error"] == "invalid"


def test_wait_is_get_only_and_needs_a_hub_token(client: TestClient) -> None:
    assert call(client, "POST", "/wait", BOT_TOKEN).status_code == 405
    assert call(client, "GET", "/wait?timeout=1", None).status_code == 401


def test_waits_are_capped_per_principal(core: Core, client: TestClient, admin: Principal) -> None:
    bot = grant(core, admin, "ops-bot", MEMBER)
    for _ in range(WAITS_PER_PRINCIPAL):
        assert SIGNAL.take(bot.id)
    try:
        answer = call(client, "GET", "/wait?timeout=1", BOT_TOKEN)
        assert answer.status_code == 429
        assert answer.json()["error"] == "too_many_streams"
    finally:
        for _ in range(WAITS_PER_PRINCIPAL):
            SIGNAL.give_back(bot.id)
    assert call(client, "GET", "/wait?timeout=1", BOT_TOKEN).status_code == 200


def test_a_token_revoked_during_a_wait_ends_it(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    waiting = wait_in_thread(client, "after=1&timeout=30")
    time.sleep(0.3)
    assert hub_token_revoke(core, "t_bot") is True
    waiting["thread"].join(15)
    assert waiting["answer"].status_code == 401
    assert waiting["seconds"] < 15


def test_participants_are_the_people_in_readable_conversations(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    people = call(client, "GET", "/participants", BOT_TOKEN).json()
    assert {p["id"]: p["name"] for p in people} == {ALEX: "alex-example", BOT: "ops-bot"}
    assert {p["kind"] for p in people} == {"human", "agent"}
    # Eve shares no conversation with the bot: not listed.
    assert EVE not in {p["id"] for p in people}


def test_attention_act_marks_read_and_moves_tasks(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    core.permissions.grant(principal(core, "alex-example"), by=admin, pattern=TASK_ASSIGN)
    task = alex_posts(
        core, admin, "cv_00000000000000c1", "check it", kind="task", assignee="ops-bot"
    )
    items = {i["id"] for i in call(client, "GET", "/attention", BOT_TOKEN).json()["items"]}
    assert items == {f"conv:{CIRCLE}", f"task:{task.id}"}

    def act(item: str, action: str) -> Any:
        return call(
            client, "POST", "/attention/act", BOT_TOKEN, json={"item": item, "action": action}
        )

    assert act(f"conv:{CIRCLE}", "read").status_code == 200
    assert act(f"task:{task.id}", "accept").json()["message"]["status"] == "accepted"
    assert call(client, "GET", "/attention", BOT_TOKEN).json()["items"] == []
    assert act(f"task:{task.id}", "later").status_code == 400
    assert act("proposal:x", "accept").status_code == 400


def test_attention_has_the_hubs_fields(core: Core, client: TestClient, admin: Principal) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    core.permissions.grant(principal(core, "alex-example"), by=admin, pattern=TASK_ASSIGN)
    planning = "cv_00000000000000c1"
    alex_posts(
        core,
        admin,
        planning,
        "@ops-bot see https://example.test/a, https://example.test/a and (https://example.test/b).",
    )
    news = alex_posts(core, admin, planning, "just news for everyone")
    task = alex_posts(
        core,
        admin,
        planning,
        "check https://example.test/task",
        kind="task",
        assignee="ops-bot",
    )
    found = call(client, "GET", "/attention", BOT_TOKEN).json()
    assert found["counts"] == {"decide": 0, "mention": 1, "task": 1, "waiting": 0}
    assert found["later"] == []
    mention, todo = found["items"]
    assert mention["actions"] == ["open", "read"]
    assert mention["links"] == ["https://example.test/a", "https://example.test/b"]
    # Where the hub put it: the newest unread message of others, a task for me left out.
    assert mention["up_to"] == news.seq
    assert todo["ref"] == task.id
    assert todo["actions"] == ["accept", "refuse"]
    assert todo["links"] == ["https://example.test/task"]
    # Every action a listed item names works, except opening, which is the reader's own.
    for item, action in ((mention, "read"), (todo, "accept")):
        done = call(
            client, "POST", "/attention/act", BOT_TOKEN, json={"item": item["id"], "action": action}
        )
        assert done.status_code == 200
    assert call(client, "GET", "/attention", BOT_TOKEN).json()["total"] == 0


def test_attention_shows_open_cases_to_who_may_read_them(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    call(client, "POST", f"/conversations/{CIRCLE}/read", BOT_TOKEN, json={})
    cases = Cases(core.store)
    urgent = cases.signal(
        "monitoring.incident",
        "check:site-a",
        key="case.signal.incident_opened",
        text={"en": "Site A is down", "nl": "Site A is weg"},
        data={"severity": 1, "status": "down"},
    )
    assert urgent is not None
    cases.note(admin, urgent, "looking at it")
    cases.signal(
        "system.inventory",
        "machine:server-a",
        key="case.signal.inventory_new",
        data={"kind": "service", "name": "odd.service", "count": 1},
    )
    done = cases.signal("system.silent", "machine:server-b", key="case.signal.silent")
    assert done is not None
    cases.clear("system.silent", "machine:server-b", key="case.signal.back")

    assert call(client, "GET", "/attention", BOT_TOKEN).json()["total"] == 0
    assert denied(core, "concierge.case.read") == []  # a look is not a refused request

    grant(core, admin, "ops-bot", ("concierge.case.read",))
    found = call(client, "GET", "/attention", BOT_TOKEN).json()
    assert (found["total"], found["counts"]["waiting"]) == (2, 2)
    shown = {i["title"]: i for i in found["items"]}
    down = shown["Check down: site-a"]
    assert (down["ref"], down["severity"], down["detail"]) == (urgent, 1, "Site A is down")
    new = shown["Something new on a machine: server-a"]
    assert new["severity"] is None
    assert "odd.service" in new["detail"]
    act = {"item": down["id"], "action": "accept"}
    assert call(client, "POST", "/attention/act", BOT_TOKEN, json=act).status_code >= 400
    assert len(cases.all(open_only=True)) == 2


def test_every_kind_of_signal_has_words_in_the_attention_list(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", (*MEMBER, "concierge.case.read"))
    call(client, "POST", f"/conversations/{CIRCLE}/read", BOT_TOKEN, json={})
    texts = {k: t for k, t in catalogue("en").items() if k.startswith("case.signal.")}
    assert len(texts) > 20
    for key, text in texts.items():
        data = {name: f"<{name}>" for name in placeholders(text)}
        Cases(core.store).signal("system.silent", f"machine:{key}", key=key, data=data)
    # One without its data loses its words, not the list.
    Cases(core.store).signal("system.silent", "machine:odd", key="case.signal.date_due")
    found = call(client, "GET", "/attention", BOT_TOKEN).json()
    details = {i["title"].split(": ")[1]: i["detail"] for i in found["items"]}
    assert found["total"] == len(texts) + 1
    assert details.pop("odd") is None
    assert details == {k: t.replace("{", "<").replace("}", ">") for k, t in texts.items()}


def test_a_task_for_me_is_not_counted_as_unread_too(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    core.permissions.grant(principal(core, "alex-example"), by=admin, pattern=TASK_ASSIGN)
    call(client, "POST", f"/conversations/{CIRCLE}/read", BOT_TOKEN, json={})
    alex_posts(core, admin, "cv_00000000000000c1", "do it", kind="task", assignee="ops-bot")
    found = call(client, "GET", "/attention", BOT_TOKEN).json()
    assert [i["kind"] for i in found["items"]] == ["task"]
    assert (found["unread"], found["unread_total"]) == ([], 0)


# -- bodies that cannot be used ----------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        '{"text": ' + "[" * 30_000 + "]" * 30_000 + "}",
        '{"text": ' + "[" * 900 + "]" * 900 + "}",
        '{"text": ' + '{"a": ' * 900 + "1" + "}" * 900 + "}",
        '{"text": "hello", "extra": ' + "[" * 900 + "]" * 900 + "}",
        '{"text": "hello", "extra": ' + "9" * 1_000 + "}",
        '{"text": "half \\ud800"}',
        '{"text": "hello", "\\udfff": 1}',
        '{"text": "hello", "mentions": ["\\ud800"]}',
        "{" * 2,
        "[]",
    ],
    ids=[
        "deep",
        "less-deep",
        "objects",
        "deep-beside",
        "number-beside",
        "half",
        "half-key",
        "half-in-list",
        "broken",
        "list",
    ],
)
def test_a_body_that_cannot_be_used_is_refused(
    core: Core, client: TestClient, admin: Principal, body: str
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    answer = call(client, "POST", f"/conversations/{CIRCLE}/messages", BOT_TOKEN, content=body)
    assert (answer.status_code, answer.json()["error"]) == (400, "invalid")


def test_a_number_that_does_not_fit_is_refused(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", (*MEMBER, *WIKI))
    huge = 10**22
    page = {"path": "house", "body": "# House\n", "base_version": 0, "reason": "new"}
    assert call(client, "PUT", "/handbook/page", BOT_TOKEN, json=page).status_code == 200
    back = {"path": "house", "version": huge, "base_version": 1, "reason": "back"}
    answer = call(client, "POST", "/handbook/restore", BOT_TOKEN, json=back)
    assert (answer.status_code, answer.json()["error"]) == (400, "invalid")


def test_text_outside_the_first_plane_still_goes_through(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    path = f"/conversations/{CIRCLE}/messages"
    answer = call(client, "POST", path, BOT_TOKEN, content='{"text": "sun \\ud83c\\udf1e"}')
    assert answer.status_code == 200, answer.text


def test_a_body_over_the_limit_is_not_read_to_the_end(
    core: Core, client: TestClient, admin: Principal
) -> None:
    grant(core, admin, "ops-bot", MEMBER)
    sent = 0

    async def receive() -> dict[str, Any]:
        nonlocal sent
        sent += 1
        return {"type": "http.request", "body": b" " * 16_384, "more_body": sent < 100}

    answers: list[Any] = []

    async def send(message: Any) -> None:
        answers.append(message)

    path = f"/v0/conversations/{CIRCLE}/messages"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {BOT_TOKEN}".encode())],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 80),
    }
    asyncio.run(hub_compat_app(core)(scope, receive, send))
    assert answers[0]["status"] == 413
    assert sent == hub_compat.MAX_BODY // 16_384 + 1

    full = b'{"text": "hello"}'.ljust(hub_compat.MAX_BODY)
    url = f"/conversations/{CIRCLE}/messages"
    assert call(client, "POST", url, BOT_TOKEN, content=full).status_code == 200
    assert call(client, "POST", url, BOT_TOKEN, content=full + b" ").status_code == 413
