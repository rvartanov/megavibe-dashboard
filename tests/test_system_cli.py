"""``mvd system``: routes, preview, apply and rollback, and the start of the managed Caddy for
``mvd serve``. A stand-in program plays Caddy; synthetic data only."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_tailscale import TailscaleStub, entry

from mvd import cli
from mvd.app import build_core, start_system, system_settings_from
from mvd.core.context import Core
from mvd.core.domain import Status
from mvd.core.paths import InsecurePathError
from mvd.system import model
from mvd.system.errors import RuntimeFailure, SystemProblem
from mvd.system.model import State
from mvd.system.runtime import CaddyRuntime
from mvd.system.service import Service, Settings
from mvd.system.store import Ledger

FAKE_CADDY = Path(__file__).parent / "fake_caddy.py"
EN = {"MVD_LANG": "en"}
NL = {"MVD_LANG": "nl"}
NAME = ["--domain", "app.example.test", "--port", "8080", "--path", "/app"]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "MVD_SYSTEM_CADDY",
        "MVD_SYSTEM_TAILSCALE",
        "MVD_SYSTEM_DIR",
        "MVD_SYSTEM_PROXY_PORT",
        "MVD_SYSTEM_PUBLIC_HTTP_PORT",
        "MVD_SYSTEM_PUBLIC_HTTPS_PORT",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    path = tmp_path / "d"
    build_core(path).store.close()
    return path


@pytest.fixture
def running(data: Path) -> Iterator[CaddyRuntime]:
    """A stand-in Caddy that answers on the admin socket of this data directory."""
    runtime = CaddyRuntime(data / "system", FAKE_CADDY, 8780)
    runtime.start(State())
    yield runtime
    runtime.stop()


def run(*argv: str, env: dict[str, str] = EN) -> int:
    return cli.main(["system", *argv], env)


def audit(data: Path) -> list[tuple[str, str, str]]:
    core = build_core(data)
    try:
        return [(e.actor, e.action, e.outcome) for e in core.audit.entries()]
    finally:
        core.store.close()


def test_without_caddy_routes_can_be_read_and_nothing_can_change(
    data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("routes", "--data", str(data)) == cli.EXIT_OK
    out = capsys.readouterr()
    assert "No routes." in out.out
    assert "read, not changed" in out.err
    assert run("apply", "--data", str(data), *NAME, "--access", "local_http") == cli.EXIT_UNREADABLE
    assert "No Caddy is set up" in capsys.readouterr().err
    assert audit(data) == []


def test_preview_apply_list_and_go_back(
    data: Path, running: CaddyRuntime, capsys: pytest.CaptureFixture[str]
) -> None:
    caddy = ["--caddy", str(FAKE_CADDY)]
    common = ["--data", str(data), *caddy]
    assert run("preview", *common, *NAME, "--access", "local_http") == cli.EXIT_OK
    shown = capsys.readouterr().out
    assert "1 routes added or changed, 0 removed (revision 0 to 1)." in shown
    assert "Caddy checked this change" in shown
    assert audit(data) == []
    assert run("apply", *common, *NAME, "--access", "local_http") == cli.EXIT_OK
    assert "Applied: revision 1, 1 routes." in capsys.readouterr().out
    assert "127.0.0.1:8080" in (running.directory / "loaded.json").read_text()
    assert audit(data) == [("operator:cli", "system.route.apply", "ok")] * 2  # started, done
    assert run("routes", *common) == cli.EXIT_OK
    line = capsys.readouterr().out
    assert "This machine, plain" in line
    assert "http://app.example.test:8780/app" in line
    assert "http://127.0.0.1:8080" in line
    route_id = line.split()[0]
    assert (
        run(
            "apply",
            *common,
            "--domain",
            "app.example.test",
            "--port",
            "8081",
            "--path",
            "/app",
            "--id",
            route_id,
            "--access",
            "local_http",
        )
        == cli.EXIT_OK
    )
    assert "127.0.0.1:8081" in (running.directory / "loaded.json").read_text()
    capsys.readouterr()
    assert run("rollback", *common, "--preview") == cli.EXIT_OK
    assert "(revision 2 to 3)" in capsys.readouterr().out
    assert run("rollback", *common) == cli.EXIT_OK
    assert "127.0.0.1:8080" in (running.directory / "loaded.json").read_text()
    assert run("apply", *common, "--remove", route_id) == cli.EXIT_OK
    assert run("routes", *common) == cli.EXIT_OK
    assert "No routes." in capsys.readouterr().out.splitlines()[-1]


def test_a_public_change_needs_confirmation_and_is_audited_as_publishing(
    data: Path,
    running: CaddyRuntime,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MVD_SYSTEM_PUBLIC_HTTP_PORT", "18880")
    monkeypatch.setenv("MVD_SYSTEM_PUBLIC_HTTPS_PORT", "18843")
    args = [
        "--data",
        str(data),
        "--caddy",
        str(FAKE_CADDY),
        "--domain",
        "app.example.nl",
        "--port",
        "8080",
        "--access",
        "public",
    ]
    assert run("apply", *args) == cli.EXIT_UNREADABLE
    assert "Confirm first that this changes what the public can reach." in capsys.readouterr().err
    assert audit(data) == []
    assert run("apply", *args, "--confirm-public") == cli.EXIT_OK
    assert audit(data) == [("operator:cli", "system.route.publish", "ok")] * 2  # started, done
    assert "0.0.0.0:18843" in (running.directory / "loaded.json").read_text()


def test_messages_come_in_dutch_too(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("apply", "--data", str(data), "--remove", "0" * 32, env=NL) == cli.EXIT_UNREADABLE
    assert "Er is geen Caddy ingesteld" in capsys.readouterr().err
    assert run("apply", "--data", str(data), env=NL) == cli.EXIT_UNREADABLE
    assert "Zeg wat verandert" in capsys.readouterr().err


def test_a_bad_setting_is_a_message_not_a_traceback(
    data: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MVD_SYSTEM_PROXY_PORT", "80")
    assert run("routes", "--data", str(data)) == cli.EXIT_UNREADABLE
    assert "A system setting is not valid" in capsys.readouterr().err


def test_serve_takes_the_system_options() -> None:
    parser = cli.build_parser("en")
    args = parser.parse_args(
        ["serve", "--data", "d", "--system-caddy", "/opt/caddy", "--system-tailscale", "/opt/ts"]
    )
    assert (args.system_caddy, args.system_tailscale) == (Path("/opt/caddy"), Path("/opt/ts"))


def test_settings_come_from_the_environment_and_a_flag_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MVD_SYSTEM_CADDY", "/from/env")
    monkeypatch.setenv("MVD_SYSTEM_PROXY_PORT", "9100")
    monkeypatch.setenv("MVD_SYSTEM_PUBLIC_HTTP_PORT", "9200")
    monkeypatch.setenv("MVD_SYSTEM_PUBLIC_HTTPS_PORT", "9201")
    settings = system_settings_from()
    assert (settings.caddy, settings.proxy_port, settings.public_https_port) == (
        Path("/from/env"),
        9100,
        9201,
    )
    assert system_settings_from(Path("/flag")).caddy == Path("/flag")
    monkeypatch.delenv("MVD_SYSTEM_PUBLIC_HTTPS_PORT")
    with pytest.raises(SystemProblem):  # only one public port
        system_settings_from()


# -- the start of the managed Caddy (mvd serve) -------------------------------------------------


class DriftedEdge:
    """Tailscale as it is after someone changed an entry outside MVD."""

    def plan(
        self, old: State, new: State
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        raise RuntimeFailure("tailscale_drift")

    def change(self, mapping: dict[str, object], on: bool) -> None:
        raise AssertionError("nothing may be changed")

    def owned_now(self, mapping: dict[str, object]) -> bool:
        return False

    def contradicted_ports(self, mappings: list[dict[str, object]]) -> set[int]:
        return {int(str(m["edge_port"])) for m in mappings}

    def discard(self, mapping: dict[str, object]) -> None:
        raise AssertionError("nothing may be changed")

    def orphans(self, state: State) -> list[int]:
        return []


def stored(core: Core) -> None:
    funnel = model.parse_route(
        {
            "domain": "node-a.tail-example.ts.net",
            "port": 9520,
            "access": "funnel",
            "edge_port": 8443,
        },
        "b" * 32,
    )
    Ledger(core.store).commit(State(1, (funnel,)), "import")


def test_start_loads_the_stored_routes_and_adopts_a_running_caddy(tmp_path: Path) -> None:
    settings = Settings(caddy=FAKE_CADDY, directory=tmp_path / "s", proxy_port=8780)
    core = build_core(tmp_path / "d", system_settings=settings)
    try:
        route = model.parse_route(
            {"domain": "app.example.test", "port": 8080, "access": "local_http"}, "a" * 32
        )
        Ledger(core.store).commit(State(1, (route,)), "import")
        handle = start_system(core, settings)
        assert handle is not None
        try:
            loaded = (tmp_path / "s" / "loaded.json").read_text()
            assert "127.0.0.1:8080" in loaded
            assert Service(core, settings).health().status is Status.OK
            assert start_system(core, settings) is None  # adopted: nothing to stop later
        finally:
            handle.stop()
        assert Service(core, settings).health().status is Status.DOWN
    finally:
        core.store.close()


def test_a_tailscale_entry_changed_outside_pauses_changes_and_starts_without_routes(
    tmp_path: Path,
) -> None:
    settings = Settings(caddy=FAKE_CADDY, directory=tmp_path / "s", edge=DriftedEdge())
    core = build_core(tmp_path / "d", system_settings=settings)
    try:
        stored(core)
        handle = start_system(core, settings)
        assert handle is not None
        try:
            assert "9520" not in (tmp_path / "s" / "loaded.json").read_text()
            service = Service(core, settings)
            assert service.status()["last_apply"]["frozen"] is True
            assert service.health().status is Status.DOWN
        finally:
            handle.stop()
        # A later start that finds Tailscale as expected continues.
        calm = Settings(caddy=FAKE_CADDY, directory=tmp_path / "s", edge=_QuietEdge())
        again = start_system(core, calm)
        assert again is not None
        try:
            assert Service(core, calm).status()["last_apply"]["frozen"] is False
            assert "9520" in (tmp_path / "s" / "loaded.json").read_text()
        finally:
            again.stop()
    finally:
        core.store.close()


class _QuietEdge(DriftedEdge):
    def plan(
        self, old: State, new: State
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        return [], []


def test_start_does_nothing_without_a_caddy(tmp_path: Path) -> None:
    settings = Settings()
    core = build_core(tmp_path / "d", system_settings=settings)
    try:
        assert start_system(core, settings) is None
    finally:
        core.store.close()


# -- review fixes: reconciling Tailscale at start -----------------------------------------------


def start_with(
    tmp_path: Path,
    edge: TailscaleStub | None,
    *,
    frozen: str | None = None,
    routes: tuple[model.Route, ...] = (),
) -> tuple[Core, Settings, str]:
    settings = Settings(caddy=FAKE_CADDY, directory=tmp_path / "s", edge=edge)
    core = build_core(tmp_path / "d", system_settings=settings)
    ledger = Ledger(core.store)
    if routes:
        ledger.commit(State(1, routes), "import")
    ledger.set_frozen(frozen)
    handle = start_system(core, settings)
    assert handle is not None
    handle.stop()
    return core, settings, (tmp_path / "s" / "loaded.json").read_text()


def one(port: int, access: str, rid: str, **more: object) -> model.Route:
    values = {"domain": "node-a.tail-example.ts.net", "port": port, "access": access} | more
    return model.parse_route(values, rid * 32)


def frozen_reason(core: Core) -> str | None:
    return Ledger(core.store).status().frozen_reason


def test_an_entry_of_ours_that_no_route_accounts_for_pauses_changes(tmp_path: Path) -> None:
    core, _, _ = start_with(tmp_path, TailscaleStub(entry(8443, True)))
    try:
        assert frozen_reason(core) == "edge_orphan"
    finally:
        core.store.close()


def test_a_foreign_entry_and_a_clean_status_do_not_pause(tmp_path: Path) -> None:
    core, _, _ = start_with(tmp_path, TailscaleStub(entry(10000, True, backend=7000)))
    try:
        assert frozen_reason(core) is None
    finally:
        core.store.close()


def test_a_failed_restore_stays_while_an_orphan_remains(tmp_path: Path) -> None:
    core, _, _ = start_with(tmp_path, TailscaleStub(entry(8443, True)), frozen="restore_failed")
    try:
        assert frozen_reason(core) == "restore_failed"
    finally:
        core.store.close()


def test_a_failed_restore_stays_when_tailscale_cannot_be_read(tmp_path: Path) -> None:
    stub = TailscaleStub()
    stub.unreadable = True
    core, _, _ = start_with(tmp_path, stub, frozen="restore_failed")
    try:
        assert frozen_reason(core) == "restore_failed"
    finally:
        core.store.close()


@pytest.mark.parametrize("reason", ["edge_orphan", "edge_mismatch"])
def test_an_edge_pause_stays_when_tailscale_cannot_be_read(tmp_path: Path, reason: str) -> None:
    stub = TailscaleStub()
    stub.unreadable = True
    core, _, _ = start_with(tmp_path, stub, frozen=reason)
    try:
        assert frozen_reason(core) == reason
    finally:
        core.store.close()


def test_a_failed_restore_is_lifted_when_the_entries_match_the_routes_exactly(
    tmp_path: Path,
) -> None:
    funnel = one(9520, "funnel", "a", edge_port=8443)
    stub = TailscaleStub(entry(8443, True))
    core, _, _ = start_with(tmp_path, stub, frozen="restore_failed", routes=(funnel,))
    try:
        assert frozen_reason(core) is None
    finally:
        core.store.close()


def test_a_failed_restore_stays_when_the_entries_do_not_match(tmp_path: Path) -> None:
    funnel = one(9520, "funnel", "a", edge_port=8443)
    core, _, _ = start_with(tmp_path, TailscaleStub(), frozen="restore_failed", routes=(funnel,))
    try:
        assert frozen_reason(core) == "restore_failed"
    finally:
        core.store.close()


def test_an_edge_mismatch_drops_only_the_tailscale_routes(tmp_path: Path) -> None:
    local = one(8080, "local_http", "b", path="/app")
    funnel = one(9520, "funnel", "a", edge_port=8443)
    core, _, loaded = start_with(tmp_path, TailscaleStub(), routes=(local, funnel))
    try:
        assert frozen_reason(core) == "edge_mismatch"
        assert "127.0.0.1:8080" in loaded  # the route on this machine keeps serving
        assert "9520" not in loaded
    finally:
        core.store.close()


# -- review fixes: the server comes up when the runtime does not --------------------------------


@pytest.mark.parametrize("error", [OSError("no"), InsecurePathError("mode")])
def test_serve_comes_up_when_the_system_runtime_cannot_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    import uvicorn

    import mvd.app

    def broken(core: Core, settings: Settings) -> None:
        raise error

    started: list[bool] = []
    monkeypatch.setattr(mvd.app, "start_system", broken)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append(True))
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin"], EN) == cli.EXIT_OK
    code = cli.main(["serve", "--data", str(data), "--system-caddy", str(FAKE_CADDY)], EN)
    assert code == cli.EXIT_OK
    assert started == [True]
    assert "does not answer" in capsys.readouterr().err


# -- stopping the server (found with a real Tailscale, #14) ------------------------------------


def test_sigterm_stops_the_caddy_that_serve_started(tmp_path: Path) -> None:
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin"], EN) == cli.EXIT_OK
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    args = ["serve", "--data", str(data), "--port", str(port), "--system-caddy", str(FAKE_CADDY)]
    code = f"import sys; from mvd import cli; sys.exit(cli.main({args!r}))"
    server = subprocess.Popen([sys.executable, "-c", code], env={**os.environ, **EN})
    runtime = CaddyRuntime(data / "system", FAKE_CADDY, 8780)
    try:
        for _ in range(300):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            assert server.poll() is None
            time.sleep(0.1)
        assert runtime.ping()
        server.send_signal(signal.SIGTERM)
        assert server.wait(timeout=30) == cli.EXIT_OK
        assert not runtime.ping()
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
