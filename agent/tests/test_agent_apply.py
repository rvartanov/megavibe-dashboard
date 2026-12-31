"""mvd-agent applies MVD's file for its machine: write, validate, reload, check, roll back.
A fake caddy program stands in for the real one. Synthetic data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mvd_agent.apply import Applier, revision_of


def file_for(revision: int, *hosts: str) -> str:
    body = "".join(f"\n{h} {{\n\trespond 200\n}}\n" for h in hosts)
    return f"# Managed by MVD: changes here are overwritten. Revision {revision}.\n{body}"


def desired(revision: int, *hosts: str) -> dict[str, Any]:
    return {
        "machine": "server-a",
        "revision": revision,
        "file": file_for(revision, *hosts),
        "routes": [{"domain": h} for h in hosts],
    }


class FakeCaddy:
    """Records the commands; the managed file decides what the running config serves."""

    def __init__(self, managed: Path) -> None:
        self.managed = managed
        self.calls: list[str] = []
        self.fail: set[str] = set()
        self.serving: list[str] = []
        self.hide = False
        self.down: set[str] = set()
        self.probed: list[str] = []

    def probe(self, route: dict[str, Any]) -> bool:
        self.probed.append(route["domain"])
        return route["domain"] not in self.down

    def run(self, argv: list[str]) -> tuple[int, str]:
        command = argv[1]
        self.calls.append(command)
        if command in self.fail:
            self.fail.discard(command)  # fail once, so the reload back works
            return 1, "refused"
        if command == "reload":
            text = self.managed.read_text() if self.managed.exists() else ""
            self.serving = [ln.split()[0] for ln in text.splitlines() if ln.endswith("{")]
        return 0, ""

    def config(self) -> dict[str, Any]:
        hosts = [] if self.hide else self.serving
        routes = [{"match": [{"host": [h]}], "handle": []} for h in hosts]
        return {"apps": {"http": {"servers": {"a": {"routes": routes}}}}}


@pytest.fixture
def world(tmp_path: Path) -> tuple[Applier, FakeCaddy]:
    folder = tmp_path / "mvd.d"
    folder.mkdir()
    managed = folder / "mvd.caddy"
    fake = FakeCaddy(managed)
    applier = Applier(
        managed=managed,
        caddyfile=tmp_path / "Caddyfile",
        caddy="caddy",
        admin="http://127.0.0.1:2019",
        run=fake.run,
        running=fake.config,
        probe=fake.probe,
    )
    return applier, fake


def go(applier: Applier, wanted: dict[str, Any]) -> Any:
    """One poll whose result MVD receives."""
    result = applier.step(wanted)
    applier.delivered()
    return result


def test_a_new_revision_is_written_validated_reloaded_and_checked(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    assert go(applier, desired(0)) is None  # nothing managed yet
    assert not applier.managed.exists()
    assert go(applier, desired(1, "app.example.test")) == (1, True, None)
    assert fake.calls == ["validate", "reload"]
    assert revision_of(applier.managed.read_text()) == 1
    assert applier.managed.stat().st_mode & 0o777 == 0o644
    # The same revision again: nothing to do, nothing to report.
    assert go(applier, desired(1, "app.example.test")) is None
    assert fake.calls == ["validate", "reload"]
    assert list(applier.managed.parent.iterdir()) == [applier.managed]  # no leftovers


@pytest.mark.parametrize(
    ("broken", "code", "calls"),
    [
        ("validate", "caddy_invalid", ["validate"]),
        ("reload", "reload_failed", ["validate", "reload", "reload"]),
    ],
)
def test_a_failure_puts_the_old_file_back(
    world: tuple[Applier, FakeCaddy], broken: str, code: str, calls: list[str]
) -> None:
    applier, fake = world
    go(applier, desired(1, "app.example.test"))
    fake.calls.clear()
    fake.fail.add(broken)
    assert go(applier, desired(2, "app.example.test", "new.example.test")) == (2, False, code)
    assert fake.calls == calls
    assert revision_of(applier.managed.read_text()) == 1
    # The failed revision is not tried again by this run.
    assert go(applier, desired(2, "app.example.test", "new.example.test")) is None


def test_a_reload_that_does_not_serve_the_hosts_is_rolled_back(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    fake.hide = True
    assert go(applier, desired(1, "app.example.test")) == (1, False, "check_failed")
    assert not applier.managed.exists()  # there was no file before
    assert fake.calls == ["validate", "reload", "reload"]


def test_a_foreign_file_is_never_overwritten(world: tuple[Applier, FakeCaddy]) -> None:
    applier, fake = world
    applier.managed.write_text("example.test {\n\trespond 200\n}\n")
    assert go(applier, desired(1, "app.example.test")) == (1, False, "managed_foreign")
    assert applier.managed.read_text().startswith("example.test")
    assert fake.calls == []
    assert go(applier, desired(1, "app.example.test")) is None  # said once


def test_a_file_without_the_matching_header_or_too_big_is_refused(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    wrong = {**desired(3), "file": file_for(2)}
    assert go(applier, wrong) == (3, False, "file_invalid")
    huge = {**desired(4), "file": file_for(4) + "#" * (300 * 1024)}
    assert go(applier, huge) == (4, False, "file_invalid")
    assert fake.calls == []
    assert go(applier, {"revision": "x"}) is None


def test_a_file_found_on_disk_is_checked_before_it_counts(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    assert go(applier, desired(5, "app.example.test")) == (5, True, None)
    assert fake.calls == ["validate", "reload"]
    assert go(applier, desired(5, "app.example.test")) is None
    assert fake.calls == ["validate", "reload"]


def test_a_half_done_apply_from_an_earlier_run_is_reported_as_failed(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    fake.fail.add("validate")
    assert go(applier, desired(5, "app.example.test")) == (5, False, "caddy_invalid")


def test_a_result_is_sent_again_until_mvd_has_it(world: tuple[Applier, FakeCaddy]) -> None:
    applier, fake = world
    first = applier.step(desired(1, "app.example.test"))
    assert first == (1, True, None)
    # The POST was lost: the same result comes back, nothing is applied twice.
    assert applier.step(desired(1, "app.example.test")) == first
    assert fake.calls == ["validate", "reload"]
    applier.delivered()
    assert applier.step(desired(1, "app.example.test")) is None


def test_a_changed_route_that_does_not_answer_is_rolled_back(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    go(applier, desired(1, "app.example.test"))
    assert fake.probed == ["app.example.test"]
    fake.down = {"app.example.test", "new.example.test"}
    # Only the changed route is asked; the one already in place is not.
    got = go(applier, desired(2, "app.example.test", "new.example.test"))
    assert got == (2, False, "check_failed")
    assert fake.probed == ["app.example.test", "new.example.test"]
    assert revision_of(applier.managed.read_text()) == 1


def test_a_broken_site_of_before_a_restart_does_not_block_the_next_change(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    fake.down = {"app.example.test"}
    assert go(applier, desired(5, "app.example.test")) == (5, False, "check_failed")
    # A new route that does not answer still goes back.
    fake.down.add("new.example.test")
    got = go(applier, desired(6, "app.example.test", "new.example.test"))
    assert got == (6, False, "check_failed")
    assert revision_of(applier.managed.read_text()) == 5
    fake.down.remove("new.example.test")
    got = go(applier, desired(7, "app.example.test", "new.example.test"))
    assert got == (7, True, None)


def test_routes_of_before_a_restart_that_caddy_does_not_serve_are_not_in_place(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    fake.hide = True
    fake.down = {"app.example.test"}
    assert go(applier, desired(5, "app.example.test")) == (5, False, "check_failed")
    fake.hide = False
    got = go(applier, desired(6, "app.example.test", "new.example.test"))
    assert got == (6, False, "check_failed")
    assert "app.example.test" in fake.probed


def test_a_change_made_while_the_agent_was_down_has_every_route_checked(
    world: tuple[Applier, FakeCaddy],
) -> None:
    """As the documentation says: what was there before is not known then."""
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    fake.down = {"app.example.test"}
    for revision in (6, 7):
        got = go(applier, desired(revision, "app.example.test", "new.example.test"))
        assert got == (revision, False, "check_failed")
    assert go(applier, desired(8, "new.example.test")) == (8, True, None)


@pytest.mark.parametrize("broken", ["validate", "reload"])
def test_a_file_of_before_a_restart_that_does_not_load_vouches_for_nothing(
    world: tuple[Applier, FakeCaddy], broken: str
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    fake.fail.add(broken)
    fake.down = {"app.example.test"}
    assert go(applier, desired(5, "app.example.test"))[1] is False
    assert go(applier, desired(6, "app.example.test")) == (6, False, "check_failed")


def test_the_probe_waits_for_a_local_certificate_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from mvd_agent import apply

    answers: list[bool | None] = [None, None, False]
    monkeypatch.setattr(apply, "_probe_once", lambda route: answers.pop(0))
    # The certificate comes a moment after the reload; then the dead service shows.
    assert apply.probe_route({"domain": "app.example.test", "access": "local_https"}) is False
    assert answers == []
    # An ACME certificate may take long: no waiting, and not counted as broken.
    answers[:] = [None, False]
    assert apply.probe_route({"domain": "app.example.test", "access": "public"}) is True
    assert answers == [False]
    # One that never comes is no proof that the service is down.
    monkeypatch.setattr(apply, "LOCAL_CERT_WAIT", 0.0)
    answers[:] = [None]
    assert apply.probe_route({"domain": "app.example.test", "access": "local_https"}) is True


def test_the_probe_treats_only_a_down_service_as_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from mvd_agent import apply

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(502 if self.path.startswith("/down") else 404)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setitem(apply.PROBE_PORTS, "http", server.server_address[1])
        local = {"domain": "app.example.test", "access": "local_http"}
        assert apply.probe_route({**local, "path": "/"}) is True
        assert apply.probe_route({**local, "path": "/down"}) is False
    finally:
        server.shutdown()
        server.server_close()
    assert apply.probe_route({"domain": "app.example.test", "access": "local_http"}) is False
