"""The system domain after a crash and under concurrency: the start reads the routes under the
apply lock, an announced change that never finished is undone from the store, and a failed
recovery pauses changes. Caddy and Tailscale are fakes; synthetic data only."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fake_tailscale import HOST, TailscaleStub, entry
from test_system_api import NOW, FakeRuntime, funnel

from mvd.app import build_core
from mvd.core.context import Core
from mvd.core.domain import Status
from mvd.system import model
from mvd.system.errors import RuntimeFailure, StateError, SystemProblem
from mvd.system.model import Change, State
from mvd.system.runtime import CaddyRuntime
from mvd.system.service import RECOVERY_ACTOR, Applied, Hooks, Service, Settings
from mvd.system.store import Ledger

FAKE_CADDY = Path(__file__).parent / "fake_caddy.py"
PUBLIC_ROUTE = Change("save_route", funnel())


def settings_for(stub: TailscaleStub, runtime: FakeRuntime | None = None, **more: Any) -> Settings:
    return Settings(
        runtime=runtime or FakeRuntime(),
        edge=stub,
        clock=lambda: NOW,
        lock_wait=0.3,
        proxy_port=18421,
        public_http_port=18880,
        public_https_port=18843,
        **more,
    )


def stand_in(tmp_path: Path, stub: TailscaleStub, wait: float = 0.3) -> Settings:
    return Settings(caddy=FAKE_CADDY, directory=tmp_path / "s", edge=stub, lock_wait=wait)


class Crash(BaseException):
    """The process dies here: nothing after it runs, no cleanup, no error handling."""


def crash_during_apply(core: Core, stub: TailscaleStub, runtime: FakeRuntime) -> Service:
    """An apply that switched Tailscale on and loaded Caddy, then died before the commit."""
    service = Service(core, settings_for(stub, runtime))

    def die(*_: object) -> None:
        raise Crash

    service._undo_or_freeze = die  # type: ignore[method-assign, assignment]
    original = Ledger.commit

    def commit(self: Ledger, new: State, by: str) -> None:
        raise Crash

    Ledger.commit = commit  # type: ignore[method-assign]
    try:
        with pytest.raises(Crash):
            service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    return service


@pytest.fixture
def core(tmp_path: Path) -> Any:
    built = build_core(tmp_path / "d", system_settings=Settings())
    yield built
    built.store.close()


def audit_rows(core: Core) -> list[tuple[str, str, str]]:
    return [(e.actor, e.action, e.outcome) for e in core.audit.entries()]


# -- the start reads the routes under the lock ---------------------------------------------------


def test_start_loads_the_state_after_a_concurrent_apply_not_before(
    tmp_path: Path, core: Core
) -> None:
    gone = model.parse_route(
        {"domain": "app.example.test", "port": 8080, "access": "local_http"}, "a" * 32
    )
    ledger = Ledger(core.store)
    ledger.commit(State(1, (gone,)), "import")
    service = Service(core, stand_in(tmp_path, TailscaleStub(), wait=10))
    result: list[Any] = []
    with service.lock():  # an apply is in progress and will remove the route
        thread = threading.Thread(target=lambda: result.append(service.start_runtime()))
        thread.start()
        time.sleep(0.4)  # the start has had every chance to read the old routes
        ledger.commit(State(2, ()), "cli")
    thread.join(15)
    try:
        assert not thread.is_alive()
        assert "127.0.0.1:8080" not in (tmp_path / "s" / "loaded.json").read_text()
    finally:
        for runtime in result:
            if runtime is not None:
                runtime.stop()


def test_start_does_not_load_anything_when_the_lock_stays_taken(tmp_path: Path, core: Core) -> None:
    service = Service(core, stand_in(tmp_path, TailscaleStub()))
    with service.lock(), pytest.raises(StateError) as problem:
        service.start_runtime()
    assert problem.value.code == "busy"
    assert not (tmp_path / "s" / "loaded.json").exists()


# -- the intent is stored and audited before anything outside changes ----------------------------


def test_the_intent_exists_before_caddy_or_tailscale_are_touched(core: Core) -> None:
    stub = TailscaleStub()
    runtime = FakeRuntime()
    seen: list[Any] = []
    load = runtime.load

    def spy(doc: dict[str, Any]) -> None:
        seen.append((Ledger(core.store).pending_intents(), audit_rows(core)))
        load(doc)

    runtime.load = spy  # type: ignore[method-assign]
    service = Service(core, settings_for(stub, runtime))
    service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    intents, rows = seen[0]
    assert [i.planned_revision for i in intents] == [1]
    assert rows[-1] == ("operator:cli", "system.route.publish", "ok")  # the started entry
    assert Ledger(core.store).pending_intents() == []  # closed with the commit
    assert audit_rows(core)[-2:] == [("operator:cli", "system.route.publish", "ok")] * 2
    started = core.audit.entries()[-2].target
    assert "started" in started
    assert HOST not in started


def test_the_journal_is_saved_before_each_tailscale_change(core: Core) -> None:
    stub = TailscaleStub()
    journals: list[int] = []
    run = stub.run

    def spy(args: list[str]) -> bytes:
        journals.append(len(Ledger(core.store).pending_intents()[0].added))
        return run(args)

    stub.run = spy  # type: ignore[method-assign]
    Service(core, settings_for(stub)).apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert journals == [1]


def test_a_failed_apply_that_was_undone_closes_its_intent(core: Core) -> None:
    stub = TailscaleStub()
    run = stub.run

    def refuse_serve(args: list[str]) -> bytes:
        if args[-1] != "off":
            raise RuntimeFailure("tailscale_failed")
        return run(args)

    stub.run = refuse_serve  # type: ignore[method-assign]
    service = Service(core, settings_for(stub))
    with pytest.raises(RuntimeFailure):
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert Ledger(core.store).pending_intents() == []
    assert stub.doc["TCP"] == {}


def test_a_refused_start_step_changes_nothing_outside(core: Core) -> None:
    stub = TailscaleStub()
    runtime = FakeRuntime()
    service = Service(core, settings_for(stub, runtime))

    def broken(*_: object) -> int:
        raise OSError("disk")

    service.ledger.begin_intent = broken  # type: ignore[method-assign, assignment]
    with pytest.raises(OSError, match="disk"):
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert (runtime.loaded, stub.calls) == ([], [])


# -- a crash between the outside change and the commit -------------------------------------------


def test_a_crash_leaves_an_intent_that_names_the_public_port(core: Core) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    (intent,) = Ledger(core.store).pending_intents()
    assert [m["edge_port"] for m in intent.added] == [8443]
    assert "8443" in stub.doc["TCP"]  # the public entry is live ...
    assert Ledger(core.store).current().routes == ()  # ... with no stored route
    assert audit_rows(core) == [("operator:cli", "system.route.publish", "ok")]  # only "started"


def test_the_start_after_a_crash_removes_the_stale_public_route(tmp_path: Path, core: Core) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    stale = State(1, (model.parse_route(funnel(), "b" * 32),))
    caddy = CaddyRuntime(tmp_path / "s", FAKE_CADDY, 8780)
    caddy.start(stale)  # the Caddy that the dead process left running
    try:
        assert "9520" in (tmp_path / "s" / "loaded.json").read_text()
        Service(core, stand_in(tmp_path, stub)).start_runtime()
        assert "9520" not in (tmp_path / "s" / "loaded.json").read_text()
        assert stub.doc["TCP"] == {}
        assert stub.doc["Web"] == {}
        assert Ledger(core.store).pending_intents() == []
        assert Service(core, stand_in(tmp_path, stub)).status()["last_apply"]["frozen"] is False
        last = core.audit.entries()[-1]
        assert (last.actor, last.outcome) == (RECOVERY_ACTOR, "ok")
        assert "recovered" in last.target
        assert HOST not in last.target
    finally:
        caddy.stop()


def test_the_next_apply_after_a_crash_undoes_it_first(core: Core) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    runtime = FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    done = service.apply_as_operator(
        Change("save_route", {"domain": "app.example.test", "port": 8080, "access": "local_http"}),
        acknowledge=False,
    )
    assert done.revision == 1
    assert stub.doc["TCP"] == {}
    assert Ledger(core.store).pending_intents() == []
    assert any(actor == RECOVERY_ACTOR for actor, _, _ in audit_rows(core))
    assert "9520" not in str(runtime.loaded[0])  # the first load is the recovery: no public route


def test_a_crash_after_switching_off_an_entry_brings_it_back(core: Core) -> None:
    stored = model.parse_route(funnel(), "c" * 32)
    Ledger(core.store).commit(State(1, (stored,)), "import")
    stub = TailscaleStub(entry(8443, True))
    service = Service(core, settings_for(stub))

    def die(*_: object) -> None:
        raise Crash

    service._undo_or_freeze = die  # type: ignore[method-assign, assignment]
    original = Ledger.commit
    Ledger.commit = lambda *a: die()  # type: ignore[method-assign]
    try:
        with pytest.raises(Crash):
            service.apply_as_operator(Change("remove_route", route_id="c" * 32), acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    assert stub.doc["TCP"] == {}  # switched off, the route is still stored
    Service(core, settings_for(stub)).apply_as_operator(
        Change("save_route", {"domain": "app.example.test", "port": 8080, "access": "local_http"}),
        acknowledge=False,
    )
    assert "8443" in stub.doc["TCP"]  # the stored funnel route is live again
    assert Ledger(core.store).pending_intents() == []


# -- recovery that fails pauses changes ----------------------------------------------------------


def stuck_off(stub: TailscaleStub) -> Any:
    original = stub.run

    def run(args: list[str]) -> bytes:
        if args[-1] == "off":
            raise RuntimeFailure("tailscale_failed")
        return original(args)

    stub.run = run  # type: ignore[method-assign]
    return original


def test_when_the_recovery_fails_at_start_changes_stay_paused(tmp_path: Path, core: Core) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    original = stuck_off(stub)
    handle = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        status = Service(core, stand_in(tmp_path, stub)).status()
        assert status["last_apply"]["frozen"] is True
        # The entry that could not be switched off is also an orphan: either way, paused.
        assert Ledger(core.store).status().frozen_reason in ("edge_orphan", "unfinished_change")
        assert len(Ledger(core.store).pending_intents()) == 1
        assert "9520" not in (tmp_path / "s" / "loaded.json").read_text()  # Caddy: stored routes
    finally:
        if handle is not None:
            handle.stop()
    stub.run = original  # type: ignore[method-assign]
    again = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        assert Ledger(core.store).status().frozen_reason is None
        assert Ledger(core.store).pending_intents() == []
    finally:
        if again is not None:
            again.stop()


def test_when_the_recovery_fails_at_apply_nothing_is_accepted_until_it_works(core: Core) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    original = stuck_off(stub)
    runtime = FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    local = Change(
        "save_route", {"domain": "app.example.test", "port": 8080, "access": "local_http"}
    )
    for _ in range(2):  # every try repeats the recovery and is refused
        with pytest.raises(StateError) as problem:
            service.apply_as_operator(local, acknowledge=False)
        assert problem.value.code == "unfinished_change"
    assert Ledger(core.store).status().frozen_reason == "unfinished_change"
    assert service.revision() == 0
    stub.run = original  # type: ignore[method-assign]
    assert service.apply_as_operator(local, acknowledge=False).revision == 1
    assert Ledger(core.store).status().frozen_reason is None


def test_a_recovery_that_fails_without_any_other_sign_pauses_as_unfinished(
    tmp_path: Path, core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    Ledger(core.store).begin_intent("operator:cli", 1, "revision=0>1")

    def broken(self: Service, intents: Any, step: Any) -> None:
        raise OSError("tailscale")

    monkeypatch.setattr(Service, "_remove_candidates", broken)
    service = Service(core, stand_in(tmp_path, TailscaleStub()))
    handle = service.start_runtime()
    try:
        assert Ledger(core.store).status().frozen_reason == "unfinished_change"
        assert len(Ledger(core.store).pending_intents()) == 1
    finally:
        if handle is not None:
            handle.stop()
    monkeypatch.undo()
    again = service.start_runtime()
    try:
        assert Ledger(core.store).status().frozen_reason is None
        assert Ledger(core.store).pending_intents() == []
    finally:
        if again is not None:
            again.stop()


# -- review fixes that share these paths ---------------------------------------------------------


def test_a_pause_is_lifted_only_after_caddy_has_started(
    tmp_path: Path, core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    Ledger(core.store).set_frozen("edge_orphan")
    service = Service(core, stand_in(tmp_path, TailscaleStub()))

    def broken(self: CaddyRuntime, state: State) -> bool:
        raise RuntimeFailure("runtime_down")

    monkeypatch.setattr(CaddyRuntime, "start", broken)
    with pytest.raises(RuntimeFailure):
        service.start_runtime()
    assert Ledger(core.store).status().frozen_reason == "edge_orphan"
    monkeypatch.undo()
    handle = service.start_runtime()
    try:
        assert Ledger(core.store).status().frozen_reason is None
    finally:
        if handle is not None:
            handle.stop()


def test_an_unexpected_error_after_a_good_undo_is_still_recorded(core: Core) -> None:
    stub = TailscaleStub()
    runtime = FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    edge = service._edge()
    change = edge.change

    def explode(mapping: dict[str, Any], on: bool) -> None:
        if on:
            raise ValueError("bug")
        change(mapping, on)

    edge.change = explode  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="bug"):
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    status = service.status()["last_apply"]
    assert (status["last_ok"], status["last_error"], status["frozen"]) == (
        False,
        "unexpected",
        False,
    )
    last = core.audit.entries()[-1]
    assert (last.action, last.outcome) == ("system.route.publish", "failed")
    assert Ledger(core.store).pending_intents() == []


@pytest.mark.parametrize("error", [ValueError("bug"), KeyError("k")])
def test_any_error_from_the_undo_freezes(core: Core, error: Exception) -> None:
    stub = TailscaleStub()
    runtime = FakeRuntime()
    runtime.fail_loads = {1}  # the apply fails at its load ...
    service = Service(core, settings_for(stub, runtime))

    def broken_undo(plan: Any, journal: Any) -> None:
        raise error

    service._undo = broken_undo  # type: ignore[method-assign]
    with pytest.raises(RuntimeFailure) as problem:
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert problem.value.code == "restore_failed"
    assert Ledger(core.store).status().frozen_reason == "restore_failed"
    assert len(Ledger(core.store).pending_intents()) == 1  # the next start retries the undo


# -- recovery order, ownership, interrupts and crashes between recovery steps --------------------

PRIVATE_PORT = 9777  # the upstream the new (tailnet-only) version of the route points to
LOCAL = Change("save_route", {"domain": "app.example.test", "port": 8080, "access": "local_http"})


class Watch:
    """Counts the external calls (Tailscale ``run`` and Caddy ``load``), can die at one of them
    and notes whether a funnel entry is ever live while Caddy holds the private upstream."""

    def __init__(self, stub: TailscaleStub, runtime: FakeRuntime) -> None:
        self.stub, self.runtime = stub, runtime
        self.events: list[str] = []
        self.die_at: int | None = None
        self.count = 0
        self.exposed: list[str] = []
        self.arm = False
        run, load = stub.run, runtime.load

        def spy_run(args: list[str]) -> bytes:
            self.tick("before")
            out = run(args)
            self.events.append("off" if args[-1] == "off" else "on")
            self.check()
            self.tick("after")
            return out

        def spy_load(doc: dict[str, Any]) -> None:
            self.tick("before")
            load(doc)
            self.events.append("load")
            self.check()
            self.tick("after")

        stub.run = spy_run  # type: ignore[method-assign]
        runtime.load = spy_load  # type: ignore[method-assign]

    def tick(self, _: str) -> None:
        if not self.arm:
            return
        if self.die_at == self.count:
            self.count += 1
            raise Crash
        self.count += 1

    def check(self) -> None:
        funnel_live = any(self.stub.doc["AllowFunnel"].values())
        last = str(self.runtime.loaded[-1]) if self.runtime.loaded else ""
        if funnel_live and str(PRIVATE_PORT) in last:
            self.exposed.append("funnel entry live while Caddy has the private upstream")


def switch_to_private(core: Core, stub: TailscaleStub, runtime: FakeRuntime) -> Watch:
    """A funnel route is stored and live; an apply makes it tailnet-only with a new upstream,
    Caddy loads it, and the process dies before the tailnet entry and the commit."""
    stored = model.parse_route(funnel(), "c" * 32)
    Ledger(core.store).commit(State(1, (stored,)), "import")
    stub.put(entry(8443, True))
    runtime.loaded.append(runtime.config(State(1, (stored,))))
    watch = Watch(stub, runtime)
    service = Service(core, settings_for(stub, runtime))
    edge = service._edge()
    change = edge.change

    def die_on_add(mapping: dict[str, Any], on: bool) -> None:
        if on:
            raise Crash
        change(mapping, on)

    edge.change = die_on_add  # type: ignore[method-assign]

    def die(*_: object) -> None:
        raise Crash

    service._undo_or_freeze = die  # type: ignore[method-assign, assignment]
    private = Change(
        "save_route",
        funnel(id="c" * 32, access="tailnet", port=PRIVATE_PORT, edge_port=8443),
    )
    with pytest.raises(Crash):
        service.apply_as_operator(private, acknowledge=False)
    del edge.change
    assert not stub.doc["TCP"]  # the funnel entry is off, Caddy has the candidate
    assert str(PRIVATE_PORT) in str(runtime.loaded[-1])
    return watch


def reconcile(core: Core, stub: TailscaleStub, runtime: FakeRuntime) -> None:
    service = Service(core, settings_for(stub, runtime))
    with service.lock():
        service._reconcile_pending()


def recovery_entries(core: Core) -> list[str]:
    return [e.target for e in core.audit.entries() if e.actor == RECOVERY_ACTOR]


def test_recovery_restores_caddy_before_the_funnel_entry_comes_back(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    watch = switch_to_private(core, stub, runtime)
    watch.arm = True
    watch.events.clear()
    reconcile(core, stub, runtime)
    assert watch.events == ["load", "on"]  # Caddy first, then the stored entry
    assert watch.exposed == []
    assert any(stub.doc["AllowFunnel"].values())
    assert str(PRIVATE_PORT) not in str(runtime.loaded[-1])
    assert Ledger(core.store).pending_intents() == []


def test_when_caddy_cannot_be_restored_the_funnel_entry_stays_off(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    watch = switch_to_private(core, stub, runtime)
    watch.arm = True
    runtime.always_fail_after = runtime.calls
    with pytest.raises(StateError) as problem:
        reconcile(core, stub, runtime)
    assert problem.value.code == "unfinished_change"
    assert stub.doc["TCP"] == {}  # never re-enabled while Caddy holds the candidate
    assert watch.exposed == []
    assert len(Ledger(core.store).pending_intents()) == 1
    assert Ledger(core.store).status().frozen_reason == "unfinished_change"
    assert "failed phase=b" in recovery_entries(core)[-1]
    runtime.always_fail_after = None
    reconcile(core, stub, runtime)
    assert any(stub.doc["AllowFunnel"].values())
    assert Ledger(core.store).status().frozen_reason is None


@pytest.mark.parametrize("die_at", range(4))
def test_a_crash_between_recovery_steps_never_exposes_the_private_upstream(
    core: Core, die_at: int
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    watch = switch_to_private(core, stub, runtime)
    watch.arm, watch.die_at = True, die_at  # events: before/after the load, before/after the on
    with pytest.raises(Crash):
        reconcile(core, stub, runtime)
    assert len(Ledger(core.store).pending_intents()) == 1  # a crash never closes the intent
    started = [t for t in recovery_entries(core) if "started" in t]
    assert len(started) == 1
    assert "intents=1" in started[0]
    watch.die_at = None
    reconcile(core, stub, runtime)  # a fresh service finishes the job
    assert watch.exposed == []
    assert Ledger(core.store).pending_intents() == []
    assert any(stub.doc["AllowFunnel"].values())
    assert str(PRIVATE_PORT) not in str(runtime.loaded[-1])
    assert "recovered" in recovery_entries(core)[-1]
    assert len([t for t in recovery_entries(core) if "started" in t]) == 2
    assert Ledger(core.store).status().frozen_reason in (None, "unfinished_change")


def crashed_apply_with_public_entry(core: Core, stub: TailscaleStub, runtime: FakeRuntime) -> Watch:
    watch = Watch(stub, runtime)
    crash_during_apply(core, stub, runtime)
    assert "8443" in stub.doc["TCP"]
    return watch


@pytest.mark.parametrize("die_at", range(4))
def test_a_crash_between_recovery_steps_switches_off_before_it_restores_caddy(
    core: Core, die_at: int
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    watch = crashed_apply_with_public_entry(core, stub, runtime)
    watch.events.clear()
    watch.arm, watch.die_at = True, die_at  # events: before/after the off, before/after the load
    with pytest.raises(Crash):
        reconcile(core, stub, runtime)
    assert len(Ledger(core.store).pending_intents()) == 1
    watch.die_at = None
    reconcile(core, stub, runtime)
    assert watch.events.index("off") < watch.events.index("load")
    assert stub.doc["TCP"] == {}
    assert "9520" not in str(runtime.loaded[-1])
    assert Ledger(core.store).pending_intents() == []
    assert "recovered" in recovery_entries(core)[-1]


def test_a_recovery_is_audited_before_the_first_change_and_after_a_failure(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    crash_during_apply(core, stub, runtime)
    first: list[list[str]] = []
    stuck_off(stub)
    refused = stub.run

    def spy(args: list[str]) -> bytes:
        first.append(recovery_entries(core))
        return refused(args)

    stub.run = spy  # type: ignore[method-assign]
    with pytest.raises(StateError):
        reconcile(core, stub, runtime)
    assert first == [["system recovery started intents=1"]]  # there before the first change
    _, failed = recovery_entries(core)
    assert "intent=1" in failed
    assert "failed phase=a" in failed
    assert "tailscale_failed" in failed
    outcomes = [e.outcome for e in core.audit.entries() if e.actor == RECOVERY_ACTOR]
    assert outcomes == ["ok", "failed"]


# -- an interrupted undo never closes the intent -------------------------------------------------


@pytest.fixture
def commit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: Ledger, new: State, by: str) -> None:
        raise ValueError("commit")

    monkeypatch.setattr(Ledger, "commit", broken)


def interrupt_when(target: Any, name: str, test: Any) -> None:
    original = getattr(target, name)

    def wrapper(*args: Any) -> Any:
        if test(*args):
            raise KeyboardInterrupt
        return original(*args)

    setattr(target, name, wrapper)


@pytest.mark.usefixtures("commit_fails")
def test_an_interrupt_during_the_ingress_cleanup_of_an_undo_keeps_the_intent_pending(
    core: Core,
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    interrupt_when(stub, "run", lambda args: args[-1] == "off")
    with pytest.raises(KeyboardInterrupt):
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert len(Ledger(core.store).pending_intents()) == 1
    assert Ledger(core.store).status().frozen_reason == "restore_failed"
    assert "8443" in stub.doc["TCP"]  # still live: nothing was undone
    del stub.run
    reconcile(core, stub, runtime)  # the next recovery sees the intent and its journal
    assert stub.doc["TCP"] == {}
    assert Ledger(core.store).pending_intents() == []


@pytest.mark.usefixtures("commit_fails")
def test_an_interrupt_while_caddy_is_restored_by_an_undo_keeps_the_intent_pending(
    core: Core,
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    interrupt_when(runtime, "load", lambda doc: runtime.calls == 1)  # the undo's load
    with pytest.raises(KeyboardInterrupt):
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert len(Ledger(core.store).pending_intents()) == 1
    assert stub.doc["TCP"] == {}  # phase a was done; Caddy still has the candidate
    del runtime.load
    reconcile(core, stub, runtime)
    assert "9520" not in str(runtime.loaded[-1])
    assert Ledger(core.store).pending_intents() == []


def test_an_interrupt_after_a_confirmed_undo_still_closes_the_intent(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    seen: list[int] = []

    def first_only(doc: dict[str, Any]) -> bool:
        seen.append(1)
        return len(seen) == 1

    interrupt_when(runtime, "load", first_only)  # the apply's own load; the undo's goes through
    with pytest.raises(KeyboardInterrupt):
        Service(core, settings_for(stub, runtime)).apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert Ledger(core.store).pending_intents() == []  # the undo worked: nothing is left


def test_an_interrupt_during_the_first_recovery_phase_keeps_the_intent_pending(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    crash_during_apply(core, stub, runtime)
    interrupt_when(stub, "run", lambda args: args[-1] == "off")
    with pytest.raises(KeyboardInterrupt):
        reconcile(core, stub, runtime)
    assert len(Ledger(core.store).pending_intents()) == 1
    assert "failed phase=a" in recovery_entries(core)[-1]
    del stub.run
    reconcile(core, stub, runtime)
    assert stub.doc["TCP"] == {}
    assert Ledger(core.store).pending_intents() == []


def test_an_interrupt_during_the_caddy_phase_of_a_recovery_keeps_the_intent_pending(
    core: Core,
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    crash_during_apply(core, stub, runtime)
    interrupt_when(runtime, "load", lambda doc: True)
    with pytest.raises(KeyboardInterrupt):
        reconcile(core, stub, runtime)
    assert len(Ledger(core.store).pending_intents()) == 1
    assert "failed phase=b" in recovery_entries(core)[-1]
    del runtime.load
    reconcile(core, stub, runtime)
    assert Ledger(core.store).pending_intents() == []


# -- a Tailscale entry that is not provably ours is never removed --------------------------------


def foreign_on_our_port(core: Core, stub: TailscaleStub) -> None:
    """The journal names port 8443 (recorded before the free-port check); someone else has it."""
    ledger = Ledger(core.store)
    intent = ledger.begin_intent("operator:cli", 1, "revision=0>1")
    mapping = model.ingress((model.parse_route(funnel(), "d" * 32),))[0]
    ledger.save_journal(intent, [mapping], [])
    stub.put(entry(8443, True, backend=9999))


def test_recovery_leaves_a_foreign_entry_alone_and_freezes_with_edge_conflict(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    foreign_on_our_port(core, stub)
    before = stub.snapshot()
    with pytest.raises(StateError) as problem:
        reconcile(core, stub, runtime)
    assert problem.value.code == "edge_conflict"
    assert stub.calls == []
    assert stub.snapshot() == before
    assert len(Ledger(core.store).pending_intents()) == 1
    assert Ledger(core.store).status().frozen_reason == "edge_conflict"
    # phase a failed: the reduced stored configuration is loaded, phase c did not run
    assert len(runtime.loaded) == 1
    started, failed = recovery_entries(core)
    assert "started intents=1" in started
    assert "intent=1" in failed
    assert "edge_conflict" in failed
    assert "phase=a" in failed
    assert HOST not in failed
    stub.drop(8443)  # its owner removes it: the next recovery can finish
    reconcile(core, stub, runtime)
    assert Ledger(core.store).pending_intents() == []
    assert Ledger(core.store).status().frozen_reason is None


def test_the_start_leaves_a_foreign_entry_alone_and_stays_paused(
    tmp_path: Path, core: Core
) -> None:
    stub = TailscaleStub()
    foreign_on_our_port(core, stub)
    handle = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        assert stub.calls == []
        assert "8443" in stub.doc["TCP"]
        assert Ledger(core.store).status().frozen_reason == "edge_conflict"
        assert len(Ledger(core.store).pending_intents()) == 1
        assert (tmp_path / "s" / "loaded.json").exists()  # Caddy still serves the stored routes
    finally:
        if handle is not None:
            handle.stop()


def test_recovery_does_not_take_a_port_over_that_was_repurposed_while_down(core: Core) -> None:
    stored = model.parse_route(funnel(), "c" * 32)
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    mapping = model.ingress((stored,))[0]
    ledger.save_journal(intent, [], [mapping])  # the apply had switched our entry off
    stub = TailscaleStub(entry(8443, True, backend=9999))  # someone else took the port
    before = stub.snapshot()
    with pytest.raises(StateError) as problem:
        reconcile(core, stub, FakeRuntime())
    assert problem.value.code == "edge_conflict"
    assert stub.calls == []
    assert stub.snapshot() == before
    assert Ledger(core.store).status().frozen_reason == "edge_conflict"
    assert "phase=c" in recovery_entries(core)[-1]


def test_an_undo_does_not_remove_a_foreign_entry_on_a_journaled_port(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    original = Ledger.commit

    def swap(self: Ledger, new: State, by: str) -> None:
        stub.drop(8443)  # our entry vanishes and a foreign one takes the port
        stub.put(entry(8443, True, backend=9999))
        raise ValueError("commit")

    Ledger.commit = swap  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeFailure) as problem:
            service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    assert problem.value.code == "restore_failed"
    assert stub.doc["Web"]  # the foreign entry is still there
    assert [c for c in stub.calls if c[-1] == "off"] == []
    assert Ledger(core.store).status().frozen_reason == "edge_conflict"
    assert len(Ledger(core.store).pending_intents()) == 1
    *_, last, failed = core.audit.entries()
    assert (last.actor, last.outcome) == (RECOVERY_ACTOR, "failed")
    assert "intent=1" in last.target
    assert "edge_conflict" in last.target
    assert (failed.actor, failed.outcome) == ("operator:cli", "failed")  # the apply itself


# -- ownership is checked again after our own serve; the start never loads behind a bad entry ----


def replace_after_serve(stub: TailscaleStub) -> None:
    """Another service takes the port between our free-port check and our confirmation."""
    run = stub.run

    def swap(args: list[str]) -> bytes:
        out = run(args)
        if args[-1] != "off":
            stub.drop(8443)
            stub.put(entry(8443, True, backend=9999))
        return out

    stub.run = swap  # type: ignore[method-assign]


def test_recovery_phase_c_leaves_an_entry_that_changed_before_confirmation(core: Core) -> None:
    stored = model.parse_route(funnel(), "c" * 32)
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [], [model.ingress((stored,))[0]])  # our entry was switched off
    stub, runtime = TailscaleStub(), FakeRuntime()
    replace_after_serve(stub)
    with pytest.raises(StateError) as problem:
        reconcile(core, stub, runtime)
    assert problem.value.code == "edge_conflict"
    assert [c for c in stub.calls if c[-1] == "off"] == []
    assert stub.doc["Web"][f"{HOST}:8443"]["Handlers"]["/"]["Proxy"].endswith(":9999")
    assert Ledger(core.store).status().frozen_reason == "edge_conflict"
    assert len(Ledger(core.store).pending_intents()) == 1
    assert "phase=c" in recovery_entries(core)[-1]
    assert "edge_conflict" in recovery_entries(core)[-1]


def test_an_apply_leaves_an_entry_that_changed_before_confirmation(core: Core) -> None:
    stub = TailscaleStub()
    replace_after_serve(stub)
    service = Service(core, settings_for(stub))
    with pytest.raises(RuntimeFailure) as problem:
        service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    assert problem.value.code == "restore_failed"  # the undo finds the entry is not ours
    assert [c for c in stub.calls if c[-1] == "off"] == []
    assert stub.doc["Web"][f"{HOST}:8443"]["Handlers"]["/"]["Proxy"].endswith(":9999")
    assert Ledger(core.store).status().frozen_reason == "edge_conflict"
    assert len(Ledger(core.store).pending_intents()) == 1
    assert service.revision() == 0
    assert any("edge_conflict" in t for t in recovery_entries(core))


def spy_caddy(monkeypatch: pytest.MonkeyPatch, stub: TailscaleStub) -> list[str]:
    """Notes every moment Caddy gets the private backend while a funnel entry is live."""
    exposed: list[str] = []

    def note(text: str) -> None:
        if str(PRIVATE_PORT) in text and any(stub.doc["AllowFunnel"].values()):
            exposed.append("private backend loaded behind a live funnel entry")

    start, load = CaddyRuntime.start, CaddyRuntime.load

    def spy_start(self: CaddyRuntime, state: State) -> bool:
        note(str(self.config(state)))
        return start(self, state)

    def spy_load(self: CaddyRuntime, doc: dict[str, Any]) -> None:
        note(str(doc))
        load(self, doc)

    monkeypatch.setattr(CaddyRuntime, "start", spy_start)
    monkeypatch.setattr(CaddyRuntime, "load", spy_load)
    return exposed


@pytest.mark.parametrize("pending", [True, False])
def test_the_start_never_loads_a_private_backend_behind_a_mismatched_entry(
    tmp_path: Path, core: Core, monkeypatch: pytest.MonkeyPatch, pending: bool
) -> None:
    stored = model.parse_route(
        funnel(id="c" * 32, access="tailnet", port=PRIVATE_PORT, edge_port=8443), "c" * 32
    )
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    if pending:
        ledger.begin_intent("operator:cli", 2, "revision=1>2")  # empty journal
    stub = TailscaleStub(entry(8443, True))  # a funnel entry on the private route's edge port
    exposed = spy_caddy(monkeypatch, stub)
    handle = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        assert exposed == []
        assert stub.calls == []  # the entry is not ours to touch
        assert "8443" in stub.doc["TCP"]
        assert str(PRIVATE_PORT) not in (tmp_path / "s" / "loaded.json").read_text()
        assert Ledger(core.store).status().frozen_reason is not None
    finally:
        if handle is not None:
            handle.stop()


# -- apply-time recovery and undo load only what the live entries do not contradict -------------


def private_route() -> model.Route:
    return model.parse_route(
        funnel(id="c" * 32, access="tailnet", port=PRIVATE_PORT, edge_port=8443), "c" * 32
    )


def other_mapping() -> dict[str, Any]:
    route = model.parse_route(funnel(access="tailnet", port=9521, edge_port=8444), "e" * 32)
    return model.ingress((route,))[0]


def funnel_live(stub: TailscaleStub) -> bool:
    return any(stub.doc["AllowFunnel"].values())


def loaded_text(tmp_path: Path) -> str:
    return (tmp_path / "s" / "loaded.json").read_text()


def test_apply_time_recovery_never_loads_a_private_backend_behind_a_funnel_entry(
    core: Core,
) -> None:
    stored = private_route()
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [], [model.ingress((stored,))[0]])  # died after the "off"
    stub, runtime = TailscaleStub(entry(8443, True)), FakeRuntime()  # a funnel took the port
    with pytest.raises(StateError):
        reconcile(core, stub, runtime)
    assert runtime.loaded
    assert all(str(PRIVATE_PORT) not in str(config) for config in runtime.loaded)
    assert ledger.status().frozen_reason == "edge_conflict"
    assert len(ledger.pending_intents()) == 1


def test_apply_time_recovery_does_not_reload_what_the_start_withheld(
    tmp_path: Path, core: Core
) -> None:
    ledger = Ledger(core.store)
    ledger.commit(State(1, (private_route(),)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [other_mapping()], [])
    stub = TailscaleStub(entry(8443, True))
    stub.unreadable = True  # Tailscale cannot be read while the server starts
    handle = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        assert str(PRIVATE_PORT) not in loaded_text(tmp_path)
        stub.unreadable = False
        with pytest.raises(SystemProblem):
            Service(core, stand_in(tmp_path, stub)).apply_as_operator(LOCAL, acknowledge=False)
        assert str(PRIVATE_PORT) not in loaded_text(tmp_path)
        assert ledger.status().frozen_reason is not None
    finally:
        if handle is not None:
            handle.stop()


def test_a_conflict_pause_does_not_hide_a_mismatch_from_the_apply_time_recovery(
    tmp_path: Path, core: Core
) -> None:
    ledger = Ledger(core.store)
    ledger.commit(State(1, (private_route(),)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [other_mapping()], [])
    stub = TailscaleStub(entry(8443, True), entry(8444, True, backend=9999))
    handle = Service(core, stand_in(tmp_path, stub)).start_runtime()
    try:
        assert str(PRIVATE_PORT) not in loaded_text(tmp_path)
        assert ledger.status().frozen_reason == "edge_conflict"
        stub.drop(8444)  # the foreign owner leaves; the funnel on 8443 is still there
        with pytest.raises(SystemProblem) as problem:
            Service(core, stand_in(tmp_path, stub)).apply_as_operator(LOCAL, acknowledge=False)
        assert problem.value.code == "frozen"
        assert str(PRIVATE_PORT) not in loaded_text(tmp_path)
        assert ledger.status().frozen_reason == "edge_mismatch"  # not lifted, not forgotten
        assert ledger.pending_intents() == []
    finally:
        if handle is not None:
            handle.stop()


def test_a_pause_is_lifted_by_apply_time_recovery_only_after_a_clean_comparison(
    core: Core,
) -> None:
    ledger = Ledger(core.store)
    ledger.commit(State(1, (private_route(),)), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [other_mapping()], [])
    ledger.set_frozen("edge_conflict")
    stub, runtime = TailscaleStub(entry(8443)), FakeRuntime()  # entries are as stored
    reconcile(core, stub, runtime)
    assert ledger.pending_intents() == []
    assert ledger.status().frozen_reason is None
    assert str(PRIVATE_PORT) in str(runtime.loaded[-1])  # the full state, once confirmed


def test_an_orphan_keeps_the_pause_after_apply_time_recovery(core: Core) -> None:
    ledger = Ledger(core.store)
    ledger.commit(State(1, ()), "import")
    intent = ledger.begin_intent("operator:cli", 2, "revision=1>2")
    ledger.save_journal(intent, [], [])
    ledger.set_frozen("edge_conflict")
    stub = TailscaleStub(entry(8445, True))  # an entry of MVD's shape no route accounts for
    reconcile(core, stub, FakeRuntime())
    assert ledger.status().frozen_reason == "edge_orphan"


def test_an_undo_never_loads_a_private_backend_behind_a_funnel_entry(core: Core) -> None:
    stored = private_route()
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    stub, runtime = TailscaleStub(entry(8443)), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    original = Ledger.commit

    def swap(self: Ledger, new: State, by: str) -> None:
        stub.put(entry(8443, True))  # appears after our entry was switched off
        raise ValueError("commit")

    Ledger.commit = swap  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeFailure) as problem:
            service.apply_as_operator(Change("remove_route", route_id="c" * 32), acknowledge=False)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    assert problem.value.code == "restore_failed"
    assert all(str(PRIVATE_PORT) not in str(config) for config in runtime.loaded[1:])
    assert ledger.status().frozen_reason == "edge_conflict"


def test_a_failed_phase_a_of_an_undo_still_replaces_the_candidate_configuration(
    core: Core,
) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    original = Ledger.commit

    def swap(self: Ledger, new: State, by: str) -> None:
        stub.drop(8443)  # our entry vanishes and a foreign one takes the port
        stub.put(entry(8443, True, backend=9999))
        raise ValueError("commit")

    Ledger.commit = swap  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeFailure):
            service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    candidate, restored = runtime.loaded[0], runtime.loaded[-1]
    assert restored != candidate  # the uncommitted public route does not stay loaded
    assert "app.example.test" not in str(restored)


def test_the_safe_state_reads_one_tailscale_snapshot() -> None:
    routes = tuple(
        model.parse_route(
            funnel(
                id=f"{n}" * 32, access="tailnet", port=9600 + n, edge_port=8440 + n, domain=HOST
            ),
            f"{n}" * 32,
        )
        for n in (1, 2, 3)
    )
    stub = TailscaleStub(entry(8441, True))
    reads: list[int] = []
    original = stub.snapshot

    def counting() -> dict[str, Any]:
        reads.append(1)
        return original()

    stub.snapshot = counting  # type: ignore[method-assign]
    safe = Service._safe_state(stub, State(1, routes))
    assert len(reads) == 1
    assert [r.edge_port for r in safe.routes] == [8442, 8443]  # 8441 holds another entry


# -- a commit that landed is never undone; failures are audited; health shows a pending change ---


def test_an_interrupt_after_the_commit_landed_does_not_undo_it(core: Core) -> None:
    stored = model.parse_route(funnel(), "c" * 32)
    ledger = Ledger(core.store)
    ledger.commit(State(1, (stored,)), "import")
    stub, runtime = TailscaleStub(entry(8443, True)), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))

    def started(plan: Any, record: Any) -> None:
        with core.store.atomic():
            record()

    def audited(plan: Any, run: Any) -> Applied:
        with core.store.atomic():
            run()
        raise KeyboardInterrupt  # arrives right after COMMIT

    hooks = Hooks(lambda p: None, started, audited, lambda p, c: None)
    with pytest.raises(KeyboardInterrupt):
        service.apply(
            Change("remove_route", route_id="c" * 32),
            1,
            plan=None,
            acknowledge=True,
            actor="operator:cli",
            hooks=hooks,
        )
    assert ledger.current().routes == ()
    assert not funnel_live(stub)  # the world matches the committed state
    assert ledger.pending_intents() == []
    assert ledger.status().frozen_reason is None


def test_a_failed_commit_on_the_command_line_is_audited(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    original = Ledger.commit

    def boom(self: Ledger, new: State, by: str) -> None:
        raise ValueError("commit")

    Ledger.commit = boom  # type: ignore[method-assign]
    try:
        with pytest.raises(ValueError, match="commit"):
            service.apply_as_operator(Change("save_route", funnel()), acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    rows = [(e.actor, e.outcome) for e in core.audit.entries()]
    assert rows == [("operator:cli", "ok"), ("operator:cli", "failed")]  # started, then failed


def test_a_restore_that_fails_after_a_failed_commit_is_audited_too(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    service = Service(core, settings_for(stub, runtime))
    original = Ledger.commit

    def swap(self: Ledger, new: State, by: str) -> None:
        stub.drop(8443)
        stub.put(entry(8443, True, backend=9999))  # a foreign entry: the undo cannot finish
        raise ValueError("commit")

    Ledger.commit = swap  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeFailure):
            service.apply_as_operator(PUBLIC_ROUTE, acknowledge=True)
    finally:
        Ledger.commit = original  # type: ignore[method-assign]
    last = core.audit.entries()[-1]
    assert (last.actor, last.outcome) == ("operator:cli", "failed")


def test_health_and_status_report_an_unfinished_change(core: Core) -> None:
    stub, runtime = TailscaleStub(), FakeRuntime()
    crash_during_apply(core, stub, runtime)
    service = Service(core, settings_for(stub, runtime))
    health = service.health()
    assert health.status is Status.DOWN
    assert health.reason == "an unfinished change waits for recovery"
    assert service.status()["pending_changes"] == 1


def test_a_command_line_without_caddy_changes_nothing_while_a_change_is_pending(
    core: Core,
) -> None:
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    before = stub.snapshot()
    service = Service(core, Settings(edge=stub, lock_wait=0.3))
    with pytest.raises(SystemProblem):
        service.apply_as_operator(LOCAL, acknowledge=False)
    assert stub.calls == [c for c in stub.calls if c[-1] != "off"]  # nothing switched off
    assert stub.snapshot() == before
    assert Ledger(core.store).status().frozen_reason is None  # not half-recovered, not paused


def test_a_change_between_the_two_snapshots_of_a_discard_is_a_conflict(core: Core) -> None:
    stub = TailscaleStub(entry(8443, True))
    mapping = model.ingress((model.parse_route(funnel(), "c" * 32),))[0]
    original = stub.snapshot
    reads: list[int] = []

    def changing() -> dict[str, Any]:
        reads.append(1)
        doc = original()
        if len(reads) == 2:  # the second reading (inside the switch-off) sees a new entry
            stub.drop(8443)
            stub.put(entry(8443, True, backend=9999))
            return original()
        return doc

    stub.snapshot = changing  # type: ignore[method-assign]
    with pytest.raises(RuntimeFailure) as problem:
        stub.discard(mapping)
    assert problem.value.code == "edge_conflict"


def test_a_start_that_fails_late_leaves_no_caddy_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = build_core(tmp_path / "d", system_settings=Settings())
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    made: list[Any] = []
    start = CaddyRuntime.start

    def starts(self: CaddyRuntime, state: Any) -> bool:
        done = start(self, state)
        made.append(self.process)
        return done

    def busy(self: Service, intents: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(CaddyRuntime, "start", starts)
    monkeypatch.setattr(Service, "_close_intents", busy)
    with pytest.raises(sqlite3.OperationalError):
        Service(core, stand_in(tmp_path, stub)).start_runtime()
    (process,) = made
    assert process.poll() is not None
    core.store.close()


def test_routes_that_do_not_load_at_the_start_leave_the_safe_ones_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = build_core(tmp_path / "d", system_settings=Settings())
    stub = TailscaleStub()
    crash_during_apply(core, stub, FakeRuntime())
    service = Service(core, stand_in(tmp_path, stub))
    monkeypatch.setattr(service, "_safe_state", lambda edge, state: State(state.revision, ()))
    monkeypatch.setattr(service, "_final_state", lambda state, found: State(99, ()))

    def down(self: CaddyRuntime, document: Any) -> None:
        raise RuntimeFailure("runtime_down")

    monkeypatch.setattr(CaddyRuntime, "load", down)
    runtime = service.start_runtime()
    assert runtime is not None
    try:
        assert runtime.process is not None
        assert runtime.process.poll() is None
        assert service.ledger.pending_intents()
        assert service.ledger.status().frozen_reason == "unfinished_change"
    finally:
        runtime.stop()
        core.store.close()
