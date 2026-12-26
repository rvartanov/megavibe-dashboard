"""Questions with options (ADR 0025): asking, answering, taking back, putting back, what was
just handled, and that no answer to a question reads as a yes. Synthetic texts only."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from test_requests import API, ORIGIN, Estate, _browser, core, estate

from mvd.communication.requests import DECIDE
from mvd.core import heartbeat
from mvd.core.language import set_language

__all__ = ["core", "estate"]  # the fixtures

OPTIONS = [
    {"label": "Tonight", "effect": "Two minutes without the site."},
    {"label": "Wait for the weekend"},
]
SOURCE = "https://chat.example.test/thread/1"


def _question(estate: Estate, **more: Any) -> dict[str, Any]:
    return estate.ask(options=OPTIONS, recommended=0, reason="The tests are green.", **more)


def _post(estate: Estate, path: str, body: dict[str, Any] | None = None, **how: Any) -> Any:
    browser = _browser(estate.core, estate.person.id, **how)
    return browser.post(f"{API}/requests/{path}", json=body, headers=ORIGIN)


def _get(estate: Estate, path: str) -> list[dict[str, Any]]:
    answer = _browser(estate.core, estate.person.id).get(f"{API}/{path}")
    assert answer.status_code == 200, answer.text
    return list(answer.json()["requests"])


def test_an_option_is_answered_never_approved(estate: Estate) -> None:
    asked = _question(estate)
    assert (asked["status"], asked["recommended"], asked["choice"]) == ("pending", 0, None)
    assert asked["options"][1] == {"label": "Wait for the weekend", "effect": ""}
    done = _post(estate, f"{asked['id']}/decision", {"choice": 1, "note": "Saturday"})
    assert done.status_code == 200, done.text
    seen = estate.call(estate.asker, "request_get", request=asked["id"])["request"]
    assert (seen["status"], seen["choice"], seen["note"]) == ("answered", 1, "Saturday")
    assert estate.call(estate.asker, "request_list", status="approved")["requests"] == []
    assert _post(estate, f"{asked['id']}/decision", {"choice": 0}).status_code == 409


def test_the_answer_wakes_with_fixed_words_only(estate: Estate) -> None:
    asked = _question(estate)
    _post(estate, f"{asked['id']}/decision", {"choice": 0})
    last = estate.call(estate.asker, "hub_read", conversation=estate.cid)["messages"][-1]
    assert last["author"] == estate.person.id
    assert asked["id"] in last["text"]
    assert "1" in last["text"]
    assert "Tonight" not in last["text"]  # what the asker wrote never stands under their name


def test_own_words_answer_a_question(estate: Estate) -> None:
    asked = _question(estate)
    assert _post(estate, f"{asked['id']}/decision", {"note": "  "}).status_code == 400
    done = _post(estate, f"{asked['id']}/decision", {"note": "Ask me tomorrow"})
    assert done.status_code == 200, done.text
    answer = done.json()["request"]
    assert (answer["status"], answer["choice"]) == ("answered", None)


@pytest.mark.parametrize(
    "body", [{"approve": True}, {"approve": False}, {"choice": 2}, {"choice": 3}]
)
def test_an_answer_that_does_not_fit_a_question(estate: Estate, body: dict[str, Any]) -> None:
    asked = _question(estate)
    assert _post(estate, f"{asked['id']}/decision", body).status_code == 400
    assert estate.state(asked["id"]) == "pending"


def test_a_page_from_before_an_update_is_told_so(estate: Estate) -> None:
    asked = _question(estate)
    browser = _browser(estate.core, estate.person.id)

    def told(language: str) -> str:
        headers = {**ORIGIN, "Accept-Language": language}
        url = f"{API}/requests/{asked['id']}/decision"
        detail = browser.post(url, json={"approve": True}, headers=headers).json()["detail"]
        assert detail["code"] == "old_page"
        return str(detail["message"])

    assert "Open the page again" in told("en-GB,en")
    assert "Open de pagina opnieuw" in told("nl-NL,nl;q=0.9")
    set_language(estate.core.store, estate.person, "en")  # the language of their pages
    assert "Open the page again" in told("nl-NL")


def test_the_asker_does_not_get_its_question_back(estate: Estate) -> None:
    args = {"conversation": estate.cid, "person": "person-a", "kind": "work"}
    args |= {"summary": "Which day?", "action": "Restart it."}
    made = estate.call(estate.asker, "request_create", **args, options=OPTIONS)["request"]
    assert set(made) == {"id", "status", "expires_at"}
    assert made["status"] == "pending"


def test_a_plain_request_takes_no_option(estate: Estate) -> None:
    asked = estate.ask()
    assert _post(estate, f"{asked['id']}/decision", {"choice": 0}).status_code == 400
    assert _post(estate, f"{asked['id']}/decision", {"note": "hm"}).status_code == 400
    assert estate.state(asked["id"]) == "pending"


@pytest.mark.parametrize(
    "fields",
    [
        {"options": OPTIONS[:1]},
        {"options": OPTIONS * 3},
        {"options": [OPTIONS[0], OPTIONS[0]]},
        {"options": [{"label": "a\nb"}, {"label": "c"}]},
        {"options": [{"label": "a\u202eb"}, {"label": "c"}]},
        {"options": OPTIONS, "recommended": 2},
        {"recommended": 0},
        {"reason": "a\u200bb"},
        {"source": "http://chat.example.test/"},
        {"source": "javascript:alert(1)"},
        {"source": "https://name:word@example.test/"},
        {"source": "https://example.test/ x"},
        {"source": "https://%zz/"},
        {"source": "https://exa<mple.test/"},
        {"source": "https://[::1]/"},
        {"answer_at_source": True},
    ],
)
def test_a_question_that_is_refused(estate: Estate, fields: dict[str, Any]) -> None:
    args = {
        "conversation": estate.cid,
        "person": "person-a",
        "kind": "work",
        "summary": "Which day?",
        "action": "Put it live.",
    }
    estate.refused(estate.asker, "request_create", **args, **fields)
    assert _get(estate, "requests?for_me=true") == []


def test_a_question_answered_at_its_source_is_not_answered_here(estate: Estate) -> None:
    asked = _question(estate, source=SOURCE, answer_at_source=True)
    assert _post(estate, f"{asked['id']}/decision", {"choice": 0}).status_code == 409
    with (
        pytest.raises(sqlite3.IntegrityError, match="answered where it was asked"),
        estate.core.store.transaction() as conn,
    ):
        conn.execute("UPDATE comm_request SET status = 'approved', decided_at = 'x'")


def test_only_the_asker_takes_it_back_and_that_is_no_yes(estate: Estate) -> None:
    asked = _question(estate, source=SOURCE)
    close = {"request": asked["id"], "outcome": "elsewhere", "note": "Said tonight in the chat"}
    estate.refused(estate.worker, "request_close", **close)
    closed = estate.call(estate.asker, "request_close", **close)["request"]
    assert (closed["status"], closed["decided_at"], closed["choice"]) == ("elsewhere", None, None)
    assert _get(estate, "requests?state=pending&for_me=true") == []
    # It is not an unread mention either.
    assert estate.call(estate.person, "hub_attention")["total"] == 0
    assert _post(estate, f"{asked['id']}/decision", {"choice": 0}).status_code == 409
    [handled] = _get(estate, "requests/handled")
    assert (handled["id"], handled["closed_note"]) == (asked["id"], "Said tonight in the chat")


def test_only_the_person_puts_it_back(estate: Estate) -> None:
    asked = _question(estate)
    path = f"{asked['id']}/reopen"
    assert _post(estate, path).status_code == 409  # nothing to put back
    estate.call(
        estate.asker, "request_close", request=asked["id"], outcome="withdrawn", note="Not needed"
    )
    assert _post(estate, path, strong=False).status_code == 403
    other = _browser(estate.core, estate.other.id)
    assert other.post(f"{API}/requests/{path}", headers=ORIGIN).status_code == 404
    assert _post(estate, path).status_code == 200
    assert estate.state(asked["id"]) == "pending"
    assert _get(estate, "requests/handled") == []
    assert _post(estate, f"{asked['id']}/decision", {"choice": 0}).status_code == 200


def test_the_person_sees_whether_the_answer_was_read(estate: Estate) -> None:
    asked = _question(estate)
    _post(estate, f"{asked['id']}/decision", {"choice": 0})
    [handled] = _get(estate, "requests/handled")
    assert (handled["status"], handled["fetched_at"]) == ("answered", None)
    estate.call(estate.worker, "request_get", request=asked["id"])
    [handled] = _get(estate, "requests/handled")
    assert handled["fetched_at"]


def test_expired_shows_as_handled_for_a_day(estate: Estate) -> None:
    asked = _question(estate)
    with estate.core.store.transaction() as conn:
        conn.execute("DROP TRIGGER comm_request_fixed")
        conn.execute("UPDATE comm_request SET expires_at = '2026-01-01T00:00:00+00:00'")
    assert _get(estate, "requests/handled") == []
    with estate.core.store.transaction() as conn:
        conn.execute(
            "UPDATE comm_request SET expires_at = strftime('%Y-%m-%dT%H:%M:%f000+00:00',"
            " 'now', '-1 hour')"
        )
    [handled] = _get(estate, "requests/handled")
    assert (handled["id"], handled["status"]) == (asked["id"], "expired")


def test_a_question_never_gets_a_standing_permission(estate: Estate) -> None:
    asked = _question(estate, kind="work")
    body = {"choice": 0, "standing": {"days": 30, "per_day": 5}}
    assert _post(estate, f"{asked['id']}/decision", body).status_code == 400
    plain = estate.ask(kind="work")
    standing = {"approve": True, "standing": {"days": 30, "per_day": 5}}
    assert _post(estate, f"{plain['id']}/decision", standing).status_code == 200
    # The same words as a question ask the person all the same.
    _post(estate, f"{asked['id']}/decision", {"choice": 0})
    again = _question(estate, kind="work", summary=plain["summary"], action=plain["action"])
    assert again["status"] == "pending"


def test_what_was_asked_and_answered_stays(estate: Estate) -> None:
    asked = _question(estate)
    for change in ("options = NULL", "source = 'https://example.test/'", "choice = 0"):
        with pytest.raises(sqlite3.IntegrityError), estate.core.store.transaction() as conn:
            conn.execute(f"UPDATE comm_request SET {change} WHERE id = ?", (asked["id"],))


def test_the_audit_log_has_the_choice_and_no_text(estate: Estate) -> None:
    asked = _question(estate)
    _post(estate, f"{asked['id']}/decision", {"choice": 1, "note": "Saturday"})
    log = estate.audit()
    assert f"request={asked['id']} choice=1 note=8" in log
    assert DECIDE in log
    assert "Saturday" not in log
    assert "weekend" not in log


def test_one_call_gives_the_new_answers_once(estate: Estate) -> None:
    first = _question(estate, source=SOURCE)
    second = _question(estate, summary="Which album?")
    open_one = _question(estate, summary="Which disk?")
    _post(estate, f"{first['id']}/decision", {"choice": 1, "note": "Saturday"})
    _post(estate, f"{second['id']}/decision", {"note": "The oldest"})
    got = estate.call(estate.worker, "request_answers")["answers"]
    assert got[0] == {
        "request": first["id"],
        "summary": first["summary"],
        "status": "answered",
        "chosen": "Wait for the weekend",
        "note": "Saturday",
        "source": SOURCE,
        "by": "person-a",
        "kind": first["kind"],
    }
    assert (got[1]["request"], got[1]["note"], "chosen" in got[1]) == (
        second["id"],
        "The oldest",
        False,
    )
    assert open_one["id"] not in str(got)
    assert estate.call(estate.worker, "request_answers")["answers"] == []
    # The asker reads them too: one of the two reading does not take them from the other.
    assert len(estate.call(estate.asker, "request_answers")["answers"]) == 2
    assert estate.call(estate.asker, "request_answers")["answers"] == []


def test_a_page_that_follows_by_itself_is_no_visit(estate: Estate) -> None:
    browser = _browser(estate.core, estate.person.id)
    old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()

    def seen(headers: dict[str, str]) -> bool:
        with estate.core.store.transaction() as conn:
            conn.execute("UPDATE principal SET last_seen_at = ?", (old,))
            conn.execute("UPDATE web_session SET last_seen_at = ?", (old,))
        assert browser.get("/api/core/changed", headers=headers).status_code == 200
        with estate.core.store.reading() as conn:
            row = conn.execute(
                "SELECT p.last_seen_at <> ?1, w.last_seen_at <> ?1 FROM principal p"
                " JOIN web_session w ON w.principal = p.id WHERE p.id = ?2",
                (old, estate.person.id),
            ).fetchone()
        assert row[0] == row[1]  # the session and the person alike
        return bool(row[0])

    assert not seen({"MVD-Background": "1"})
    assert seen({})


def test_the_mark_changes_with_what_changed(estate: Estate) -> None:
    browser = _browser(estate.core, estate.person.id)
    quiet = {"MVD-Background": "1"}

    def mark() -> str:
        return str(browser.get("/api/core/changed", headers=quiet).json()["mark"])

    before = mark()
    assert mark() == before
    estate.core.identities.seen(estate.worker.id)
    estate.core.wakes.seen(estate.worker.id)
    heartbeat.beat(estate.core.store, "a-job")
    assert mark() == before
    _question(estate)
    assert mark() != before


def test_the_page_hears_which_release_runs(estate: Estate) -> None:
    browser = _browser(estate.core, estate.person.id)
    release = browser.get("/api/core/changed").json()["release"]
    assert f"/static/v-{release}/app.js" in browser.get("/").text


def test_an_agent_is_called_only_for_what_it_did_not_read(estate: Estate) -> None:
    wakes = estate.core.wakes
    for who in (estate.asker, estate.worker):
        wakes.set_webhook(who.id, "https://agent.example.test/wake", estate.person)
    asked = _question(estate)
    now = datetime.now(UTC) + timedelta(minutes=10)
    called: list[str] = []

    def send(_url: str, _headers: Any, body: bytes) -> None:
        called.append(str(json.loads(body)["entity"]))

    wakes.deliver_due(send, now=now)
    called.clear()
    _post(estate, f"{asked['id']}/decision", {"choice": 0})
    estate.call(estate.asker, "request_answers")
    wakes.deliver_due(send, now=now + timedelta(minutes=10))
    assert called == [estate.worker.id]
