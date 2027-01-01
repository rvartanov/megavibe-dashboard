"""Cases the Concierge watches (ADR 0009 step 1). Synthetic data only."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

import mvd.ui
from mvd.app import build_core, create_app
from mvd.concierge import attention_items
from mvd.concierge.cases import ACTOR, MAX_OPEN, Cases, subject_name
from mvd.core.context import Core
from mvd.core.identity import Kind

SYSTEM = "/api/system"
CASES = "/api/concierge/cases"
NODE = shutil.which("node")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core))
    core.store.close()


def person(core: Core, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(f"p-{len(core.identities.all())}", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def watcher(core: Core) -> dict[str, str]:
    return person(core, {"pattern": "concierge.case.*"})


def incident(core: Core, check: str = "web-a", opened: bool = True, **more: Any) -> None:
    if opened:
        data = {
            "incident": 7,
            "check": check,
            "system": "site",
            "severity": "critical",
            "status": "down",
            "summary": {"en": "No answer", "nl": "Geen antwoord"},
        }
        core.events.publish("monitoring.incident.opened", "operator:cli", data | more)
    else:
        data = {"incident": 7, "check": check, "how": "recovered"}
        core.events.publish("monitoring.incident.closed", "operator:cli", data)


def test_an_incident_opens_one_case_and_its_recovery_closes_it(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    incident(core)
    incident(core, status="still down")
    found = client.get(CASES, headers=watcher(core)).json()["cases"]
    assert len(found) == 1
    case = found[0]
    assert case["kind"] == "monitoring.incident"
    assert case["incident"] == 7  # the page of the problem
    assert case["subject"] == "check:web-a"
    assert case["title"] == "Check down: web-a"
    assert case["entries"] == 2
    assert case["last"]["text"] == {"en": "No answer", "nl": "Geen antwoord"}
    incident(core, opened=False)
    assert client.get(CASES, headers=watcher(core)).json()["cases"] == []
    closed = client.get(f"{CASES}/{case['id']}", headers=watcher(core)).json()
    assert closed["case"]["closed_by"] == ACTOR
    assert [e["source"] for e in closed["entries"]] == ["signal", "signal", "clear"]
    assert closed["entries"][-1]["data"] == {"how": "recovered"}
    # A new incident later is a new case.
    incident(core)
    again = client.get(CASES, headers=watcher(core)).json()["cases"]
    assert len(again) == 1
    assert again[0]["id"] != case["id"]


def test_only_short_plain_values_of_an_event_are_kept(world: tuple[Core, TestClient]) -> None:
    core, client = world
    incident(core, status={"nested": "no"}, summary="not two languages")
    case = client.get(CASES, headers=watcher(core)).json()["cases"][0]
    assert "status" not in case["last"]["data"]
    assert "text" not in case["last"]


def test_reading_and_closing_need_their_actions(world: tuple[Core, TestClient]) -> None:
    core, client = world
    incident(core)
    plain = person(core, {"pattern": "concierge.chat.ask"})
    assert client.get(CASES, headers=plain).status_code == 403
    reader = person(core, {"pattern": "concierge.case.read"})
    case_id = client.get(CASES, headers=reader).json()["cases"][0]["id"]
    refused = client.post(f"{CASES}/{case_id}/close", json={"note": "seen"}, headers=reader)
    assert refused.status_code == 403
    who = watcher(core)
    done = client.post(f"{CASES}/{case_id}/close", json={"note": "Known, fixed"}, headers=who)
    assert done.status_code == 200, done.text
    assert done.json()["case"]["closed"] is True
    again = client.post(f"{CASES}/{case_id}/close", json={"note": "again"}, headers=who)
    assert again.status_code == 409
    missing = client.post(f"{CASES}/cs_{'0' * 16}/close", json={"note": "x"}, headers=who)
    assert missing.status_code == 404
    assert client.get(f"{CASES}/not-a-case", headers=who).status_code == 404
    entries = client.get(f"{CASES}/{case_id}", headers=who).json()["entries"]
    assert entries[-1]["source"] == "note"
    assert entries[-1]["note"] == "Known, fixed"
    # The note text stays out of the audit log; only its length is there.
    audited = [e.target for e in core.audit.entries() if e.action == "concierge.case.close"]
    assert any("note len=12" in t for t in audited)
    assert not any("Known" in t for t in audited)


def test_a_failed_route_apply_opens_a_case_and_resuming_closes_it(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    op = person(core, {"role": "system-operator"}, {"pattern": "system.machine.manage"})
    made = client.post(f"{SYSTEM}/machines", json={"name": "server-a"}, headers=op)
    enrol = {"machine": "server-a", "code": made.json()["code"], "version": "0.1"}
    token = client.post(f"{SYSTEM}/agent/enrol", json=enrol).json()["token"]
    agent = {"Authorization": f"Bearer {token}"}
    route = {"domain": "app.example.test", "path": "/", "port": 8080, "access": "local_https"}
    body = {"action": "save_route", "route": route, "revision": 0}
    seen = client.post(f"{SYSTEM}/machines/server-a/routes/preview", json=body, headers=op)
    plan = {**body, "plan_id": seen.json()["plan_id"]}
    assert client.post(f"{SYSTEM}/machines/server-a/routes/apply", json=plan, headers=op).is_success
    failed = {"revision": 1, "ok": False, "code": "caddy_invalid"}
    assert client.post(f"{SYSTEM}/agent/applied", json=failed, headers=agent).is_success
    case = client.get(CASES, headers=watcher(core)).json()["cases"][0]
    assert (case["kind"], case["subject"]) == ("system.apply", "machine:server-a")
    assert case["last"]["data"] == {"revision": 1, "code": "caddy_invalid"}
    # A late answer for the same revision changes nothing and adds no signal.
    assert client.post(f"{SYSTEM}/agent/applied", json=failed, headers=agent).is_success
    assert client.get(CASES, headers=watcher(core)).json()["cases"][0]["entries"] == 1
    resumed = client.post(f"{SYSTEM}/machines/server-a/routes/resume", headers=op)
    assert resumed.status_code == 200, resumed.text
    assert client.get(CASES, headers=watcher(core)).json()["cases"] == []


def test_past_the_limit_new_kinds_go_into_one_overflow_case(
    world: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, _ = world
    monkeypatch.setattr("mvd.concierge.cases.MAX_OPEN", 2)
    cases = Cases(core.store)
    for name in ("a", "b", "c", "d"):
        cases.signal("monitoring.incident", f"check:{name}", key="case.signal.incident_opened")
    open_cases = cases.all(open_only=True)
    assert sorted(c.subject for c in open_cases) == ["check:a", "check:b", "estate:all"]
    overflow = next(c for c in open_cases if c.subject == "estate:all")
    assert overflow.entries == 2
    assert overflow.to_json()["title"] == "Too many signals"
    assert overflow.last is not None
    assert overflow.last.body["text"] == {
        "en": "More than 200 open cases; also: Check down: d.",
        "nl": "Meer dan 200 open zaken; ook: Controle faalt: d.",
    }
    assert MAX_OPEN == 200


def test_a_late_success_for_an_older_revision_does_not_clear_a_newer_failure(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    failed = {"machine": "server-a", "revision": 2, "code": "caddy_invalid"}
    core.events.publish("system.routes.apply_failed", "machine:server-a", failed)
    late = {"machine": "server-a", "revision": 1}
    core.events.publish("system.routes.applied", "machine:server-a", late)
    assert len(client.get(CASES, headers=watcher(core)).json()["cases"]) == 1
    current = {"machine": "server-a", "revision": 2}
    core.events.publish("system.routes.applied", "machine:server-a", current)
    assert client.get(CASES, headers=watcher(core)).json()["cases"] == []


def test_someone_who_only_manages_cases_finds_the_page(world: tuple[Core, TestClient]) -> None:
    core, client = world
    menu = client.get("/api/core/nav", headers=watcher(core)).json()
    paths = [i["path"] for d in menu if d["domain"] == "concierge" for i in d["items"]]
    assert paths == ["/concierge"]


def test_the_concierge_works_cases_through_mcp(world: tuple[Core, TestClient]) -> None:
    from mvd.core.mcp import run_tool, tools_of

    core, client = world
    incident(core)
    keeper = core.identities.add("keeper", Kind.PERSON)
    core.permissions.grant(keeper, by=keeper, bootstrap=True, role="concierge-keeper")
    tools = tools_of(core)

    def run(name: str, args: dict[str, Any]) -> Any:
        result = run_tool(core, keeper, tools[name], args)
        assert not result.is_error, result.content
        return result.structured_content

    case_id = run("concierge_cases", {})["cases"][0]["id"]
    note = run("concierge_case_note", {"case": case_id, "note": "Looked at the check; propose X"})
    assert note["entry"]["note"] == "Looked at the check; propose X"
    entries = run("concierge_case", {"case": case_id})["entries"]
    assert [e["source"] for e in entries] == ["signal", "note"]
    run("concierge_case_close", {"case": case_id, "note": "Handled"})
    assert run("concierge_cases", {})["cases"] == []
    assert len(run("concierge_cases", {"include_closed": True})["cases"]) == 1
    late = run_tool(core, keeper, tools["concierge_case_note"], {"case": case_id, "note": "x"})
    assert late.is_error
    # The web route for notes answers the same way.
    shut = client.post(f"{CASES}/{case_id}/notes", json={"note": "x"}, headers=watcher(core))
    assert shut.status_code == 409


def test_a_closed_case_opens_again(world: tuple[Core, TestClient]) -> None:
    core, client = world
    incident(core)
    who = watcher(core)
    [case] = client.get(CASES, headers=who).json()["cases"]
    path = f"{CASES}/{case['id']}"
    early = client.post(f"{path}/reopen", json={"note": "not closed"}, headers=who)
    assert (early.status_code, early.json()["detail"]) == (409, "case open")
    client.post(f"{path}/close", json={"note": "Handled"}, headers=who)
    reader = person(core, {"pattern": "concierge.case.read"})
    refused = client.post(f"{path}/reopen", json={"note": "x"}, headers=reader)
    assert refused.status_code == 403
    back = client.post(f"{path}/reopen", json={"note": "It is still there"}, headers=who)
    assert back.status_code == 200, back.text
    assert (back.json()["case"]["closed"], back.json()["case"]["closed_by"]) == (False, None)
    assert back.json()["case"]["last"]["note"] == "It is still there"
    # Not next to a newer case about the same.
    client.post(f"{path}/close", json={"note": "Handled"}, headers=who)
    incident(core)
    twice = client.post(f"{path}/reopen", json={"note": "x"}, headers=who)
    assert (twice.status_code, twice.json()["detail"]) == (409, "case newer")
    assert client.post(f"{CASES}/cs_{'0' * 16}/reopen", json={"note": "x"}, headers=who).is_error


def test_a_note_through_the_web_needs_its_action(world: tuple[Core, TestClient]) -> None:
    core, client = world
    incident(core)
    reader = person(core, {"pattern": "concierge.case.read"})
    case_id = client.get(CASES, headers=reader).json()["cases"][0]["id"]
    refused = client.post(f"{CASES}/{case_id}/notes", json={"note": "x"}, headers=reader)
    assert refused.status_code == 403
    made = client.post(f"{CASES}/{case_id}/notes", json={"note": "seen"}, headers=watcher(core))
    assert made.status_code == 201, made.text


SUBJECTS = {
    "check:web-a": "web-a",
    "machine:server-a": "server-a",
    "agent:agent-a": "agent-a",
    "host:app.example.test@server-a": "app.example.test (server-a)",
    "register:contracts.example.ends": "contracts / example / ends",
    "estate:all": "",
}


def test_what_a_case_is_about_reads_as_a_name() -> None:
    assert {s: subject_name(s) for s in SUBJECTS} == SUBJECTS


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_and_the_server_say_the_same(tmp_path: Path) -> None:
    source = (Path(mvd.ui.__file__).parent / "static" / "cases.js").read_text(encoding="utf-8")
    found = re.search(r"export function subjectName.*?^}", source, re.S | re.M)
    assert found is not None
    page = tmp_path / "subject.mjs"
    page.write_text(
        f"const agentShown = (name) => name;\n{found[0]}\n"
        f"console.log(JSON.stringify({json.dumps(list(SUBJECTS))}.map(subjectName)));",
        encoding="utf-8",
    )
    done = subprocess.run(
        [str(NODE), str(page)], capture_output=True, text=True, timeout=30, check=True
    )
    assert json.loads(done.stdout) == list(SUBJECTS.values())


def test_a_title_has_the_display_name_of_an_agent(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.identities.set_display_name(agent.id, "Helper")
    core.events.publish("core.token.ending", "operator:cli", {"agent": "agent-a", "days": 3})
    reader = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(reader, by=reader, bootstrap=True, pattern="concierge.case.read")
    assert [i["title"] for i in attention_items(core, reader)] == [
        "Agent token runs out soon: Helper"
    ]


MOMENT = "2026-02-01T00:00:00+00:00"


@pytest.mark.parametrize(
    ("event", "data", "ends"),
    [
        ("core.token.ending", {"agent": "agent-a", "ends_at": MOMENT, "days": 3}, MOMENT),
        (
            "system.certificate.expiring",
            {"machine": "srv-a", "host": "a.example.test", "not_after": MOMENT, "days": 3},
            MOMENT,
        ),
        (
            "docs.date.due",
            {"register": "lab", "key": "a", "field": "until", "day": "2026-02-01", "within": 7},
            "2026-02-01",
        ),
        (
            "core.access.ending",
            {"kind": "agent", "who": "agent-a", "what": "token", "day": "01-02-2026"},
            "2026-02-01",
        ),
    ],
)
def test_a_case_says_when_what_it_is_about_ends_also_after_a_note(
    world: tuple[Core, TestClient], event: str, data: dict[str, Any], ends: str
) -> None:
    core, client = world
    headers = watcher(core)
    core.events.publish(event, "operator:cli", data)
    (case,) = client.get(CASES, headers=headers).json()["cases"]
    assert case["ends_at"] == ends
    noted = client.post(f"{CASES}/{case['id']}/notes", json={"note": "On it"}, headers=headers)
    assert noted.status_code == 201, noted.text
    assert client.get(CASES, headers=headers).json()["cases"][0]["ends_at"] == ends


# -- what was missed (the process stopped, the database was busy) -------------------------


def later(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cases are no longer under way."""
    monkeypatch.setattr("mvd.concierge.cases.UNDER_WAY", timedelta(seconds=-5))


def open_cases(core: Core) -> dict[str, str]:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT kind, subject FROM concierge_case WHERE closed_at IS NULL")
        return {str(kind): str(subject) for kind, subject in rows}


def checked(core: Core, *problems: tuple[int, str]) -> None:
    listed = [{"incident": n, "check": c, "opened_at": "2026-01-01"} for n, c in problems]
    core.events.publish(
        "monitoring.incidents.checked",
        "operator:cli",
        {"open": listed, "checks": [c for _, c in problems]},
    )


def test_a_problem_that_began_or_ended_unheard_is_put_right(
    world: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    checked(core, (3, "web-b"))
    assert open_cases(core) == {"monitoring.incident": "check:web-b"}
    checked(core)
    assert open_cases(core) == {"monitoring.incident": "check:web-b"}  # too young to judge
    later(monkeypatch)
    checked(core)
    assert open_cases(core) == {}
    # Closed by hand while the problem goes on: not opened again.
    checked(core, (4, "web-c"))
    who = watcher(core)
    (case,) = client.get(CASES, headers=who).json()["cases"]
    url = f"{CASES}/{case['id']}"
    assert client.post(f"{url}/close", json={"note": "Known"}, headers=who).status_code == 200
    checked(core, (4, "web-c"))
    assert open_cases(core) == {}
    # Opened again by hand: not closed by a round.
    assert client.post(f"{url}/reopen", json={"note": "Not yet"}, headers=who).status_code == 200
    checked(core)
    assert open_cases(core) == {"monitoring.incident": "check:web-c"}


def machines_now(core: Core, **more: Any) -> None:
    route = {"machine": "server-a", "paused": False, "revision": 3, "code": None}
    data = {"machines": ["server-a"], "hosts": {}, "routes": [route | more]}
    data |= {"inventory": ["server-a"], "errors": ["server-a"]}
    core.events.publish("system.machines.checked", "operator:cli", data)


def test_what_a_machine_said_unheard_is_put_right(
    world: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    machines_now(core, paused=True, code="caddy_rejected")
    machines_now(core, paused=True, code="caddy_rejected")
    who = watcher(core)
    (case,) = client.get(CASES, headers=who).json()["cases"]
    assert (case["kind"], case["entries"]) == ("system.apply", 1)
    for topic in ("inventory", "errors"):
        news = {"machine": "server-a", "kind": "port", "name": "x", "count": 1}
        core.events.publish(f"system.{topic}.new", "agent:server-a", news)
    machines_now(core)
    assert len(open_cases(core)) == 3
    later(monkeypatch)
    machines_now(core)
    assert open_cases(core) == {}


def test_a_certificate_for_a_name_in_other_letters_gets_a_case(
    world: tuple[Core, TestClient],
) -> None:
    core, _ = world
    data = {"host": "b\u00fccher.example.test", "machine": "server-a", "days": 3}
    core.events.publish("system.certificate.expiring", "operator:cli", data)
    subject = "host:xn--bcher-kva.example.test@server-a"
    assert open_cases(core) == {"system.certificate": subject}
    seen = {"machines": ["server-a"], "hosts": {"server-a": ["b\u00fccher.example.test"]}}
    core.events.publish("system.machines.checked", "operator:cli", seen)
    assert open_cases(core) == {"system.certificate": subject}
    core.events.publish("system.certificate.renewed", "operator:cli", data)
    assert open_cases(core) == {}


def test_what_does_not_fit_any_more_is_told_once(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    for number in range(MAX_OPEN):
        incident(core, f"web-{number}")
    missed = [(1000 + n, f"late-{n}") for n in range(3)]
    for _ in range(3):
        checked(core, *missed)
    full = next(c for c in Cases(core.store).all(open_only=True) if c.kind == "concierge.overflow")
    assert full.entries == 3
    # Another problem of the same check is news.
    checked(core, (2000, "late-0"))
    full = next(c for c in Cases(core.store).all(open_only=True) if c.kind == "concierge.overflow")
    assert full.entries == 4


def test_two_names_that_look_the_same_in_dns_stay_two(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    sharp = {"host": "stra\u00dfe.example", "machine": "server-a", "days": 3}
    core.events.publish("system.certificate.expiring", "operator:cli", sharp)
    plain = {"host": "strasse.example", "machine": "server-a"}
    core.events.publish("system.certificate.renewed", "operator:cli", plain)
    assert open_cases(core) == {"system.certificate": "host:xn--strae-oqa.example@server-a"}
