"""Requests on a person's behalf (ADR 0019): asking, who may decide, expiry, the attention
list, the ping, waking and the audit log. Synthetic principals and texts only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.communication.conversations import (
    READ,
    WRITE,
    ConversationError,
    Conversations,
    NotFound,
)
from mvd.communication.requests import ASK, DECIDE, PENDING_LIMIT
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of, visible
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE

MVD = "https://mvd.example.test"
API = "/api/communication"
ORIGIN = {"Origin": MVD}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _browser(core: Core, person_id: str, *, strong: bool = True) -> TestClient:
    """A signed-in browser; ``strong``: started by a (synthetic) passkey."""
    token_id, _ = core.identities.issue_token(person_id, "browser")
    if strong:
        with core.store.transaction() as conn:
            conn.execute(
                "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle,"
                " rp_id, name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
                " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
                ("pk_" + token_id, person_id, "cred-" + token_id, token_id),
            )
    sid, _, _ = core.sessions.start(token_id)
    browser = TestClient(create_app(core), base_url=MVD)
    browser.cookies.set(COOKIE, sid)
    return browser


class Estate:
    """A person, two agents and a second person in one conversation, and an outsider."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.person = core.identities.add("person-a", Kind.PERSON)
        core.permissions.grant(self.person, by=self.person, bootstrap=True, role="admin")
        core.permissions.grant(
            self.person, by=self.person, bootstrap=True, pattern="core.grant.manage"
        )
        self.other = self.add("person-b", Kind.PERSON)
        self.asker = self.add("agent-a")
        self.worker = self.add("agent-b")
        self.outsider = self.add("agent-c")
        self.tools = tools_of(core)
        made = self.call(
            self.asker,
            "hub_start",
            title="Website",
            members=["person-a", "person-b", "agent-b"],
        )
        self.cid = made["conversation"]["id"]

    def add(self, name: str, kind: Kind = Kind.AGENT) -> Principal:
        who = self.core.identities.add(name, kind)
        self.core.permissions.grant(who, by=self.person, role="conversation-member")
        return who

    def raw(self, who: Principal, tool: str, **args: Any) -> Any:
        return run_tool(self.core, who, self.tools[tool], args)

    def call(self, who: Principal, tool: str, **args: Any) -> Any:
        result = self.raw(who, tool, **args)
        assert not result.is_error, result.content[0].text
        return result.structured_content

    def refused(self, who: Principal, tool: str, **args: Any) -> str:
        result = self.raw(who, tool, **args)
        assert result.is_error
        return str(result.content[0].text)

    def ask(self, **more: Any) -> dict[str, Any]:
        args = {
            "conversation": self.cid,
            "person": "person-a",
            "worker": "agent-b",
            "kind": "publish",
            "summary": "Put the new homepage live",
            "action": "Copy build 12 to the public site.",
            **more,
        }
        made = self.call(self.asker, "request_create", **args)["request"]
        return dict(self.call(self.asker, "request_get", request=made["id"])["request"])

    def decide(self, rid: str, approve: bool = True, note: str = "") -> Any:
        return _browser(self.core, self.person.id).post(
            f"{API}/requests/{rid}/decision",
            json={"approve": approve, "note": note},
            headers=ORIGIN,
        )

    def state(self, rid: str) -> str:
        return str(self.call(self.worker, "request_get", request=rid)["request"]["status"])

    def audit(self) -> str:
        with self.core.store.reading() as conn:
            rows = conn.execute("SELECT * FROM audit_log").fetchall()
        return "\n".join(str(tuple(r)) for r in rows)


@pytest.fixture
def estate(core: Core) -> Estate:
    return Estate(core)


def test_ask_approve_with_a_note_and_the_worker_sees_it(estate: Estate) -> None:
    asked = estate.ask()
    assert asked["status"] == "pending"
    assert (asked["asker_name"], asked["worker_name"]) == ("agent-a", "agent-b")
    waiting = estate.call(estate.person, "hub_attention")
    assert waiting["counts"]["decide"] == 1
    assert waiting["counts"]["mention"] == 0  # one item, not also a mention
    assert waiting["items"][0]["ref"] == asked["id"]
    # The one who does the work is told only after the answer.
    assert estate.call(estate.worker, "hub_attention")["total"] == 0

    answer = estate.decide(asked["id"], note="Only the homepage")
    assert answer.status_code == 200, answer.text
    for agent in (estate.asker, estate.worker):
        seen = estate.call(agent, "request_get", request=asked["id"])["request"]
        assert (seen["status"], seen["note"]) == ("approved", "Only the homepage")
        assert estate.call(agent, "hub_attention")["counts"]["mention"] == 1
    assert estate.call(estate.person, "hub_attention")["counts"]["decide"] == 0
    read = estate.call(estate.worker, "hub_read", conversation=estate.cid)
    assert [r["id"] for r in read["requests"]] == [asked["id"]]
    assert read["messages"][-1]["reply_to"] == asked["message"]
    # Under the person's name: fixed words and their own note, nothing the asker wrote.
    assert read["messages"][-1]["author"] == estate.person.id
    assert read["messages"][-1]["text"] == (
        f"Toegestaan / Approved ({asked['id']})\n\nOnly the homepage"
    )


def test_leaving_takes_back_what_one_asked_and_holds_who_decides(estate: Estate) -> None:
    rid = estate.ask()["id"]
    assert "waits for you" in estate.refused(estate.person, "hub_leave", conversation=estate.cid)
    # Whoever asks keeps nobody in by naming them for the work.
    estate.call(estate.worker, "hub_leave", conversation=estate.cid)
    estate.call(estate.asker, "hub_leave", conversation=estate.cid)
    seen = estate.call(estate.person, "request_get", request=rid)["request"]
    assert (seen["status"], "left the conversation" in seen["closed_note"]) == ("withdrawn", True)
    assert estate.decide(rid).status_code == 409
    page = _browser(estate.core, estate.person.id)
    back = page.post(f"{API}/requests/{rid}/reopen", headers=ORIGIN)
    assert (back.status_code, "who asked this" in back.text) == (409, True), back.text
    estate.call(estate.person, "hub_leave", conversation=estate.cid)


def test_nothing_waits_for_who_left_just_now(core: Core, estate: Estate) -> None:
    """The conversation was read before they left, the message is written after it."""
    talks = Conversations(core.store, core.wakes)
    read = talks.visible(estate.asker, estate.cid)
    talks.leave(estate.worker, estate.cid)
    for more in ({"kind": "task", "assignee": "agent-b"}, {"mentions": ["agent-b"]}):
        with pytest.raises(ConversationError, match="left this conversation"):
            talks.post(estate.asker, read, "x", **more)
    talks.leave(estate.asker, estate.cid)
    with pytest.raises(NotFound):
        talks.post(estate.asker, read, "x")


def test_a_person_decides_also_when_who_asked_is_gone(core: Core, estate: Estate) -> None:
    """A request that was handed back can outlive the membership of the one who asked."""
    rid = estate.ask()["id"]
    Conversations(core.store, core.wakes).leave(estate.asker, estate.cid)
    answer = estate.decide(rid)
    assert answer.status_code == 200, answer.text
    assert estate.call(estate.worker, "hub_attention")["counts"]["mention"] == 1


def test_refuse_and_decide_once(estate: Estate) -> None:
    rid = estate.ask()["id"]
    assert estate.decide(rid, approve=False).json()["request"]["status"] == "refused"
    assert estate.decide(rid, approve=True).status_code == 409
    assert estate.state(rid) == "refused"


def test_only_the_person_in_a_strong_browser_session_decides(core: Core, estate: Estate) -> None:
    rid = estate.ask()["id"]
    url = f"{API}/requests/{rid}/decision"
    yes = {"approve": True}
    client = TestClient(create_app(core), base_url=MVD)
    # A bearer token never decides, also not the person's own, also not next to a session.
    for who in (estate.person, estate.asker, estate.worker, estate.other):
        bearer = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
        assert client.post(url, json=yes, headers=bearer).status_code == 403
    both = _browser(core, estate.person.id)
    own = {"Authorization": f"Bearer {core.identities.issue_token(estate.person.id, 't')[1]}"}
    assert both.post(url, json=yes, headers={**ORIGIN, **own}).status_code == 403
    # A session from a pasted token or link, another person, another site.
    weak = _browser(core, estate.person.id, strong=False).post(url, json=yes, headers=ORIGIN)
    assert weak.status_code == 403
    assert weak.json()["detail"]["code"] == "strong_sign_in"
    assert _browser(core, estate.other.id).post(url, json=yes, headers=ORIGIN).status_code == 404
    cross = _browser(core, estate.person.id).post(
        url, json=yes, headers={"Origin": "https://other.example.test"}
    )
    assert cross.status_code == 403
    assert client.post(url, json=yes, headers=ORIGIN).status_code == 401
    assert estate.state(rid) == "pending"
    # No tool decides.
    assert DECIDE not in {t.action for t in estate.tools.values()}
    assert "request_decide" not in estate.tools


def test_deciding_needs_the_grant(core: Core, estate: Estate) -> None:
    plain = core.identities.add("person-c", Kind.PERSON)
    for pattern in (READ, WRITE):
        core.permissions.grant(plain, by=estate.person, pattern=pattern)
    grant = core.permissions.grant(plain, by=estate.person, pattern=DECIDE)
    made = estate.call(estate.asker, "hub_start", title="Two", members=["person-c", "agent-b"])
    cid = made["conversation"]["id"]
    rid = estate.ask(conversation=cid, person="person-c")["id"]
    core.permissions.revoke(grant.id, by=estate.person)
    answer = _browser(core, plain.id).post(
        f"{API}/requests/{rid}/decision", json={"approve": True}, headers=ORIGIN
    )
    assert answer.status_code == 403
    assert estate.state(rid) == "pending"
    # And nobody is asked who could not answer.
    why = estate.refused(
        estate.asker,
        "request_create",
        conversation=cid,
        person="person-c",
        kind="work",
        summary="Another one",
        action="Something else",
    )
    assert "no right to decide" in why


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"person": "agent-b", "worker": None}, "decided by a person"),
        ({"person": "agent-c"}, "not an active member"),
        ({"worker": "agent-c"}, "not an active member"),
        ({"worker": "person-a"}, "neither asks nor does"),
        ({"kind": "anything"}, "kind is"),
        ({"days": 31}, "days is"),
        ({"days": 0}, "days is"),
        ({"days": True}, "days is"),
        ({"summary": "two\nlines"}, "one line"),
        ({"summary": "two\u2028lines"}, "one line"),
        ({"summary": "two\x85lines"}, "one line"),
        ({"summary": "live \u202eton od"}, "invisible"),
        ({"action": "live \u2067ton od"}, "invisible"),
        ({"summary": "live\u200b"}, "invisible"),
        ({"summary": "live\u200e"}, "invisible"),
        ({"action": "live\U000e0041\U000e0042"}, "invisible"),
        ({"action": "live\U000e0101"}, "invisible"),
        ({"action": "live\x9b"}, "invisible"),
        ({"action": "li\u00adve"}, "invisible"),
        ({"action": "li\u200dve"}, "invisible"),
        ({"action": "live\ufe0f\ufe0f"}, "invisible"),
        ({"action": "\U0001f469\u200d\u200d\U0001f4bb"}, "invisible"),
        ({"action": "10 \u05d0\u05d1 20"}, "invisible"),
        ({"action": "10 \u0627 20"}, "invisible"),
        ({"action": "live\u2800"}, "invisible"),
        ({"action": "a=\u200db"}, "invisible"),
        ({"action": "\u2764\u200dlive"}, "invisible"),
        ({"action": "1\ufe0f00"}, "invisible"),
        ({"action": "`\ufe0f"}, "invisible"),
        ({"action": "live\u3000nu"}, "invisible"),
        ({"action": "Post it." + "\n \n" * 9 + "Pay the bill."}, "gaps"),
        ({"action": "Post it." + " " * 200 + "Pay the bill."}, "gaps"),
        ({"action": "x" * 4001}, "longer"),
    ],
)
def test_what_cannot_be_asked(estate: Estate, change: dict[str, Any], why: str) -> None:
    args = {
        "conversation": estate.cid,
        "person": "person-a",
        "worker": "agent-b",
        "kind": "work",
        "summary": "A line",
        "action": "A thing",
        **change,
    }
    assert why in estate.refused(estate.asker, "request_create", **args)
    read = estate.call(estate.asker, "hub_read", conversation=estate.cid)
    assert read["messages"] == []


def test_a_person_does_not_ask_themselves(estate: Estate) -> None:
    why = estate.refused(
        estate.person,
        "request_create",
        conversation=estate.cid,
        person="person-a",
        worker="agent-b",
        kind="work",
        summary="A line",
        action="A thing",
    )
    assert "neither asks nor does" in why


def test_rights_and_membership_for_asking_and_reading(core: Core, estate: Estate) -> None:
    rid = estate.ask()["id"]
    assert "no such" in estate.refused(estate.outsider, "request_get", request=rid)
    assert estate.call(estate.outsider, "request_list")["requests"] == []
    args = {
        "conversation": estate.cid,
        "person": "person-a",
        "kind": "work",
        "summary": "A line",
        "action": "A thing",
    }
    assert "no such" in estate.refused(estate.outsider, "request_create", **args)
    reader = core.identities.add("agent-d", Kind.AGENT)
    for pattern in (READ, WRITE):
        core.permissions.grant(reader, by=estate.person, pattern=pattern)
    core.permissions.grant(estate.asker, by=estate.person, role="conversation-lead")
    estate.call(estate.asker, "hub_invite", conversation=estate.cid, participant="agent-d")
    assert ASK in estate.refused(reader, "request_create", **args)
    assert "request_create" not in {t.name for t in visible(core, reader, estate.tools)}
    # Members read along.
    assert estate.call(reader, "request_get", request=rid)["request"]["id"] == rid


def test_a_request_expires(core: Core, estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    import mvd.communication.requests as module

    rid = estate.ask(days=1)["id"]

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return datetime.now(UTC) + timedelta(days=1, seconds=1)

    browser = _browser(core, estate.person.id)
    monkeypatch.setattr(module, "datetime", Later)
    answer = browser.post(f"{API}/requests/{rid}/decision", json={"approve": True}, headers=ORIGIN)
    assert answer.status_code == 409
    assert estate.state(rid) == "expired"
    assert estate.call(estate.person, "hub_attention")["counts"]["decide"] == 0
    listed = estate.call(estate.asker, "request_list", status="expired")["requests"]
    assert [r["id"] for r in listed] == [rid]


def test_no_yes_for_an_agent_that_is_switched_off(core: Core, estate: Estate) -> None:
    rid = estate.ask()["id"]
    core.identities.set_active(estate.worker.id, False)
    assert estate.decide(rid).status_code == 409
    assert estate.decide(rid, approve=False).status_code == 200


def test_the_store_keeps_what_was_asked_and_answered(core: Core, estate: Estate) -> None:
    rid = estate.ask()["id"]
    for statement in (
        "UPDATE comm_request SET action = 'other' WHERE id = ?",
        "UPDATE comm_request SET worker = asker WHERE id = ?",
        "DELETE FROM comm_request WHERE id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(statement, (rid,))
    estate.decide(rid, approve=False)
    with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
        conn.execute("UPDATE comm_request SET status = 'approved' WHERE id = ?", (rid,))


def test_a_ping_with_a_link_and_an_audit_without_text(core: Core, estate: Estate) -> None:
    asked = estate.ask()
    with core.store.reading() as conn:
        rows = conn.execute("SELECT principal, sender, body, link FROM push_message").fetchall()
    assert [tuple(r) for r in rows] == [
        (
            estate.person.id,
            estate.asker.id,
            "agent-a: Put the new homepage live",
            f"#/reception?r={asked['id']}",
        )
    ]
    estate.decide(asked["id"], note="a private remark")
    log = estate.audit()
    assert ASK in log
    assert DECIDE in log
    assert asked["id"] in log
    for text in ("homepage", "build 12", "private remark"):
        assert text not in log


def test_the_answer_wakes_the_asker_and_the_worker(
    core: Core, estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = estate.ask()["id"]
    woken: list[str] = []
    monkeypatch.setattr(core.wakes, "wake", lambda ids, *_: woken.extend(ids))
    browser = _browser(core, estate.person.id)
    browser.post(f"{API}/requests/{rid}/decision", json={"approve": True}, headers=ORIGIN)
    assert {estate.asker.id, estate.worker.id} <= set(woken)


def test_a_note_with_an_at_sign_never_blocks_the_answer(estate: Estate) -> None:
    rid = estate.ask()["id"]
    assert estate.decide(rid, note="Ask @agent-c first").status_code == 200


def test_open_requests_per_asker_are_limited(core: Core, estate: Estate) -> None:
    with core.store.transaction() as conn:
        conn.execute("DROP TRIGGER comm_request_fixed")
    first = estate.ask()
    with core.store.transaction() as conn:
        for n in range(PENDING_LIMIT - 1):
            conn.execute(
                "INSERT INTO comm_message (id, conversation, author, kind, body, created_at)"
                " VALUES (?, ?, ?, 'question', 'x', '2026-01-01T00:00:00+00:00')",
                (f"m_{n:016x}", estate.cid, estate.asker.id),
            )
            conn.execute(
                "INSERT INTO comm_request (id, message, conversation, asker, worker, person,"
                " kind, summary, action, created_at, expires_at) VALUES"
                " (?, ?, ?, ?, ?, ?, 'work', 's', 'a', ?, ?)",
                (
                    f"rq_{n:016x}",
                    f"m_{n:016x}",
                    estate.cid,
                    estate.asker.id,
                    estate.worker.id,
                    estate.person.id,
                    first["created_at"],
                    first["expires_at"],
                ),
            )
    why = estate.refused(
        estate.asker,
        "request_create",
        conversation=estate.cid,
        person="person-a",
        kind="work",
        summary="One too many",
        action="A thing",
    )
    assert "open requests" in why


def test_nobody_is_asked_whose_answer_would_wait_for_an_approval(
    core: Core, estate: Estate
) -> None:
    strict = core.identities.add("person-c", Kind.PERSON)
    for pattern in (READ, WRITE):
        core.permissions.grant(strict, by=estate.person, pattern=pattern)
    core.permissions.grant(strict, by=estate.person, pattern=DECIDE, mode=Mode.APPROVE)
    made = estate.call(estate.asker, "hub_start", title="Two", members=["person-c"])
    why = estate.refused(
        estate.asker,
        "request_create",
        conversation=made["conversation"]["id"],
        person="person-c",
        kind="work",
        summary="A line",
        action="A thing",
    )
    assert "no right to decide" in why


def test_the_routes_ask_list_and_show(core: Core, estate: Estate) -> None:
    client = TestClient(create_app(core), base_url=MVD)

    def bearer(who: Principal) -> dict[str, str]:
        return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}

    body = {"person": "person-a", "kind": "work", "summary": "A line", "action": "A thing"}
    url = f"{API}/conversations/{estate.cid}/requests"
    made = client.post(url, json=body, headers=bearer(estate.asker))
    assert made.status_code == 201, made.text
    request = made.json()["request"]
    assert request["worker"] == estate.asker.id  # default: the asker does it itself
    assert client.post(url, json=body, headers=bearer(estate.outsider)).status_code == 404

    def listed(who: Principal, query: str = "") -> list[str]:
        answer = client.get(f"{API}/requests{query}", headers=bearer(who))
        assert answer.status_code == 200, answer.text
        return [r["id"] for r in answer.json()["requests"]]

    assert listed(estate.person, "?state=pending&for_me=true") == [request["id"]]
    assert listed(estate.asker) == [request["id"]]
    assert listed(estate.asker, "?for_me=true") == []
    assert listed(estate.outsider) == []
    assert client.get(f"{API}/requests?state=x", headers=bearer(estate.asker)).status_code == 400
    one = f"{API}/requests/{request['id']}"
    assert client.get(one, headers=bearer(estate.worker)).json()["request"] == request
    assert client.get(one, headers=bearer(estate.outsider)).status_code == 404


def test_the_reception_question_without_rights_is_not_a_refusal(core: Core, estate: Estate) -> None:
    nobody = core.identities.add("person-c", Kind.PERSON)
    before = estate.audit().count("denied")
    answer = _browser(core, nobody.id).get(f"{API}/requests?state=pending&for_me=true")
    assert answer.json() == {"requests": []}
    assert estate.audit().count("denied") == before


def test_a_link_session_and_a_standing_order_header_do_not_decide(
    core: Core, estate: Estate
) -> None:
    rid = estate.ask()["id"]
    url = f"{API}/requests/{rid}/decision"
    sid, _, _ = core.sessions.redeem_link(core.sessions.new_link(estate.person.id))
    browser = TestClient(create_app(core), base_url=MVD)
    browser.cookies.set(COOKIE, sid)
    assert browser.post(url, json={"approve": True}, headers=ORIGIN).status_code == 403
    agent = {
        "Authorization": f"Bearer {core.identities.issue_token(estate.asker.id, 't')[1]}",
        "MVD-For": "person-a",
    }
    client = TestClient(create_app(core), base_url=MVD)
    assert client.post(url, json={"approve": True}, headers=agent).status_code == 403
    assert estate.state(rid) == "pending"


def test_ordinary_text_with_accents_and_emoji_can_be_asked(estate: Estate) -> None:
    asked = estate.ask(
        summary="Zet één café-pagina live \u2764\ufe0f", action="Eén\n\t\U0001f469\u200d\U0001f4bb"
    )
    assert asked["status"] == "pending"


@pytest.mark.parametrize(
    "text",
    [
        "Klaar \u2764\ufe0e \u2122\ufe0f \u2194\ufe0f",
        "Stap 1\ufe0f\u20e3 en \u203c\ufe0f",
        "Vlag \U0001f1f3\U0001f1f1 en \U0001f3f3\ufe0f\u200d\U0001f308",
        "Hand \U0001f44d\U0001f3fd, vrouw \U0001f469\U0001f3fd\u200d\U0001f4bb",
        "Nieuw \U0001fae9 \u2139\ufe0f \u3030\ufe0f 10\u2009000",
        "Prijs \u20ac\u00a010, \u201eja\u201d \u2013 \u00b1 5 \u00b0C, e\u0301\u00e9n",
    ],
)
def test_ordinary_emoji_and_signs_can_be_asked(estate: Estate, text: str) -> None:
    assert estate.ask(summary=text, action=text)["status"] == "pending"
