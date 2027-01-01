"""Standing permission for requests (ADR 0019 part B): what a rule covers, what always asks,
the limit, pausing and ending, and handing back. Synthetic principals and texts only."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_requests import API, MVD, ORIGIN, Estate, _browser, core, estate

import mvd.ui
from mvd.app import create_app
from mvd.communication import Service, conversations
from mvd.communication.conversations import READ
from mvd.communication.requests import DECIDE
from mvd.core.context import Core
from mvd.core.identity import Kind, Restriction
from mvd.core.permissions import Mode
from mvd.core.push import PushError
from mvd.core.web import perform as web_perform

__all__ = ["core", "estate"]


TEXT = "Copy the newest build to the public site and leave the old one for a week."


def ask(estate: Estate, **more: Any) -> dict[str, Any]:
    return estate.ask(**{"action": TEXT, **more})


def approved(estate: Estate, **more: Any) -> bool:
    """Whether asking (again) is approved at once; else it waits, or is a repeat."""
    args = {
        "conversation": estate.cid,
        "person": "person-a",
        "worker": "agent-b",
        "kind": "publish",
        "summary": "Put the new homepage live",
        "action": TEXT,
        **more,
    }
    result = estate.raw(estate.asker, "request_create", **args)
    if result.is_error:
        assert "same" in result.content[0].text
        return False
    return bool(result.structured_content["request"]["status"] == "approved")


def give(estate: Estate, *, status: int = 200, **standing: Any) -> str:
    """The person approves a request and chooses not to be asked again."""
    rid = str(ask(estate)["id"])
    answer = _decide(estate, rid, standing)
    assert answer.status_code == status, answer.text
    return rid


def _decide(estate: Estate, rid: str, standing: dict[str, Any], approve: bool = True) -> Any:
    return _browser(estate.core, estate.person.id).post(
        f"{API}/requests/{rid}/decision",
        json={"approve": approve, "standing": standing},
        headers=ORIGIN,
    )


def rules(estate: Estate) -> list[dict[str, Any]]:
    page = _browser(estate.core, estate.person.id).get(f"{API}/request-rules")
    return list(page.json()["rules"])


def change(estate: Estate, what: str, *, strong: bool = True) -> Any:
    rule = rules(estate)[0]["id"]
    page = _browser(estate.core, estate.person.id, strong=strong)
    return page.post(f"{API}/request-rules/{rule}/{what}", headers=ORIGIN)


def _pings(core: Core) -> int:
    with core.store.reading() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM push_message").fetchone()[0])


def test_a_rule_approves_exactly_the_same_request(core: Core, estate: Estate) -> None:
    give(estate)
    (rule,) = rules(estate)
    assert (rule["asker_name"], rule["worker_name"], rule["kind"]) == (
        "agent-a",
        "agent-b",
        "publish",
    )
    assert (rule["conversation"], rule["per_day"], rule["used"]) == (estate.cid, 10, 0)
    before = _pings(core)
    asked = ask(estate)
    assert (asked["status"], asked["rule"]) == ("approved", rule["id"])
    assert estate.state(asked["id"]) == "approved"
    assert rules(estate)[0]["used"] == 1
    # The person has nothing to decide but hears of it, in their own name, so the asker's
    # limit on messages does not matter. The one who does the work is woken.
    assert _pings(core) == before + 1
    with core.store.reading() as conn:
        last = conn.execute(
            "SELECT sender, title FROM push_message ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    assert last[0] == estate.person.id
    assert "standing permission" in last[1]
    waiting = estate.call(estate.person, "hub_attention")["items"]
    assert not [i for i in waiting if i.get("ref") == asked["id"]]
    woken = estate.call(estate.worker, "hub_attention")["items"]
    assert any(estate.cid in str(i) for i in woken)
    assert f"rule={rule['id']}" in estate.audit()


@pytest.mark.parametrize(
    "other",
    [
        {"kind": "work"},
        {"kind": "on_name"},
        {"kind": "money"},
        {"worker": None},
        {"person": "person-b"},
        {"summary": "Put the new homepage live."},
        {"summary": "Pay the hosting bill"},
        {"action": TEXT + " Also pay the hosting bill."},
        {"action": TEXT.replace("a week", "a day")},
        {"action": TEXT.upper()},
        {"action": TEXT.replace(" ", "\n", 1)},
        {"action": TEXT.replace("a", "\u0430", 1)},
    ],
)
def test_anything_else_is_asked(
    estate: Estate, other: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the asker calls something else by the same kind: the text decides."""
    monkeypatch.setattr(conversations, "DUPLICATE_WINDOW", 0)  # that guard comes first else
    give(estate)
    made = estate.call(
        estate.asker, "hub_start", title="Blog", members=["person-a", "person-b", "agent-b"]
    )
    cid = made["conversation"]["id"]
    rid = str(ask(estate, conversation=cid)["id"])
    assert _decide(estate, rid, {}).status_code == 200
    other = {"conversation": cid, **other}
    args = {k: v for k, v in other.items() if v is not None}
    if "worker" in other:
        args["worker"] = "agent-a"
    asked = ask(estate, **args)
    assert (asked["status"], asked["rule"]) == ("pending", None)


def test_another_asker_is_asked(estate: Estate) -> None:
    give(estate)
    asked = estate.call(
        estate.worker,
        "request_create",
        conversation=estate.cid,
        person="person-a",
        kind="publish",
        summary="Put it live",
        action="Copy it.",
    )["request"]
    assert asked["status"] == "pending"


@pytest.mark.parametrize("kind", ["delete", "access", "money"])
def test_some_kinds_always_ask(core: Core, estate: Estate, kind: str) -> None:
    rid = ask(estate, kind=kind)["id"]
    assert _decide(estate, rid, {}).status_code == 400
    # Nothing was decided either, and the store refuses such a rule itself.
    assert estate.state(rid) == "pending"
    assert rules(estate) == []
    with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO comm_request_rule (id, person, asker, worker, kind, summary, action,"
            " conversation, per_day, request, created_at, ends_at) SELECT 'rr_1', person, asker,"
            " worker, kind, summary, action, conversation, 1, id,"
            " '2026', '2027' FROM comm_request WHERE id = ?",
            (rid,),
        )


def test_the_store_refuses_a_yes_by_a_rule_that_does_not_fit(core: Core, estate: Estate) -> None:
    rid = give(estate)
    rule = rules(estate)[0]["id"]
    message = ask(estate, kind="money", action="Pay the bill.")["message"]
    copy = (
        "INSERT INTO comm_request (id, message, conversation, asker, worker, person, kind,"
        " summary, action, created_at, expires_at, rule) SELECT 'rq_x', message || 'x',"
        " conversation, asker, worker, person, kind, summary, action, created_at, expires_at, ?"
        " FROM comm_request WHERE message = ?"
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="does not cover"),
        core.store.transaction() as conn,
    ):
        conn.execute(copy, (rule, message))
    for statement in (
        "UPDATE comm_request SET rule = NULL WHERE id = ?",
        "UPDATE comm_request SET returned_at = '2026' WHERE id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(statement, (rid,))
    for statement in (
        "UPDATE comm_request_rule SET kind = 'work' WHERE id = ?",
        "UPDATE comm_request_rule SET ends_at = '2999' WHERE id = ?",
        "DELETE FROM comm_request_rule WHERE id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(statement, (rule,))


def test_a_rule_holds_in_its_own_conversation_only(core: Core, estate: Estate) -> None:
    """Also one the asker starts later, where it could give the same words another meaning."""
    give(estate)
    other = estate.call(estate.asker, "hub_start", title="Blog", members=["person-a", "agent-b"])
    cid = other["conversation"]["id"]
    rid = ask(estate, conversation=cid)["id"]
    assert estate.state(rid) == "pending"
    assert _decide(estate, rid, {}).status_code == 200
    assert approved(estate, conversation=cid)
    assert approved(estate)
    assert {r["conversation"] for r in rules(estate)} == {estate.cid, cid}


def test_the_limit_and_the_end(core: Core, estate: Estate) -> None:
    give(estate, per_day=1, days=30)
    assert approved(estate)
    # Above the limit the person is asked, once.
    rid = ask(estate)["id"]
    assert estate.state(rid) == "pending"
    assert "waits" in estate.refused(
        estate.asker,
        "request_create",
        conversation=estate.cid,
        person="person-a",
        worker="agent-b",
        kind="publish",
        summary="Put the new homepage live",
        action=TEXT,
    )
    ends = datetime.fromisoformat(rules(estate)[0]["ends_at"])
    assert timedelta(days=29) < ends - datetime.now(UTC) <= timedelta(days=30)
    for bad in ({"per_day": 0}, {"per_day": 101}, {"days": 366}, {"days": 0}, {"days": True}):
        assert _decide(estate, rid, bad).status_code == 422


def test_a_rule_that_is_over_does_nothing(core: Core, estate: Estate) -> None:
    give(estate)
    with core.store.transaction() as conn:
        conn.execute("DROP TRIGGER comm_request_rule_fixed")
        conn.execute("UPDATE comm_request_rule SET ends_at = '2026-01-01T00:00:00.000000+00:00'")
    assert not approved(estate)
    assert rules(estate) == []


def test_pausing_going_on_and_ending(estate: Estate) -> None:
    give(estate)
    earlier = ask(estate)["id"]
    # Stopping works from any session of the person, going on only after a strong sign-in.
    assert change(estate, "pause", strong=False).status_code == 200
    assert not approved(estate)
    refused = change(estate, "resume", strong=False)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    assert not approved(estate)
    assert change(estate, "resume").status_code == 200
    assert approved(estate)
    rule = rules(estate)[0]["id"]
    assert change(estate, "end", strong=False).status_code == 200
    assert not approved(estate)
    assert rules(estate) == []
    page = _browser(estate.core, estate.person.id)
    again = page.post(f"{API}/request-rules/{rule}/resume", headers=ORIGIN)
    assert again.status_code == 409
    # What was approved before stays approved.
    assert estate.state(earlier) == "approved"


def test_only_the_person_has_the_rule(estate: Estate) -> None:
    give(estate)
    rule = rules(estate)[0]["id"]
    other = _browser(estate.core, estate.other.id)
    assert other.get(f"{API}/request-rules").json()["rules"] == []
    for what in ("pause", "resume", "end"):
        answer = other.post(f"{API}/request-rules/{rule}/{what}", headers=ORIGIN)
        assert answer.status_code == 404
    assert other.post(f"{API}/request-rules/{rule}/widen", headers=ORIGIN).status_code == 422


def test_a_rule_needs_a_strong_sign_in_and_a_yes(estate: Estate) -> None:
    rid = ask(estate)["id"]
    weak = _browser(estate.core, estate.person.id, strong=False).post(
        f"{API}/requests/{rid}/decision",
        json={"approve": True, "standing": {}},
        headers=ORIGIN,
    )
    assert weak.status_code == 403
    assert _decide(estate, rid, {}, approve=False).status_code == 400
    assert estate.state(rid) == "pending"
    assert rules(estate) == []


def test_a_rule_does_not_stand_in_for_a_right_to_decide(core: Core, estate: Estate) -> None:
    decider = core.identities.add("person-d", Kind.PERSON)
    core.permissions.grant(decider, by=estate.person, role="conversation-member")
    made = estate.call(estate.asker, "hub_start", title="Shop", members=["person-d", "agent-b"])
    cid = made["conversation"]["id"]
    rid = ask(estate, person="person-d", conversation=cid)["id"]
    page = _browser(core, decider.id)
    given = page.post(
        f"{API}/requests/{rid}/decision", json={"approve": True, "standing": {}}, headers=ORIGIN
    )
    assert given.status_code == 200, given.text
    assert approved(estate, person="person-d", conversation=cid)
    args = {
        "conversation": cid,
        "person": "person-d",
        "worker": "agent-b",
        "kind": "publish",
        "summary": "Put the price list live",
        "action": "Copy it.",
    }
    core.permissions.grant(decider, by=estate.person, pattern=DECIDE, mode=Mode.APPROVE)
    assert "no right" in estate.refused(estate.asker, "request_create", **args)
    # The person still stops it, without the right.
    assert page.get(f"{API}/request-rules").json()["rules"]


def test_nothing_goes_back_after_its_end(core: Core, estate: Estate) -> None:
    give(estate)
    rid = ask(estate)["id"]
    with core.store.transaction() as conn:
        conn.execute("DROP TRIGGER comm_request_fixed")
        conn.execute("UPDATE comm_request SET expires_at = '2026-01-01' WHERE id = ?", (rid,))
    assert "ended" in estate.refused(estate.worker, "request_return", request=rid, reason="late")
    assert estate.state(rid) == "approved"


def test_a_narrowed_token_does_not_see_or_stop_a_rule(core: Core, estate: Estate) -> None:
    give(estate)
    rule = rules(estate)[0]["id"]
    token = core.identities.issue_token(
        estate.person.id, "small", restriction=Restriction((READ,))
    )[1]
    client = TestClient(create_app(core), base_url=MVD)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"{API}/request-rules", headers=headers).json()["rules"] == []
    ended = client.post(f"{API}/request-rules/{rule}/end", headers=headers)
    assert ended.status_code == 404
    assert len(rules(estate)) == 1


def test_the_worker_hands_a_request_back(core: Core, estate: Estate) -> None:
    give(estate)
    before = _pings(core)
    rid = ask(estate)["id"]
    hidden = estate.refused(estate.worker, "request_return", request=rid, reason="ok\u202eko")
    assert "invisible" in hidden
    # Only the one who does the work, once, and only what a rule approved.
    estate.refused(estate.asker, "request_return", request=rid, reason="no")
    back = estate.call(
        estate.worker, "request_return", request=rid, reason="This also buys a domain."
    )["request"]
    assert back["status"] == "pending"
    assert back["returned_at"]
    assert _pings(core) == before + 2
    waiting = estate.call(estate.person, "hub_attention")["items"]
    assert [i for i in waiting if i.get("ref") == rid]
    assert back["returned_note"] == "This also buys a domain."
    estate.refused(estate.worker, "request_return", request=rid, reason="again")
    # The asker cannot simply ask again: the rule waits for the person.
    assert rules(estate)[0]["paused_at"]
    assert not approved(estate)
    assert estate.decide(rid, approve=False).status_code == 200
    assert estate.state(rid) == "refused"
    plain = ask(estate, kind="money", action="Pay the bill.")["id"]
    estate.refused(estate.worker, "request_return", request=plain, reason="no")


def test_handing_back_works_when_the_person_left(core: Core, estate: Estate) -> None:
    """The work stops and the permission waits, though nobody there can decide on it now."""
    give(estate)
    rid = ask(estate)["id"]
    estate.call(estate.person, "hub_leave", conversation=estate.cid)
    before = _pings(core)
    back = estate.call(estate.worker, "request_return", request=rid, reason="This is about money.")
    assert _pings(core) == before
    assert back["request"]["status"] == "pending"
    assert rules(estate)[0]["paused_at"]


def test_the_person_does_not_decide_what_a_rule_approved(core: Core, estate: Estate) -> None:
    give(estate)
    rid = ask(estate)["id"]
    assert estate.decide(rid, approve=False).status_code == 409
    with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
        conn.execute(
            "UPDATE comm_request SET status = 'refused', decided_at = '2026' WHERE id = ?", (rid,)
        )


def test_a_new_rule_takes_the_place_of_the_old(estate: Estate) -> None:
    give(estate, per_day=1)
    ask(estate)
    rid = ask(estate)["id"]
    assert _decide(estate, rid, {"per_day": 5}).status_code == 200
    assert [r["per_day"] for r in rules(estate)] == [5]
    assert approved(estate)


def test_handing_back_also_pauses_a_newer_rule_and_other_kinds(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conversations, "DUPLICATE_WINDOW", 0)  # the same words, another kind
    give(estate, per_day=1)
    first = ask(estate)["id"]
    newer = str(ask(estate)["id"])
    assert _decide(estate, newer, {}).status_code == 200
    work = str(ask(estate, kind="work")["id"])
    assert _decide(estate, work, {}).status_code == 200
    estate.call(estate.worker, "request_return", request=first, reason="This is about money.")
    assert [bool(r["paused_at"]) for r in rules(estate)] == [True, True]
    assert not approved(estate)
    assert not approved(estate, kind="work")


def _unseen(estate: Estate) -> list[tuple[str, int]]:
    page = _browser(estate.core, estate.person.id).get(f"{API}/request-rules")
    return [(r["kind"], r["uses"]) for r in page.json()["unseen"]]


def test_a_use_cannot_be_buried(core: Core, estate: Estate) -> None:
    """A busy rule uses up the hourly messages; the other use still shows until it is seen."""
    give(estate, per_day=100)
    other = {"kind": "on_name", "action": "Send the weekly mail to all readers."}
    assert _decide(estate, str(ask(estate, **other)["id"]), {}).status_code == 200
    before = _pings(core)
    for _ in range(12):
        assert approved(estate)
    # A busy rule is told once an hour, so it leaves the other its message.
    told = _pings(core)
    assert before < told <= before + 2  # two when the clock strikes during this test
    assert approved(estate, **other)
    assert _pings(core) == told + 1
    assert sorted(_unseen(estate)) == [("on_name", 1), ("publish", 12)]


def test_a_handed_back_use_stays_in_view(core: Core, estate: Estate) -> None:
    """The work may be done already. The one who hands back cannot keep the message quiet."""
    give(estate)
    rid = ask(estate)["id"]
    for n in range(12):  # the worker's own hourly limit is gone
        with contextlib.suppress(PushError):
            core.push.send(estate.worker, estate.person, f"m{n}", "text", "#/")
    before = _pings(core)
    estate.call(estate.worker, "request_return", request=rid, reason="This also costs money.")
    assert _pings(core) == before + 1
    assert _unseen(estate) == [("publish", 1)]


def test_a_use_is_told_in_every_clock_hour(core: Core, estate: Estate) -> None:
    """Uses just under an hour apart are told too."""
    give(estate)
    requests = Service(core, functools.partial(web_perform, core)).requests
    use = requests.get(str(ask(estate)["id"]))
    top = datetime.fromisoformat(use.created_at).replace(minute=0, second=0, microsecond=0)
    for after, told in ((60, False), (59, True)):
        moment = top + timedelta(minutes=after, seconds=59)
        later = dataclasses.replace(use, id="rq_later", created_at=moment.isoformat())
        assert requests.recent(later) is told


def test_seen_is_said_by_the_person_only(core: Core, estate: Estate) -> None:
    give(estate)
    last = ask(estate)["created_at"]
    url = f"{API}/request-rules/seen"
    weak = _browser(core, estate.person.id, strong=False)
    assert weak.post(url, json={"upto": last}, headers=ORIGIN).status_code == 403
    assert _unseen(estate) == [("publish", 1)]
    page = _browser(core, estate.person.id)
    assert page.post(url, json={"upto": "soon"}, headers=ORIGIN).status_code == 400
    assert page.post(url, json={"upto": last}, headers=ORIGIN).status_code == 200
    assert _unseen(estate) == []
    # A later use shows again, also when someone said "seen" for a moment far ahead.
    far = {"upto": "2999-01-01T00:00:00+00:00"}
    assert page.post(url, json=far, headers=ORIGIN).status_code == 200
    ask(estate)
    assert _unseen(estate) == [("publish", 1)]
    # Going back does not count.
    old = {"upto": "2020-01-01T00:00:00+00:00"}
    assert page.post(url, json=old, headers=ORIGIN).status_code == 200
    assert _unseen(estate) == [("publish", 1)]


def test_a_rule_needs_a_fresh_sign_in(core: Core, estate: Estate) -> None:
    rid = str(ask(estate)["id"])
    page = _browser(core, estate.person.id)
    old = (datetime.now(UTC) - timedelta(minutes=16)).isoformat(timespec="seconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = ?", (old,))
    url = f"{API}/requests/{rid}/decision"
    refused = page.post(url, json={"approve": True, "standing": {}}, headers=ORIGIN)
    assert refused.status_code == 403
    # A plain yes stays one tap.
    assert page.post(url, json={"approve": True}, headers=ORIGIN).status_code == 200


def test_the_store_refuses_another_text_under_a_rule(core: Core, estate: Estate) -> None:
    give(estate)
    rule = rules(estate)[0]["id"]
    asked = ask(estate, action="Pay the hosting bill.")["id"]
    with (
        pytest.raises(sqlite3.IntegrityError, match="does not cover"),
        core.store.transaction() as conn,
    ):
        conn.execute(
            "INSERT INTO comm_request (id, message, conversation, asker, worker, person, kind,"
            " summary, action, created_at, expires_at, rule) SELECT 'rq_x', message || 'x',"
            " conversation, asker, worker, person, kind, summary, action, created_at,"
            " expires_at, ? FROM comm_request WHERE id = ?",
            (rule, asked),
        )


def test_the_store_keeps_one_rule_per_request(core: Core, estate: Estate) -> None:
    rid = give(estate)
    with (
        pytest.raises(sqlite3.IntegrityError, match="one rule"),
        core.store.transaction() as conn,
    ):
        conn.execute(
            "INSERT INTO comm_request_rule (id, person, asker, worker, kind, summary, action,"
            " conversation, per_day, request, created_at, ends_at) SELECT 'rr_1', person, asker,"
            " worker, kind, summary, action, conversation, 1, id,"
            " '2026', '2027' FROM comm_request WHERE id = ?",
            (rid,),
        )


@pytest.mark.parametrize(
    "extra",
    [
        {"reason": "The old page also goes away for good."},
        {"source": "https://chat.example.test/thread/1"},
    ],
)
def test_a_reason_or_a_source_always_asks(estate: Estate, extra: dict[str, str]) -> None:
    """The person never read those words when they gave the rule."""
    give(estate)
    asked = ask(estate, **extra)
    assert (asked["status"], asked["rule"]) == ("pending", None)
    # Once more would only put the same question on the list twice.
    assert not approved(estate, **extra)
    # Another reason or link is another question.
    [(kind, words)] = extra.items()
    assert ask(estate, **{kind: f"{words}2"})["status"] == "pending"
    # The plain request goes on as before.
    assert approved(estate)


def test_a_rule_does_not_lift_the_limits_for_what_still_asks(core: Core, estate: Estate) -> None:
    """Filing and closing in turn stays within what anybody may write in a minute."""
    give(estate)
    args = {
        "conversation": estate.cid,
        "person": "person-a",
        "worker": "agent-b",
        "kind": "publish",
        "summary": "Put the new homepage live",
        "action": TEXT,
    }
    for n in range(conversations.PER_MINUTE):
        made = estate.raw(estate.asker, "request_create", **args, reason=f"Build {n} is ready.")
        if made.is_error:
            break
        rid = made.structured_content["request"]["id"]
        estate.call(estate.asker, "request_close", request=rid, outcome="withdrawn", note="Later.")
    assert "messages this minute" in str(made.content)
    # What the rule approves has the limit of the rule itself.
    assert approved(estate)


@pytest.mark.parametrize(
    "extra", [{"reason": "The tests are green."}, {"source": "https://chat.example.test/thread/1"}]
)
def test_no_rule_comes_from_a_request_with_a_reason_or_a_source(
    estate: Estate, extra: dict[str, str]
) -> None:
    rid = str(ask(estate, **extra)["id"])
    answer = _decide(estate, rid, {})
    assert answer.status_code == 400, answer.text
    assert answer.json()["detail"]["code"] == "old_page"  # a page of now does not offer it
    assert rules(estate) == []
    assert estate.state(rid) == "pending"
    page = _browser(estate.core, estate.person.id)
    plain_yes = page.post(f"{API}/requests/{rid}/decision", json={"approve": True}, headers=ORIGIN)
    assert plain_yes.status_code == 200
    assert estate.state(rid) == "approved"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_card_offers_a_rule_only_where_it_would_hold(tmp_path: Path) -> None:
    static = Path(mvd.ui.__file__).parent / "static"
    card = (static / "requests.js").read_text(encoding="utf-8")
    # The two imports of the page, without a browser.
    card = re.sub(r"^import .*$", "", card, flags=re.MULTILINE)
    module = tmp_path / "requests.mjs"
    module.write_text(
        "const esc = String, formatDateTime = String;"
        "const window = { addEventListener() {} }, document = window;\n" + card,
        encoding="utf-8",
    )
    base = {"id": "rq_1", "person": "p", "status": "pending", "kind": "work", "summary": "s"}
    cards = [
        base,
        base | {"kind": "money"},
        base | {"reason": "why"},
        base | {"source": "https://chat.example.test/thread/1"},
    ]
    script = (
        f"import {{ requestCard }} from {json.dumps(module.as_uri())};"
        "const ctx = { t: (key) => key, icons: new Map() };"
        f"console.log(JSON.stringify({json.dumps(cards)}.map((r) =>"
        " requestCard(ctx, r, { me: 'p' })).map((html) =>"
        " [html.includes('data-standing'), html.includes('data-approve')])));"
    )
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [[True, True], [False, True], [False, True], [False, True]]


@pytest.mark.parametrize("upto", ["0001-01-01T00:00:00+23:00", "0001-01-01T00:00:00+00:01"])
def test_seen_refuses_a_moment_before_the_calendar(estate: Estate, upto: str) -> None:
    page = _browser(estate.core, estate.person.id)
    answer = page.post(f"{API}/request-rules/seen", json={"upto": upto}, headers=ORIGIN)
    assert answer.status_code == 400
    # At the other end it is only "later than now".
    late = {"upto": "9999-12-31T23:59:59-23:00"}
    assert page.post(f"{API}/request-rules/seen", json=late, headers=ORIGIN).status_code == 200
