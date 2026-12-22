"""Leaving a pause without a restart: the recheck, removing Tailscale routes while paused for a
mismatch, and abandoning an unfinished change. Caddy and Tailscale are fakes; synthetic data
only."""

from __future__ import annotations

import fcntl
import os
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fake_tailscale import HOST, TailscaleStub, entry
from fastapi.testclient import TestClient
from test_system_api import FakeRuntime, operator, person
from test_system_recovery import PRIVATE_PORT, other_mapping, private_route, settings_for

from mvd import cli
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.storage import Schema, Store
from mvd.system import model
from mvd.system.errors import RuntimeFailure, StateError, SystemProblem
from mvd.system.model import Change, State
from mvd.system.service import Service
from mvd.system.store import SCHEMA, Ledger

ROUTE_ID = "c" * 32
LOCAL_ID = "b" * 32


def local_route() -> model.Route:
    return model.parse_route(
        {"domain": "app.example.test", "port": 8080, "access": "local_http", "path": "/app"},
        LOCAL_ID,
    )


@dataclass
class World:
    core: Core
    stub: TailscaleStub
    runtime: FakeRuntime
    client: TestClient

    @property
    def ledger(self) -> Ledger:
        return Ledger(self.core.store)

    @property
    def service(self) -> Service:
        return Service(self.core, settings_for(self.stub, self.runtime))

    @property
    def paused(self) -> str | None:
        return self.ledger.status().frozen_reason

    def audit(self) -> list[tuple[str, str, str, str]]:
        return [(e.actor, e.action, e.outcome, e.target) for e in self.core.audit.entries()]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    stub, runtime = TailscaleStub(), FakeRuntime()
    core = build_core(tmp_path / "d", system_settings=settings_for(stub, runtime))
    yield World(core, stub, runtime, TestClient(create_app(core)))
    core.store.close()


def pause(w: World, reason: str, *routes: model.Route) -> None:
    w.ledger.commit(State(1, routes), "import")
    w.ledger.set_frozen(reason)


def unfinished(w: World, added: list[dict[str, Any]], removed: list[dict[str, Any]]) -> int:
    intent = w.ledger.begin_intent("operator:cli", 2, "revision=1>2 public=false")
    w.ledger.save_journal(intent, added, removed)
    return intent


def exact_grant(core: Core, action: str) -> dict[str, str]:
    return person(core, "holder", {"role": "system-operator"}, {"pattern": action})


# -- the recheck: permissions ---------------------------------------------------------------------


def test_only_an_operator_may_recheck(world: World) -> None:
    w = world
    viewer = person(w.core, "viewer", {"role": "system-viewer"})
    nobody = person(w.core, "nobody")
    ops = operator(w.core)
    for auth in (viewer, nobody):
        assert w.client.post("/api/system/recheck", headers=auth).status_code == 403
    assert w.audit()[-1][1:3] == ("system.route.recheck", "denied")
    done = w.client.post("/api/system/recheck", headers=ops)
    assert done.status_code == 200
    assert done.json() == {"paused": None, "readable": True}
    assert w.audit()[-1][1:3] == ("system.route.recheck", "ok")


# -- the recheck: what it decides -----------------------------------------------------------------


def test_a_recheck_lifts_an_edge_mismatch_when_tailscale_now_matches(world: World) -> None:
    w = world
    pause(w, "edge_mismatch", private_route())
    ops = operator(w.core)
    w.stub.unreadable = True  # Tailscale is not up yet
    first = w.client.post("/api/system/recheck", headers=ops)
    assert first.json()["paused"] == "edge_mismatch"
    assert w.paused == "edge_mismatch"
    assert str(PRIVATE_PORT) not in str(w.runtime.loaded[-1])  # only the reduced routes
    w.stub.unreadable = False
    w.stub.put(entry(8443))  # Tailscale is up and the entry is as stored
    second = w.client.post("/api/system/recheck", headers=ops)
    assert second.json() == {"paused": None, "readable": True}
    assert w.paused is None
    assert str(PRIVATE_PORT) in str(w.runtime.loaded[-1])  # the full stored routes
    assert w.audit()[-1][1:3] == ("system.route.recheck", "ok")


def test_a_recheck_keeps_the_pause_while_the_entries_differ(world: World) -> None:
    w = world
    pause(w, "edge_mismatch", private_route(), local_route())
    w.stub.put(entry(8443, True))  # a funnel where a tailnet entry is stored
    done = w.service.recheck()
    assert done["paused"] == "edge_mismatch"
    assert w.paused == "edge_mismatch"
    assert str(PRIVATE_PORT) not in str(w.runtime.loaded[-1])
    assert "8080" in str(w.runtime.loaded[-1])  # the local route keeps serving
    assert w.stub.calls == []  # Tailscale is only read


def test_a_recheck_sets_a_pause_that_reality_shows(world: World) -> None:
    w = world
    w.ledger.commit(State(1, ()), "import")
    w.stub.put(entry(8445))  # an entry of MVD's shape that no route accounts for
    assert w.service.recheck()["paused"] == "edge_orphan"
    assert w.paused == "edge_orphan"


def test_a_recheck_with_an_unfinished_change_recovers_first(world: World) -> None:
    w = world
    pause(w, "unfinished_change", private_route())
    unfinished(w, [other_mapping()], [])
    w.stub.put(entry(8443))
    w.stub.put(entry(8444))  # what the unfinished change made
    done = w.service.recheck()
    assert done["paused"] is None
    assert w.ledger.pending_intents() == []
    assert 8444 not in {int(p) for p in w.stub.doc["TCP"]}  # switched off by the recovery
    assert any(e[0] == "system:recovery" for e in w.audit())


def test_a_recheck_never_lifts_a_conflict_while_the_intent_is_pending(world: World) -> None:
    w = world
    pause(w, "edge_conflict", private_route())
    unfinished(w, [other_mapping()], [])
    w.stub.put(entry(8443))
    w.stub.put(entry(8444, True, backend=9999))  # not MVD's own
    with pytest.raises(StateError):
        w.service.recheck()
    assert len(w.ledger.pending_intents()) == 1
    assert w.paused == "edge_conflict"
    assert 8444 in {int(p) for p in w.stub.doc["TCP"]}  # the foreign entry is left alone
    via_api = w.client.post("/api/system/recheck", headers=operator(w.core))
    assert via_api.status_code == 409
    assert w.audit()[-1][1:3] == ("system.route.recheck", "failed")


# -- removing Tailscale routes while paused for a mismatch -----------------------------------------


def removal(route_id: str = ROUTE_ID) -> Change:
    return Change("remove_route", route_id=route_id)


def test_a_removal_of_a_tailscale_route_is_allowed_while_paused_for_a_mismatch(
    world: World,
) -> None:
    w = world
    pause(w, "edge_mismatch", private_route(), local_route())
    w.stub.put(entry(8443))
    plan = w.service.plan(removal(), 1)
    assert [r.id for r in plan.removed] == [ROUTE_ID]
    w.service.apply_as_operator(removal(), acknowledge=False)
    assert [r.id for r in w.ledger.current().routes] == [LOCAL_ID]
    assert "8443" not in w.stub.doc["TCP"]  # our own entry was switched off
    assert w.paused == "edge_mismatch"  # a removal is no proof; the recheck lifts the pause
    assert w.ledger.pending_intents() == []
    assert str(PRIVATE_PORT) not in str(w.runtime.loaded[-1])


@pytest.mark.parametrize(
    "change",
    [
        Change(
            "save_route",
            {"domain": "other.example.test", "port": 8081, "access": "local_http"},
        ),
        Change(
            "save_route",
            {
                "id": LOCAL_ID,
                "domain": "app.example.test",
                "port": 8090,
                "access": "local_http",
                "path": "/app",
            },
        ),
        Change("remove_route", route_id=LOCAL_ID),  # a route without Tailscale
        Change("rollback"),
    ],
)
def test_other_changes_stay_refused_while_paused_for_a_mismatch(
    world: World, change: Change
) -> None:
    w = world
    pause(w, "edge_mismatch", private_route(), local_route())
    w.ledger.commit(State(2, (private_route(), local_route())), "import")
    w.stub.put(entry(8443))
    with pytest.raises(StateError) as problem:
        w.service.plan(change, 2)
    assert problem.value.code == "frozen"
    with pytest.raises(StateError):
        w.service.apply_as_operator(change, acknowledge=False)
    assert w.stub.calls == []


@pytest.mark.parametrize("reason", ["restore_failed", "edge_orphan", "edge_conflict"])
def test_a_removal_stays_refused_under_any_other_pause(world: World, reason: str) -> None:
    w = world
    pause(w, reason, private_route())
    w.stub.put(entry(8443))
    with pytest.raises(StateError) as problem:
        w.service.plan(removal(), 1)
    assert problem.value.code == "frozen"


def test_removing_a_route_whose_entry_is_foreign_leaves_the_entry(world: World) -> None:
    w = world
    pause(w, "edge_mismatch", private_route())
    w.stub.put(entry(8443, True, backend=9999))  # not what MVD made
    plan = w.service.plan(removal(), 1)
    assert "entry_left" in plan.notes
    w.service.apply_as_operator(removal(), acknowledge=False)
    assert w.ledger.current().routes == ()
    assert w.stub.calls == []  # nothing was switched off
    assert "8443" in w.stub.doc["TCP"]
    done = [e for e in w.audit() if e[1] == "system.route.apply" and "removed=" in e[3]]
    assert done
    assert f"{ROUTE_ID}:tailnet:8443" in done[-1][3]
    assert HOST not in done[-1][3]


def test_removing_a_route_whose_entry_is_missing_drops_the_route_only(world: World) -> None:
    w = world
    pause(w, "edge_mismatch", private_route())
    w.service.apply_as_operator(removal(), acknowledge=False)
    assert w.ledger.current().routes == ()
    assert w.stub.calls == []


def test_a_removal_needs_a_readable_tailscale_status_while_paused(world: World) -> None:
    w = world
    pause(w, "edge_mismatch", private_route())
    w.stub.unreadable = True
    with pytest.raises(SystemProblem):
        w.service.plan(removal(), 1)
    assert w.ledger.current().routes == (private_route(),)


# -- abandoning an unfinished change ---------------------------------------------------------------


def abandon(w: World, auth: dict[str, str], intent: int, ack: bool = True) -> Any:
    return w.client.post(
        f"/api/system/intents/{intent}/abandon", json={"acknowledge": ack}, headers=auth
    )


def test_abandon_needs_the_exact_grant_and_an_acknowledgement(world: World) -> None:
    w = world
    pause(w, "edge_conflict", private_route())
    intent = unfinished(w, [other_mapping()], [])
    wide = person(w.core, "wide", {"role": "admin"}, {"pattern": "system.*"}, {"pattern": "*"})
    for auth in (operator(w.core), wide, person(w.core, "nobody")):
        assert abandon(w, auth, intent).status_code == 403
    assert w.audit()[-1][1:3] == ("system.intent.abandon", "denied")
    holder = exact_grant(w.core, "system.intent.abandon")
    plain = abandon(w, holder, intent, ack=False)
    assert plain.status_code == 409
    assert plain.json()["detail"]["code"] == "acknowledge_abandon"
    assert [i.id for i in w.ledger.pending_intents()] == [intent]
    assert w.runtime.loaded == []
    assert w.stub.calls == []


def test_abandon_marks_the_intent_and_touches_nothing_outside(world: World) -> None:
    w = world
    pause(w, "edge_conflict", private_route())
    w.stub.put(entry(8443))
    w.stub.put(entry(8444))  # left behind by the change; in MVD's shape, no route accounts for it
    intent = unfinished(w, [other_mapping()], [])
    before = (w.stub.snapshot(), len(w.runtime.loaded))
    done = abandon(w, exact_grant(w.core, "system.intent.abandon"), intent)
    assert done.status_code == 200, done.json()
    body = done.json()
    assert body["id"] == intent
    assert body["added_ports"] == [8444]
    assert body["paused"] == "edge_orphan"  # what the comparison shows, not simply lifted
    assert w.paused == "edge_orphan"
    assert w.ledger.pending_intents() == []
    with w.core.store.reading() as conn:
        row = conn.execute("SELECT status, finished_at FROM system_intent").fetchone()
    assert row[0] == "abandoned"
    assert row[1] is not None
    assert (w.stub.snapshot(), len(w.runtime.loaded)) == before
    assert w.stub.calls == []
    last = w.audit()[-1]
    assert last[1:3] == ("system.intent.abandon", "ok")
    assert f"intent={intent}" in last[3]
    assert "8444" in last[3]
    assert HOST not in last[3]


def test_abandon_does_not_lift_a_pause_on_its_own(world: World) -> None:
    w = world
    pause(w, "edge_conflict", private_route())
    w.stub.put(entry(8443))  # everything matches
    intent = unfinished(w, [other_mapping()], [])
    done = w.service.abandon_as_operator(intent)
    assert done["paused"] == "edge_conflict"
    assert w.service.recheck()["paused"] is None  # the recheck compares, loads and lifts


def public_candidate(w: World) -> int:
    """A crash after Caddy loaded a direct public route and before the commit: no stored
    route, no pause, a pending intent, the candidate live in Caddy."""
    w.ledger.commit(State(1, (local_route(),)), "import")
    public = model.parse_route(
        {"domain": "pub.example.nl", "port": 8090, "access": "public"}, "d" * 32
    )
    w.runtime.loaded.append(w.runtime.config(State(2, (local_route(), public))))
    assert w.paused is None
    return unfinished(w, [], [])


def test_abandon_with_no_pause_requires_a_reconcile_that_reloads_caddy(world: World) -> None:
    w = world
    intent = public_candidate(w)
    candidate = w.runtime.loaded[-1]
    done = abandon(w, exact_grant(w.core, "system.intent.abandon"), intent)
    assert done.status_code == 200, done.json()
    assert done.json()["paused"] == "reconcile_required"
    assert w.paused == "reconcile_required"
    assert w.runtime.loaded == [candidate]  # abandon touches nothing
    assert "pub.example.nl" in str(w.runtime.loaded[-1])
    with pytest.raises(StateError) as frozen:
        w.service.plan(removal(LOCAL_ID), 1)
    assert frozen.value.code == "reconcile_required"
    assert w.service.recheck() == {"paused": None, "readable": True}
    assert "pub.example.nl" not in str(w.runtime.loaded[-1])  # only the stored config
    assert w.runtime.loaded[-1] == w.runtime.config(w.ledger.current())
    assert w.paused is None


def test_the_reconcile_pause_stays_while_caddy_cannot_be_loaded(world: World) -> None:
    w = world
    intent = public_candidate(w)
    w.service.abandon_as_operator(intent)
    w.runtime.always_fail_after = 0
    with pytest.raises(RuntimeFailure):
        w.service.recheck()
    assert w.paused == "reconcile_required"
    assert "pub.example.nl" in str(w.runtime.loaded[-1])
    w.runtime.always_fail_after = None
    assert w.service.recheck()["paused"] is None


def test_a_stricter_pause_is_kept_and_the_recheck_still_reloads(world: World) -> None:
    w = world
    intent = public_candidate(w)
    w.ledger.set_frozen("restore_failed")
    w.service.abandon_as_operator(intent)
    assert w.paused == "restore_failed"
    assert w.service.recheck()["paused"] is None
    assert "pub.example.nl" not in str(w.runtime.loaded[-1])


def test_an_interrupt_during_the_recheck_leaves_the_pause_and_the_started_entry(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = world
    w.service.abandon_as_operator(public_candidate(w))
    lift = Ledger.set_frozen

    def interrupted(self: Ledger, reason: str | None) -> None:
        if reason is None:
            raise KeyboardInterrupt
        lift(self, reason)

    monkeypatch.setattr(Ledger, "set_frozen", interrupted)
    with pytest.raises(KeyboardInterrupt):
        w.service.recheck_as_operator()
    assert "pub.example.nl" not in str(w.runtime.loaded[-1])  # Caddy was loaded ...
    assert w.paused == "reconcile_required"  # ... the pause was not lifted
    rechecks = [e for e in w.audit() if e[1] == "system.route.recheck"]
    assert [(e[2], "started" in e[3]) for e in rechecks] == [("ok", True)]


def test_the_api_recheck_audits_a_started_entry_before_the_result(world: World) -> None:
    w = world
    assert w.client.post("/api/system/recheck", headers=operator(w.core)).status_code == 200
    rechecks = [e for e in w.audit() if e[1] == "system.route.recheck"]
    assert ["started" in e[3] for e in rechecks] == [True, False]


def test_abandon_waits_for_the_apply_lock_and_changes_nothing(world: World) -> None:
    w = world
    intent = public_candidate(w)
    holder = world_lock(w)
    try:
        with pytest.raises(StateError) as busy:
            w.service.abandon_as_operator(intent)
        assert busy.value.code == "busy"
    finally:
        os.close(holder)
    assert [i.id for i in w.ledger.pending_intents()] == [intent]
    assert w.paused is None
    assert not any(e[1] == "system.intent.abandon" for e in w.audit())


def world_lock(w: World) -> int:
    """Hold the apply lock of the machine, as another process would."""
    with w.service.lock():
        pass
    (path,) = list(w.service.directory.glob("system.lock"))
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_only_a_pending_intent_can_be_abandoned(world: World) -> None:
    w = world
    pause(w, "edge_conflict", private_route())
    intent = unfinished(w, [], [])
    holder = exact_grant(w.core, "system.intent.abandon")
    assert abandon(w, holder, intent).status_code == 200
    again = abandon(w, holder, intent)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "intent_not_pending")
    unknown = abandon(w, holder, 999)
    assert unknown.json()["detail"]["code"] == "intent_not_pending"
    w.ledger.finish_intent(unfinished(w, [], []), "recovered")
    assert w.ledger.pending_intents() == []


def test_another_pending_intent_keeps_its_pause(world: World) -> None:
    w = world
    pause(w, "unfinished_change", private_route())
    w.stub.put(entry(8443))
    first, _second = unfinished(w, [], []), unfinished(w, [], [])
    w.service.abandon_as_operator(first)
    assert len(w.ledger.pending_intents()) == 1
    assert w.paused == "unfinished_change"


def test_the_status_shows_pending_intents_with_their_ports(world: World) -> None:
    w = world
    intent = unfinished(w, [other_mapping()], [model.ingress((private_route(),))[0]])
    shown = w.client.get("/api/system/status", headers=operator(w.core)).json()
    assert shown["pending"][0]["id"] == intent
    assert (shown["pending"][0]["added_ports"], shown["pending"][0]["removed_ports"]) == (
        [8444],
        [8443],
    )
    assert HOST not in str(shown)


def test_the_abandoned_status_is_a_migration_that_keeps_the_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    old = Store(path, [Schema("system", SCHEMA.migrations[:2])])
    with old.transaction() as conn:
        conn.execute(
            "INSERT INTO system_intent (id, actor, planned_revision, summary, journal, status,"
            " created_at) VALUES (7, 'a', 1, 's', '{}', 'pending', 't')"
        )
    old.close()
    new = Store(path, [SCHEMA])
    try:
        ledger = Ledger(new)
        assert [i.id for i in ledger.pending_intents()] == [7]
        ledger.finish_intent(7, "abandoned")
        assert ledger.pending_intents() == []
        with new.transaction() as conn:
            conn.execute(
                "INSERT INTO system_intent (actor, planned_revision, summary, journal, status,"
                " created_at) VALUES ('a', 1, 's', '{}', 'pending', 't')"
            )
            assert conn.execute("SELECT max(id) FROM system_intent").fetchone()[0] == 8
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE system_intent SET status = 'other' WHERE id = 8")
    finally:
        new.close()


# -- the command line ------------------------------------------------------------------------------


EN = {"MVD_LANG": "en"}


def test_the_commands_status_abandon_and_recheck(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "d"
    core = build_core(data)
    ledger = Ledger(core.store)
    ledger.commit(State(1, ()), "import")
    ledger.set_frozen("edge_conflict")
    intent = unfinished_in(ledger, other_mapping())
    core.store.close()

    assert cli.main(["system", "status", "--data", str(data)], EN) == cli.EXIT_OK
    shown = capsys.readouterr().out
    assert f"Unfinished change {intent}" in shown
    assert "8444" in shown
    assert "paused: edge_conflict" in shown

    refused = cli.main(["system", "abandon", str(intent), "--data", str(data)], EN)
    assert refused == cli.EXIT_UNREADABLE
    assert "--confirm" in capsys.readouterr().err

    args = ["system", "abandon", str(intent), "--confirm", "--data", str(data)]
    assert cli.main(args, EN) == cli.EXIT_OK
    assert "abandoned" in capsys.readouterr().out
    assert cli.main(args, EN) == cli.EXIT_UNREADABLE  # no longer pending
    capsys.readouterr()

    # no Caddy is configured here, so the recheck cannot load routes and says so
    assert cli.main(["system", "recheck", "--data", str(data)], EN) == cli.EXIT_UNREADABLE
    capsys.readouterr()
    core = build_core(data)
    try:
        rows = [(e.actor, e.action, e.outcome) for e in core.audit.entries()]
    finally:
        core.store.close()
    assert ("operator:cli", "system.intent.abandon", "ok") in rows


@pytest.mark.parametrize("lang", ["en", "nl"])
@pytest.mark.parametrize("paused", [None, "edge_mismatch"])
def test_recheck_and_abandon_say_how_it_ended(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    paused: str | None,
    lang: str,
) -> None:
    # Found with a real Tailscale (#14): the good outcome ended in a traceback after the work.
    monkeypatch.setattr(Service, "recheck_as_operator", lambda self: {"paused": paused})
    monkeypatch.setattr(
        Service, "abandon_as_operator", lambda self, intent: {"id": intent, "paused": paused}
    )
    env, data = {"MVD_LANG": lang}, str(tmp_path / "d")

    assert cli.main(["system", "recheck", "--data", data], env) == cli.EXIT_OK
    rechecked = capsys.readouterr().out
    assert cli.main(["system", "abandon", "7", "--confirm", "--data", data], env) == cli.EXIT_OK
    abandoned = capsys.readouterr().out

    assert "7" in abandoned
    for said in (rechecked, abandoned):
        assert ("edge_mismatch" in said) == (paused is not None)


def unfinished_in(ledger: Ledger, mapping: dict[str, Any]) -> int:
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [mapping], [])
    return intent
