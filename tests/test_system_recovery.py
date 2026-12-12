"""The system domain after a crash and under concurrency: the start reads the routes under the
apply lock, an announced change that never finished is undone from the store, and a failed
recovery pauses changes. Caddy and Tailscale are fakes; synthetic data only."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fake_tailscale import HOST, TailscaleStub, entry
from test_system_api import NOW, FakeRuntime, funnel

from mvd.app import build_core
from mvd.core.context import Core
from mvd.system import model
from mvd.system.errors import RuntimeFailure, StateError
from mvd.system.model import Change, State
from mvd.system.runtime import CaddyRuntime
from mvd.system.service import RECOVERY_ACTOR, Service, Settings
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
    stub.wrong_result = True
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

    def broken(self: Service, intents: Any) -> None:
        raise OSError("tailscale")

    monkeypatch.setattr(Service, "_undo_intents", broken)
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
