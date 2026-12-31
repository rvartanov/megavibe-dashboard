"""Silent machines and expiring certificates become cases (ADR 0009 step 1). Synthetic data."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.cli import main
from mvd.concierge.cases import Cases
from mvd.core.context import Core
from mvd.core.ends import End
from mvd.core.identity import Kind
from mvd.system.machines import Machines
from mvd.system.watch import watch

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    client = TestClient(create_app(core))
    who = core.identities.add("op", Kind.PERSON)
    for grant in ({"role": "system-operator"}, {"pattern": "system.machine.manage"}):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    op = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    made = client.post("/api/system/machines", json={"name": "server-a"}, headers=op)
    enrol = {"machine": "server-a", "code": made.json()["code"], "version": "0.1"}
    assert client.post("/api/system/agent/enrol", json=enrol).status_code == 200
    yield core, client
    core.store.close()


def seen(
    core: Core,
    ago: timedelta,
    certificates: list[dict[str, object]] | None = None,
    sites: Iterable[str] = (),
) -> None:
    caddy = {"sites": [{"host": host} for host in sites]}
    report = json.dumps({"version": "0.1", "certificates": certificates or [], "caddy": caddy})
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE system_machine SET last_seen = ?, report = ? WHERE name = 'server-a'",
            ((NOW - ago).isoformat(timespec="seconds"), report),
        )


def open_cases(core: Core) -> dict[tuple[str, str], int]:
    return {(c.kind, c.subject): c.entries for c in Cases(core.store).all(open_only=True)}


def test_a_silent_machine_opens_one_case_until_it_reports_again(
    world: tuple[Core, TestClient],
) -> None:
    core, _ = world
    seen(core, timedelta(minutes=5))
    assert watch(core, NOW)["silent"] == 0
    assert open_cases(core) == {}
    seen(core, timedelta(minutes=20))
    watch(core, NOW)
    watch(core, NOW + timedelta(minutes=5))  # the same state again adds nothing
    assert open_cases(core) == {("system.silent", "machine:server-a"): 1}
    seen(core, timedelta(minutes=1))
    watch(core, NOW)
    assert open_cases(core) == {}


def test_a_machine_that_may_be_away_is_only_silent_after_its_days(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    who = core.identities.add("manager", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="system.machine.manage")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="system.machine.read")
    head = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    away = "/api/system/machines/server-a/away"
    assert client.get("/api/system/machines", headers=head).json()[0]["away_days"] == 0
    assert client.put(away, json={"days": 7}, headers=head).json() == {"away_days": 7}
    assert client.get("/api/system/machines", headers=head).json()[0]["away_days"] == 7
    seen(core, timedelta(days=6))
    assert watch(core, NOW)["silent"] == 0
    assert open_cases(core) == {}
    seen(core, timedelta(days=8))
    assert watch(core, NOW)["silent"] == 1
    # More days do not say that it is back; a report does.
    assert client.put(away, json={"days": 30}, headers=head).status_code == 200
    assert watch(core, NOW)["silent"] == 0
    assert ("system.silent", "machine:server-a") in open_cases(core)
    seen(core, timedelta(minutes=1))
    watch(core, NOW)
    assert open_cases(core) == {}
    for wrong in (-1, 366, "7", True):
        assert client.put(away, json={"days": wrong}, headers=head).status_code == 422
    missing = "/api/system/machines/server-z/away"
    assert client.put(missing, json={"days": 1}, headers=head).status_code in (404, 409)
    reader = core.identities.add("reader", Kind.PERSON)
    core.permissions.grant(reader, by=who, bootstrap=True, pattern="system.machine.read")
    other = strong_headers(core, core.identities.issue_token(reader.id, "t")[1])
    assert client.put(away, json={"days": 0}, headers=other).status_code == 403


def test_a_certificate_close_to_expiry_opens_a_case_until_a_newer_one_is_seen(
    world: tuple[Core, TestClient],
) -> None:
    core, _ = world
    soon: dict[str, object] = {
        "host": "app.example.test",
        # An agent writes its own offset; the case gets UTC.
        "not_after": (NOW + timedelta(days=10))
        .astimezone(timezone(timedelta(hours=2)))
        .isoformat(),
    }
    later: dict[str, object] = {
        "host": "app.example.test",
        "not_after": (NOW + timedelta(days=80)).isoformat(),
    }
    unknown: dict[str, object] = {"host": "other.example.test", "not_after": None}
    seen(core, timedelta(minutes=1), [soon, unknown])
    assert watch(core, NOW)["expiring"] == 1
    case = next(c for c in Cases(core.store).all(open_only=True))
    assert (case.kind, case.subject) == ("system.certificate", "host:app.example.test@server-a")
    assert case.last is not None
    assert case.last.body["data"] == {
        "machine": "server-a",
        "not_after": (NOW + timedelta(days=10)).isoformat(),
        "days": 10,
    }
    watch(core, NOW + timedelta(days=1))  # a day later: one more signal, nine days left
    assert open_cases(core)[("system.certificate", "host:app.example.test@server-a")] == 2
    seen(core, timedelta(minutes=1), [later, unknown])
    watch(core, NOW)
    assert open_cases(core) == {}  # renewed, and the machine reports again


@pytest.mark.parametrize(
    ("lifetime", "left", "expiring"),
    [
        (timedelta(hours=12), timedelta(hours=11), 0),
        (timedelta(hours=12), timedelta(hours=4), 0),
        (timedelta(hours=12), timedelta(hours=1), 1),
        (timedelta(hours=12), timedelta(hours=-1), 1),
        (timedelta(days=90), timedelta(days=13), 1),
        (None, timedelta(hours=11), 1),  # an older agent does not send the start
    ],
)
def test_a_reported_certificate_is_judged_by_its_own_lifetime(
    world: tuple[Core, TestClient], lifetime: timedelta | None, left: timedelta, expiring: int
) -> None:
    core, _ = world
    cert: dict[str, object] = {
        "host": "app.example.test",
        "not_after": (NOW + left).isoformat(),
        "not_before": None if lifetime is None else (NOW + left - lifetime).isoformat(),
    }
    seen(core, timedelta(minutes=1), [cert])
    assert watch(core, NOW)["expiring"] == expiring
    assert len(open_cases(core)) == expiring


def test_an_expiry_missed_while_the_machine_was_silent_still_opens_a_case(
    world: tuple[Core, TestClient],
) -> None:
    """Nobody saw the last hours of a short certificate; the agent then reports it expired."""
    core, _ = world
    start = NOW - timedelta(hours=14)
    cert: dict[str, object] = {
        "host": "app.example.test",
        "not_before": start.isoformat(),
        "not_after": (start + timedelta(hours=12)).isoformat(),
        "verified": True,
    }
    seen(core, timedelta(hours=9), [cert])
    watch(core, NOW - timedelta(hours=9))
    assert open_cases(core) == {}
    seen(core, timedelta(minutes=1), [{**cert, "verified": False}])
    assert watch(core, NOW)["expiring"] == 1
    case = ("system.certificate", "host:app.example.test@server-a")
    assert case in open_cases(core)
    fresh = {"not_before": NOW.isoformat(), "not_after": (NOW + timedelta(hours=12)).isoformat()}
    seen(core, timedelta(minutes=1), [{**cert, **fresh, "verified": False}])
    watch(core, NOW)  # renewed by an authority this machine does not trust: expiry is over
    assert case not in open_cases(core)


def test_cases_of_a_name_or_a_machine_that_is_gone_close(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    ends = (NOW + timedelta(days=5)).isoformat()
    old: dict[str, object] = {"host": "old.example.test", "not_after": ends}
    kept: dict[str, object] = {"host": "app.example.test", "not_after": ends}
    seen(core, timedelta(minutes=1), [old, kept])
    watch(core, NOW)
    about = {("system.certificate", f"host:{h}.example.test@server-a") for h in ("old", "app")}
    assert set(open_cases(core)) == about
    seen(core, timedelta(minutes=1))  # nothing read: that says nothing about the names
    watch(core, NOW)
    assert set(open_cases(core)) == about
    many = [f"s{n}.example.test" for n in range(500)]
    seen(core, timedelta(minutes=1), [kept], many)  # as many as an agent sends: maybe not all
    watch(core, NOW)
    assert set(open_cases(core)) == about
    seen(core, timedelta(minutes=1), [{**kept, "issuer": "x" * 70_000}])  # maybe shortened
    watch(core, NOW)
    assert set(open_cases(core)) == about
    seen(core, timedelta(minutes=1), [kept], ["*.example.test"])  # still served, by the wildcard
    watch(core, NOW)
    assert set(open_cases(core)) == about
    unread: dict[str, object] = {"host": "app.example.test", "not_after": None}
    seen(core, timedelta(minutes=20), [unread])
    core.events.publish("system.inventory.new", "x", {"machine": "server-a", "count": 1})
    core.events.publish("system.orders.differ", "x", {"machine": "server-a", "unknown": 1})
    watch(core, NOW)
    app = ("system.certificate", "host:app.example.test@server-a")
    left = {(f"system.{kind}", "machine:server-a") for kind in ("silent", "inventory")}
    differ = ("system.orders_differ", "machine:server-a")
    assert set(open_cases(core)) == {app, differ, *left}
    Machines(core).remove("server-a")
    watch(core, NOW)
    assert set(open_cases(core)) == {differ}  # somebody has to judge that one


def test_the_command_line_watches(world: tuple[Core, TestClient], tmp_path: Path) -> None:
    core, _ = world
    core.store.close()
    assert main(["system", "watch", "--data", str(tmp_path / "data")]) == 0


def test_one_machines_renewal_does_not_hide_anothers_expiry(world: tuple[Core, TestClient]) -> None:
    core, client = world
    who = core.identities.add("op2", Kind.PERSON)
    for grant in ({"role": "system-operator"}, {"pattern": "system.machine.manage"}):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    op = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    made = client.post("/api/system/machines", json={"name": "server-b"}, headers=op)
    enrol = {"machine": "server-b", "code": made.json()["code"], "version": "0.1"}
    assert client.post("/api/system/agent/enrol", json=enrol).status_code == 200
    soon: dict[str, object] = {
        "host": "app.example.test",
        "not_after": (NOW + timedelta(days=3)).isoformat(),
    }
    later = {"host": "app.example.test", "not_after": (NOW + timedelta(days=80)).isoformat()}
    seen(core, timedelta(minutes=1), [soon])
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE system_machine SET last_seen = ?, report = ? WHERE name = 'server-b'",
            (NOW.isoformat(), json.dumps({"version": "0.1", "certificates": [later]})),
        )
    watch(core, NOW)
    assert open_cases(core) == {("system.certificate", "host:app.example.test@server-a"): 1}


def test_a_long_host_name_still_opens_its_case(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    host = ".".join(["a" * 60] * 4) + ".test"
    seen(core, timedelta(minutes=1), [{"host": host, "not_after": NOW.isoformat()}])
    watch(core, NOW)
    assert ("system.certificate", f"host:{host}@server-a") in open_cases(core)


def test_an_agent_token_close_to_its_end_opens_a_case_until_renewed(
    world: tuple[Core, TestClient],
) -> None:
    core, _ = world
    seen(core, timedelta(minutes=1))
    agent = core.identities.add("agent-a", Kind.AGENT)
    token_id, _ = core.identities.issue_token(agent.id, "t", 30)
    real_now = datetime.now(UTC) + timedelta(days=25)
    watch(core, now=real_now)
    assert ("core.ending", "agent:agent-a") in open_cases(core)
    # An end further away (as after an extension) clears the case.
    core.identities.set_token_end(token_id, End(days=60))
    watch(core, now=real_now)
    assert ("core.ending", "agent:agent-a") not in open_cases(core)


def test_a_token_case_closes_when_the_agent_is_blocked_or_its_token_revoked(
    world: tuple[Core, TestClient],
) -> None:
    core, _ = world
    seen(core, timedelta(minutes=1))
    real_now = datetime.now(UTC) + timedelta(days=25)
    blocked = core.identities.add("agent-a", Kind.AGENT)
    core.identities.issue_token(blocked.id, "t", 30)
    revoked = core.identities.add("agent-b", Kind.AGENT)
    token_id, _ = core.identities.issue_token(revoked.id, "t", 30)
    watch(core, now=real_now)
    assert {("core.ending", "agent:agent-a"), ("core.ending", "agent:agent-b")} <= set(
        open_cases(core)
    )
    core.identities.set_active(blocked.id, False)
    core.identities.revoke_token(token_id)
    watch(core, now=real_now)
    assert ("core.ending", "agent:agent-a") not in open_cases(core)
    assert ("core.ending", "agent:agent-b") not in open_cases(core)


def test_the_key_of_a_machine_has_a_case_of_its_own(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    machine = core.identities.by_name("machine.server-a")
    assert machine is not None
    for info in core.identities.tokens(machine.id):
        core.identities.revoke_token(str(info["id"]))
    core.identities.issue_token(machine.id, "t", 5)
    watch(core)
    assert ("core.token", "agent:machine.server-a") in open_cases(core)
    assert ("core.ending", "agent:machine.server-a") not in open_cases(core)
    core.identities.issue_token(machine.id, "t2", 60)
    watch(core)
    assert ("core.token", "agent:machine.server-a") not in open_cases(core)


def test_a_round_tells_which_machines_are_paused_and_which_have_nothing_new(
    world: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, _ = world

    def state(reason: str | None, error: str | None, applied: int | None = None) -> None:
        with core.store.transaction() as conn:
            conn.execute(
                "UPDATE system_machine SET paused_reason = ?, apply_error = ?,"
                " applied_revision = ?",
                (reason, error, applied),
            )

    seen(core, timedelta(minutes=1))
    # The machine failed and MVD stopped before anybody was told.
    state("revision 7 failed", "caddy_rejected")
    watch(core, NOW)
    watch(core, NOW)
    paused = ("system.apply", "machine:server-a")
    assert open_cases(core) == {paused: 1}
    (case,) = Cases(core.store).all(open_only=True)
    said = Cases(core.store).entries(case.id)[-1].body["data"]
    assert said == {"revision": 7, "code": "caddy_rejected"}
    news = {"machine": "server-a", "kind": "service", "name": "x", "count": 1}
    core.events.publish("system.inventory.new", "agent:server-a", news)
    # Resumed, and marked as expected: both unheard.
    state(None, "caddy_rejected")
    watch(core, NOW)
    assert len(open_cases(core)) == 2  # a signal this young may still be under way
    monkeypatch.setattr("mvd.concierge.cases.UNDER_WAY", timedelta(seconds=-5))
    watch(core, NOW)
    assert open_cases(core) == {}
    state("revision 8 failed", "caddy_rejected")
    watch(core, NOW)
    # A late success of an older revision: the machine is still paused.
    state("revision 8 failed", None, 7)
    watch(core, NOW)
    assert open_cases(core) == {paused: 1}
    # A repair of the machine itself.
    state("revision 8 failed", None, 9)
    watch(core, NOW)
    assert open_cases(core) == {}
    # The failure was missed and only then an older revision came through: why is not known.
    state("revision 10 failed", None, 9)
    watch(core, NOW)
    watch(core, NOW)
    assert open_cases(core) == {paused: 1}


def test_the_first_revision_can_fail_too(world: tuple[Core, TestClient]) -> None:
    core, _ = world
    seen(core, timedelta(minutes=1))
    with core.store.transaction() as conn:
        conn.execute(
            "UPDATE system_machine SET paused_reason = 'revision 0 failed',"
            " apply_error = 'managed_foreign'"
        )
    watch(core, NOW)
    assert open_cases(core) == {("system.apply", "machine:server-a"): 1}
