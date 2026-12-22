"""The system domain without the app: route rules, the Caddy configuration, Tailscale ownership,
discovery and the managed Caddy (against a stand-in program). Synthetic data only."""

from __future__ import annotations

import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fake_tailscale import TailscaleStub, entry

from mvd.system import discovery, edge, model
from mvd.system.errors import MESSAGES, RouteError, RuntimeFailure
from mvd.system.model import Change, State
from mvd.system.runtime import CaddyRuntime, expiry_state

FAKE_CADDY = Path(__file__).parent / "fake_caddy.py"


def values(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "domain": "app.example.test",
        "path": "/app",
        "port": 8080,
        "transport": "http",
        "access": "local_http",
    }
    return base | overrides


def save(state: State, **overrides: Any) -> State:
    return model.propose(state, Change("save_route", values(**overrides)))


# -- route rules --------------------------------------------------------------------------


def test_create_update_and_remove_leave_the_old_state_alone() -> None:
    old = State()
    state = save(old, domain="App.Example.Test")
    assert old == State()
    assert state.revision == 1
    route = state.routes[0]
    assert route.domain == "app.example.test"
    assert len(route.id) == 32
    edited = model.propose(state, Change("save_route", values(id=route.id, path="/new", port=4000)))
    assert state.routes[0].path == "/app"
    assert (edited.routes[0].id, edited.routes[0].port) == (route.id, 4000)
    final = model.propose(edited, Change("remove_route", route_id=route.id))
    assert final.routes == ()
    assert final.revision == 3
    with pytest.raises(RouteError) as problem:
        model.propose(final, Change("remove_route", route_id=route.id))
    assert problem.value.code == "route_unknown"


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("domain", "*.example.test"),
        ("domain", "site.test\nother"),
        ("domain", "x.test:90"),
        ("domain", "https://app.example.test"),
        ("domain", "127.0.0.1"),
        ("domain", "[::1]"),
        ("domain", "app...test"),
        ("domain", "site.test."),
        ("domain", "{http.request.host}"),
        ("path", "/api*"),
        ("path", "/a/%2f"),
        ("path", "/a/.."),
        ("path", "/a//b"),
        ("path", "/a/"),
        ("path", "/a?q=1"),
        ("path", "/\na"),
        ("path", "/a/{x}"),
        ("path", "/a\\b"),
        ("port", 0),
        ("port", 65536),
        ("port", "80"),
        ("port", True),
        ("transport", "ftp"),
        ("transport", "https\n"),
        ("access", "internet"),
        ("access", "local"),
    ],
)
def test_injection_and_wildcards_are_refused(field: str, bad: object) -> None:
    with pytest.raises(RouteError):
        save(State(), **{field: bad})


def test_a_route_id_must_be_a_route_id() -> None:
    for bad in ("../secret", "{x}", "abc"):
        with pytest.raises(RouteError) as problem:
            model.propose(State(), Change("remove_route", route_id=bad))
        assert problem.value.code == "route_id_invalid"


def test_duplicates_ignore_the_case_of_the_path() -> None:
    state = save(State(), path="/a/B")
    with pytest.raises(RouteError) as problem:
        save(state, path="/A/b", port=4353)
    assert problem.value.code == "route_duplicate"
    assert len(save(state, path="/a/Bee").routes) == 2


def test_tailnet_and_funnel_have_their_own_ports() -> None:
    state = save(State())
    state = save(state, access="tailnet", edge_port=8445, path="/tail")
    state = save(state, access="funnel", edge_port=8443, path="/public")
    assert [e["backend_port"] for e in model.ingress(state.routes)] == [28443, 28445]
    assert [r.tls for r in state.routes] == ["off", "tailscale", "tailscale"]
    assert [r.public for r in state.routes] == [False, False, True]
    for bad in (
        {"access": "funnel", "edge_port": 443},
        {"access": "tailnet", "edge_port": 8443, "path": "/clash"},
        {"access": "tailnet", "edge_port": 65535},
        {"access": "local_http", "edge_port": 8444},
        {"access": "tailnet", "edge_port": None},
    ):
        with pytest.raises(RouteError):
            save(state, **bad)


def test_a_service_port_cannot_be_a_port_caddy_listens_on() -> None:
    with pytest.raises(RouteError) as problem:
        save(save(State(), access="funnel", edge_port=8443), port=28443, path="/x")
    assert problem.value.code == "port_reserved"
    with pytest.raises(RouteError) as problem:
        save(State(), port=2019)
    assert problem.value.code == "admin_port"
    state = save(State(), port=18421)
    with pytest.raises(RouteError) as problem:
        model.render_caddy(state.routes, 18421)
    assert problem.value.code == "port_reserved"


def test_direct_public_needs_a_public_name_and_the_installation_ports() -> None:
    for name in ("local", "app.example.test", "app.example.org", "127.0.0.1", "app.home.arpa"):
        with pytest.raises(RouteError):
            save(State(), domain=name, access="public")
    state = save(State(), domain="app.example.nl", access="public")
    with pytest.raises(RouteError) as problem:
        model.render_caddy(state.routes, 18421)
    assert problem.value.code == "public_not_enabled"
    with pytest.raises(RouteError):
        model.render_caddy(state.routes, 18421, public_http_port=18880, public_https_port=18880)
    internal = save(State(), domain="app.example.nl", access="local_https")
    with pytest.raises(RouteError) as problem:
        save(internal, domain="app.example.nl", access="public", path="/other")
    assert problem.value.code == "tls_conflict"


def test_exposed_means_a_route_that_is_new_or_changed_and_public() -> None:
    private = save(State())
    assert not model.exposed(State(), private)
    public = save(private, access="funnel", edge_port=8443, path="/p")
    assert model.exposed(private, public)
    assert not model.exposed(public, public)
    edited = model.propose(
        public,
        Change(
            "save_route",
            values(id=public.routes[1].id, access="funnel", edge_port=8443, path="/p", port=9000),
        ),
    )
    assert model.exposed(public, edited)
    removed = model.propose(public, Change("remove_route", route_id=public.routes[1].id))
    assert not model.exposed(public, removed)


def test_every_problem_code_has_a_text_in_both_languages() -> None:
    from mvd.core import i18n

    for code in MESSAGES:
        for lang in ("en", "nl"):
            assert f"system.error.{code}" in i18n.catalogue(lang), code


# -- the Caddy configuration ------------------------------------------------------------------


def test_local_routes_are_ordered_by_path_length_and_end_in_a_404() -> None:
    state = State()
    for path in ("/", "/api", "/api/v2"):
        state = save(state, path=path, transport="https")
    config = model.render_caddy(state.routes, 18421)
    server = config["apps"]["http"]["servers"]["local"]
    assert "admin" not in config
    assert server["listen"] == ["127.0.0.1:18421"]
    paths = [r["match"][0]["path"] for r in server["routes"][:-1]]
    assert paths == [["/api/v2", "/api/v2/*"], ["/api", "/api/*"], ["/*"]]
    for route in server["routes"][:-1]:
        assert route["match"][0]["host"] == ["app.example.test"]
        handler = route["handle"][0]
        assert handler["upstreams"] == [{"dial": "127.0.0.1:8080"}]
        assert handler["transport"] == {"protocol": "http", "tls": {}}
    assert server["routes"][-1]["handle"][0]["status_code"] == "404"


def test_tailscale_routes_get_isolated_loopback_listeners() -> None:
    state = save(State())
    state = save(state, access="tailnet", edge_port=8445, path="/tail")
    state = save(state, access="funnel", edge_port=8443, path="/public")
    servers = model.render_caddy(state.routes, 18421)["apps"]["http"]["servers"]
    assert servers["edge_8443"]["listen"] == ["127.0.0.1:28443"]
    assert servers["edge_8443"]["routes"][0]["match"] == [{"path": ["/public", "/public/*"]}]
    assert servers["edge_8445"]["routes"][0]["match"] == [{"path": ["/tail", "/tail/*"]}]
    assert servers["local"]["routes"][0]["match"][0]["path"] == ["/app", "/app/*"]
    assert "tls_connection_policies" not in servers["edge_8443"]


def test_local_https_uses_the_own_authority_and_does_not_install_trust() -> None:
    state = save(State(), access="local_https")
    config = model.render_caddy(state.routes, 18421)
    servers = config["apps"]["http"]["servers"]
    assert servers["local"]["routes"][0].get("match") is None  # only the closing 404
    assert servers["local_https"]["listen"] == ["127.0.0.1:18422"]
    assert servers["local_https"]["strict_sni_host"] is True
    assert config["apps"]["tls"]["automation"]["policies"] == [
        {"subjects": ["app.example.test"], "issuers": [{"module": "internal"}]}
    ]
    assert config["apps"]["pki"]["certificate_authorities"]["local"]["install_trust"] is False
    both = save(state, domain="app.example.nl", access="public")
    with pytest.raises(RouteError) as problem:  # the local HTTPS listener is port + 1
        model.render_caddy(both.routes, 18421, public_http_port=18422, public_https_port=18423)
    assert problem.value.code == "ports_clash"


def test_direct_public_listens_on_all_interfaces_only_with_the_installation_ports() -> None:
    state = save(State(), domain="app.example.nl", access="public")
    config = model.render_caddy(
        state.routes, 18421, public_http_port=18880, public_https_port=18843
    )
    servers = config["apps"]["http"]["servers"]
    assert servers["local"]["listen"] == ["127.0.0.1:18421"]
    assert servers["public_https"]["listen"] == ["0.0.0.0:18843"]
    assert servers["public_http"]["listen"] == ["0.0.0.0:18880"]
    assert servers["public_http"]["routes"][0]["handle"][0]["headers"]["Location"] == [
        "https://app.example.nl{http.request.uri}"
    ]
    assert config["apps"]["tls"]["automation"]["policies"][0]["issuers"][0]["module"] == "acme"
    assert model.ingress(state.routes) == []


def test_the_diff_shows_what_changes() -> None:
    new = save(State())
    text = model.diff(State(), new)
    assert text.startswith("--- active")
    assert '+    "domain": "app.example.test"' in text


# -- Tailscale ------------------------------------------------------------------------------


def serve_status(port: int, backend: int, public: bool = False) -> dict[str, Any]:
    name = f"node-a.tail-example.ts.net:{port}"
    return {
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {name: {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{backend}"}}}},
        "AllowFunnel": {name: True} if public else {},
    }


class ScriptedEdge(edge.Edge):
    """The real planning code over scripted answers."""

    def __init__(self, *snapshots: dict[str, Any]) -> None:
        super().__init__()
        self.snapshots = list(snapshots)
        self.calls: list[list[str]] = []

    def snapshot(self) -> dict[str, Any]:
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]

    def hostname(self) -> str:
        return "node-a.tail-example.ts.net"

    def run(self, args: list[str]) -> bytes:
        self.calls.append(args)
        return b""


def funnel_state(domain: str = "node-a.tail-example.ts.net") -> State:
    return save(State(), domain=domain, path="/", port=9520, access="funnel", edge_port=8443)


def test_a_port_that_is_already_used_is_not_taken_over() -> None:
    taken = {"Foreground": {"session": serve_status(8443, 9400)}}
    with pytest.raises(RuntimeFailure) as problem:
        ScriptedEdge(taken).plan(State(), funnel_state())
    assert problem.value.code == "tailscale_port_used"


def test_a_wrong_name_and_an_entry_changed_outside_are_refused() -> None:
    drifted = serve_status(8443, 7643, True)
    with pytest.raises(RuntimeFailure) as wrong_name:
        ScriptedEdge(drifted).plan(State(), funnel_state("elsewhere.example.test"))
    assert wrong_name.value.code == "tailscale_name"
    with pytest.raises(RuntimeFailure) as foreign:
        ScriptedEdge(drifted).plan(funnel_state(), State())
    assert foreign.value.code == "tailscale_drift"


def test_a_change_touches_exactly_the_chosen_port_and_checks_the_result() -> None:
    mapping = model.ingress(funnel_state().routes)[0]
    good = serve_status(8443, mapping["backend_port"], True)
    on = ScriptedEdge({}, good)
    on.change(mapping, True)
    assert on.calls == [["funnel", "--bg", "--https=8443", "http://127.0.0.1:28443"]]
    off = ScriptedEdge(good, {})
    off.change(mapping, False)
    assert off.calls == [["funnel", "--https=8443", "off"]]
    never_confirmed = ScriptedEdge({}, {})
    with pytest.raises(RuntimeFailure) as problem:
        never_confirmed.change(mapping, True)
    assert problem.value.code == "tailscale_unconfirmed"
    replaced = ScriptedEdge({}, serve_status(8443, 9999, True))  # someone else's entry after ours
    with pytest.raises(RuntimeFailure) as foreign:
        replaced.change(mapping, True)
    assert foreign.value.code == "edge_conflict"
    assert replaced.calls == [["funnel", "--bg", "--https=8443", "http://127.0.0.1:28443"]]


def test_without_a_tailscale_program_publishing_is_off() -> None:
    with pytest.raises(RuntimeFailure) as problem:
        edge.Edge().run(["status"])
    assert problem.value.code == "tailscale_off"
    # No Tailscale route, no Tailscale needed.
    assert edge.Edge().plan(State(), save(State())) == ([], [])


# -- discovery --------------------------------------------------------------------------------


def test_listeners_keep_no_process_ids_or_arguments() -> None:
    rows = discovery.parse_listeners(
        'LISTEN 0 64 127.0.0.1:8080 0.0.0.0:* users:(("app-a",pid=12345,fd=8))\n'
        "LISTEN 0 128 [fd11::2%testdial]:8443 [::]:* owners tagged weird\n"
        "LISTEN 0 4096 *:5353 *:*\n"
        "ESTAB 0 12 127.0.0.1:8000 127.0.0.1:5675\n"
        "LISTEN 0 64 127.0.0.1:99999 0.0.0.0:*\n"
        "tcp LISTEN 0 64 0.0.0.0:9000 0.0.0.0:*\n"
    )
    assert [(r["port"], r["bind"], r["process"], r["loopback"]) for r in rows] == [
        (5353, "*", None, True),
        (8080, "127.0.0.1", "app-a", True),
        (8443, "fd11::2%testdial", None, False),
        (9000, "0.0.0.0", None, True),  # noqa: S104 - a name in the output, nothing is bound
    ]
    assert "12345" not in str(rows)
    assert "weird" not in str(rows)


def test_discovery_without_ss_is_empty_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "SYSTEM_PATH", "/nonexistent")
    assert discovery.listeners() == ("unavailable", [])


# -- certificates -----------------------------------------------------------------------------


def test_expiry_states() -> None:
    now = datetime(2026, 12, 11, tzinfo=UTC)
    assert expiry_state(datetime(2026, 12, 10, tzinfo=UTC), now) == "expired"
    assert expiry_state(datetime(2026, 12, 20, tzinfo=UTC), now) == "expiring"
    assert expiry_state(datetime(2027, 3, 1, tzinfo=UTC), now) == "valid"


def test_certificates_say_how_https_is_managed(tmp_path: Path) -> None:
    state = save(State(), access="local_https")
    state = save(
        state, access="tailnet", edge_port=8445, path="/t", domain="node-a.tail-example.ts.net"
    )
    state = save(state, path="/plain", domain="plain.example.test")
    runtime = CaddyRuntime(tmp_path / "system", FAKE_CADDY, 18421)
    found = {c.domain: c for c in runtime.certificates(state.routes, datetime.now(UTC))}
    assert set(found) == {"app.example.test", "node-a.tail-example.ts.net"}  # plain http has none
    assert found["node-a.tail-example.ts.net"].state == "managed"
    assert found["app.example.test"].state in ("not_in_storage", "no_openssl")


def store_certificate(
    directory: Path, issuer: str, domain: str, start: datetime, end: datetime
) -> None:
    """A certificate for ``domain`` where Caddy keeps the ones of ``issuer``."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(end)
        .sign(key, hashes.SHA256())
    )
    folder = directory / "caddy-data/caddy/certificates" / issuer / domain
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{domain}.crt").write_bytes(made.public_bytes(serialization.Encoding.PEM))


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
@pytest.mark.parametrize(
    ("access", "lifetime", "left", "state"),
    [
        # Caddy's local authority gives certificates of 12 hours and renews at a third.
        ("local_https", timedelta(hours=12), timedelta(hours=11), "valid"),
        ("local_https", timedelta(hours=12), timedelta(hours=4), "valid"),
        ("local_https", timedelta(hours=12), timedelta(hours=1), "expiring"),
        ("local_https", timedelta(hours=12), timedelta(minutes=-1), "expired"),
        ("public", timedelta(days=6), timedelta(days=2), "valid"),
        ("public", timedelta(days=6), timedelta(hours=12), "expiring"),
        ("public", timedelta(days=90), timedelta(days=29), "valid"),
        ("public", timedelta(days=90), timedelta(days=13), "expiring"),
    ],
)
def test_a_stored_certificate_is_judged_by_its_own_lifetime(
    tmp_path: Path, access: str, lifetime: timedelta, left: timedelta, state: str
) -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    domain = "app.example.test" if access == "local_https" else "app.example.nl"
    runtime = CaddyRuntime(tmp_path / "system", FAKE_CADDY, 18421)
    issuer = "local" if access == "local_https" else "acme-v02.example.test-directory"
    store_certificate(runtime.directory, issuer, domain, now + left - lifetime, now + left)
    routes = save(State(), domain=domain, access=access).routes
    (found,) = runtime.certificates(routes, now)
    assert found.expires == now + left
    assert found.state == state


# -- the managed Caddy, against the stand-in program --------------------------------------------


@pytest.fixture
def runtime(tmp_path: Path) -> CaddyRuntime:
    return CaddyRuntime(tmp_path / "system", FAKE_CADDY, 18421)


def test_the_config_adds_a_private_admin_socket(runtime: CaddyRuntime) -> None:
    doc = runtime.config(save(State()))
    assert doc["admin"]["listen"] == f"unix/{runtime.directory}/admin.sock|0600"
    assert doc["admin"]["config"] == {"persist": False}


def test_validate_follows_the_caddy_verdict(
    runtime: CaddyRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = runtime.config(save(State()))
    runtime.validate(doc)
    monkeypatch.setenv("FAKE_CADDY_REJECT", "1")
    with pytest.raises(RuntimeFailure) as problem:
        runtime.validate(doc)
    assert problem.value.code == "caddy_rejected"


def test_start_load_adopt_and_stop(runtime: CaddyRuntime, tmp_path: Path) -> None:
    assert not runtime.ping()
    first = save(State())
    assert runtime.start(first) is True
    try:
        assert runtime.ping()
        assert runtime.directory.stat().st_mode & 0o077 == 0
        second = save(first, path="/two", port=8081)
        runtime.load(runtime.config(second))
        loaded = (runtime.directory / "loaded.json").read_text()
        assert "127.0.0.1:8081" in loaded
        # A second program that finds an answering Caddy adopts it and loads its routes.
        other = CaddyRuntime(runtime.directory, FAKE_CADDY, 18421)
        assert other.start(first) is False
        assert "127.0.0.1:8081" not in (runtime.directory / "loaded.json").read_text()
    finally:
        runtime.stop()
    assert not runtime.ping()


def test_a_missing_program_is_a_runtime_problem(tmp_path: Path) -> None:
    runtime = CaddyRuntime(tmp_path / "system", tmp_path / "no-such-caddy", 18421)
    with pytest.raises(RuntimeFailure) as problem:
        runtime.validate(runtime.config(State()))
    assert problem.value.code == "runtime_down"
    with pytest.raises(RuntimeFailure):
        runtime.load({})


def test_the_stand_in_is_executable() -> None:
    assert os.access(FAKE_CADDY, os.X_OK)
    assert sys.version_info >= (3, 11)


# -- review fixes -------------------------------------------------------------------------------


def test_removing_or_unpublishing_a_specific_public_route_is_publishing() -> None:
    both = save(State(), domain="site.example.nl", access="public", path="/", port=3000)
    both = save(both, domain="site.example.nl", access="public", path="/admin", port=4000)
    admin = next(r for r in both.routes if r.path == "/admin")
    removed = model.propose(both, Change("remove_route", route_id=admin.id))
    assert model.exposed(both, removed)  # /admin would fall through to the service on /
    hidden = model.propose(
        both,
        Change(
            "save_route", values(id=admin.id, domain="site.example.nl", path="/admin", port=4000)
        ),
    )
    assert hidden.by_id()[admin.id].access == "local_http"
    assert model.exposed(both, hidden)
    # The last public route of a host going away exposes nothing; another host is unaffected.
    other = save(both, domain="other.example.nl", access="public", path="/x", port=5000)
    x = next(r for r in other.routes if r.domain == "other.example.nl")
    assert not model.exposed(other, model.propose(other, Change("remove_route", route_id=x.id)))
    root = next(r for r in removed.routes)
    last = model.propose(removed, Change("remove_route", route_id=root.id))
    assert not model.exposed(removed, last)


def test_too_many_routes_has_its_own_code() -> None:
    routes = tuple(
        model.parse_route(values(path=f"/p{i}", port=3000 + i % 1000), f"{i:032x}")
        for i in range(model.MAX_ROUTES + 1)
    )
    with pytest.raises(RouteError) as problem:
        model.check_state(routes)
    assert problem.value.code == "too_many_routes"


def test_an_entry_that_is_already_gone_may_be_removed_but_a_foreign_one_may_not() -> None:
    state = funnel_state()
    gone = TailscaleStub()
    remove, add = gone.plan(state, State())
    assert [m["edge_port"] for m in remove] == [8443]
    assert add == []
    gone.change(remove[0], False)
    assert gone.calls == []  # nothing to switch off
    foreign = TailscaleStub(entry(8443, True, backend=9999))
    with pytest.raises(RuntimeFailure) as problem:
        foreign.plan(state, State())
    assert problem.value.code == "tailscale_drift"
    # An entry that should stay must be there.
    with pytest.raises(RuntimeFailure):
        TailscaleStub().plan(state, state)


def test_orphans_are_entries_of_the_shape_of_ours_that_no_route_accounts_for() -> None:
    stub = TailscaleStub(entry(8443, True), entry(10000, True, backend=7000))
    assert stub.orphans(State()) == [8443]  # 10000 goes to a service of its own
    assert stub.orphans(funnel_state()) == []


def test_discard_switches_off_only_an_entry_that_is_provably_ours() -> None:
    mapping = model.ingress(funnel_state().routes)[0]
    stub = TailscaleStub(entry(8443, True))
    stub.discard(mapping)
    assert stub.calls == [["funnel", "--https=8443", "off"]]
    stub.discard(mapping)  # nothing left: no second call
    assert len(stub.calls) == 1


@pytest.mark.parametrize(
    "other",
    [
        entry(8443, True, backend=1234),  # another service on this port
        entry(8443, False),  # the right target, but not public: not the planned entry
    ],
)
def test_discard_leaves_anything_else_on_the_port_untouched(other: dict[str, Any]) -> None:
    mapping = model.ingress(funnel_state().routes)[0]
    stub = TailscaleStub(other)
    before = stub.snapshot()
    with pytest.raises(RuntimeFailure) as problem:
        stub.discard(mapping)
    assert problem.value.code == "edge_conflict"
    assert stub.calls == []
    assert stub.snapshot() == before


def test_the_admin_socket_wants_the_loopback_host_and_a_load_may_take_longer(
    runtime: CaddyRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mvd.system import runtime as runtime_module

    seen: list[float] = []
    original = runtime._request

    def spy(method: str, path: str, body: bytes | None = None, timeout: float = 4) -> bytes:
        seen.append(timeout)
        return original(method, path, body, timeout)

    first = save(State())
    assert runtime.start(first) is True
    try:
        monkeypatch.setattr(runtime, "_request", spy)
        assert runtime.ping()
        runtime.load(runtime.config(first))
        assert seen == [runtime_module.PING_TIMEOUT, runtime_module.LOAD_TIMEOUT]
        assert runtime_module.LOAD_TIMEOUT > 10
        monkeypatch.setattr(runtime_module, "ADMIN_HOST", "caddy.example.test")
        assert not runtime.ping()  # the stand-in refuses any other Host, like Caddy
    finally:
        runtime.stop()


def test_a_symlink_in_place_of_the_admin_socket_is_not_followed(
    runtime: CaddyRuntime, tmp_path: Path
) -> None:
    runtime.directory.mkdir(mode=0o700)
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    runtime.admin.symlink_to(target)
    with pytest.raises(RuntimeFailure) as problem:
        runtime.start(State())
    assert problem.value.code == "runtime_down"
    assert target.read_text() == "keep"


# -- Tailscale names are not direct public names; funnel routes shadow nothing -------------------


@pytest.mark.parametrize(
    "name",
    [
        "ts.net",
        "node-a.tail-example.ts.net",
        "NODE-A.Tail-Example.TS.NET",
        "x.ts.net",
        "a.b.c.ts.net",
    ],
)
def test_a_direct_public_route_cannot_use_a_tailscale_name(name: str) -> None:
    with pytest.raises(RouteError) as problem:
        save(State(), domain=name, access="public")
    assert problem.value.code == "public_name_needed"
    assert save(State(), domain=name, access="funnel", edge_port=8443, path="/").routes


def test_a_trailing_dot_does_not_get_a_tailscale_name_past_the_checks() -> None:
    with pytest.raises(RouteError):
        save(State(), domain="node-a.tail-example.ts.net.", access="public")


def test_names_that_only_end_like_ts_net_stay_allowed_for_direct_public() -> None:
    assert save(State(), domain="site.notts.net", access="public").routes
    assert save(State(), domain="ts.net.example.nl", access="public").routes


def test_a_funnel_route_does_not_shadow_a_direct_public_route_on_the_same_host() -> None:
    both = save(State(), domain="site.example.nl", access="public", path="/", port=3000)
    both = save(both, domain="site.example.nl", access="funnel", edge_port=8443, path="/admin")
    funnel_route = next(r for r in both.routes if r.access == "funnel")
    removed = model.propose(both, Change("remove_route", route_id=funnel_route.id))
    assert not model.exposed(both, removed)  # its own Tailscale port: nothing falls through
    root = next(r for r in both.routes if r.access == "public")
    gone = model.propose(both, Change("remove_route", route_id=root.id))
    assert not model.exposed(both, gone)  # the funnel route is not on the Caddy host
