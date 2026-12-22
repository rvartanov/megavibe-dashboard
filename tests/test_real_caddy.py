"""The agent's apply, the managed Caddy and the forward sign-in recipe against a real Caddy
(issue 14).

Skipped unless ``MVD_TEST_CADDY`` names a Caddy program; the CI job ``real-caddy`` gives it a
pinned one. The agent and the recipe use Caddy's default ports, so ports 80 and 443 must be
free and open to this user, and ``mvd.example.test`` must resolve to 127.0.0.1. When a program
is given and that is not so, the tests fail instead of skipping. Synthetic data only; nothing
leaves the machine and no certificate authority is added to a trust store.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import signal
import socket
import ssl
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi.testclient import TestClient
from mvd_agent import collect
from mvd_agent.apply import Applier, revision_of
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.domain import Status
from mvd.core.identity import Kind
from mvd.core.sessions import COOKIE
from mvd.core.web_oidc import BROWSER_COOKIE, FORWARD_COOKIE
from mvd.system.errors import RuntimeFailure
from mvd.system.machine_routes import render_caddyfile
from mvd.system.model import Change, State, propose
from mvd.system.runtime import CaddyRuntime, expiry_state
from mvd.system.service import Service, Settings

CADDY = os.environ.get("MVD_TEST_CADDY", "")
ROOT_CA = "caddy/pki/authorities/local/root.crt"
APP = "app.example.test"
MVD_HOST = "mvd.example.test"
SVC_HOST = "svc.example.test"
OTHER_HOST = "other.example.test"

pytestmark = [
    pytest.mark.real_caddy,
    pytest.mark.skipif(not CADDY, reason="needs a real Caddy: set MVD_TEST_CADDY to its path"),
]


# -- helpers ------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def own_caddy_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Caddy command of a test keeps its storage in the test's own directory."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home/config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "home/data"))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def free_port(pair: bool = False) -> int:
    """A free loopback port (with ``pair``: the next one is free too)."""
    for _ in range(50):
        with socket.create_server(("127.0.0.1", 0)) as first:
            port = int(first.getsockname()[1])
            if not pair:
                return port
            with contextlib.suppress(OSError, OverflowError):
                socket.create_server(("127.0.0.1", port + 1)).close()
                return port
    raise AssertionError("no free port")


def wait_for(ready: Callable[[], bool], seconds: float = 15) -> None:
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


@dataclass
class Answer:
    status: int
    headers: list[tuple[str, str]]
    body: str

    def header(self, name: str) -> str:
        return next((v for k, v in self.headers if k.lower() == name.lower()), "")

    def cookie(self, name: str) -> str:
        for key, value in self.headers:
            if key.lower() == "set-cookie" and value.startswith(name + "="):
                return value.split(";")[0].removeprefix(name + "=")
        return ""


def ask(
    host: str,
    path: str = "/",
    *,
    port: int = 80,
    ca: Path | None = None,
    sni: str | None = None,
    headers: dict[str, str] | None = None,
) -> Answer:
    """One request to the local Caddy; with ``ca`` over HTTPS, verified against that root."""
    raw = socket.create_connection(("127.0.0.1", port), 10)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.sock = raw
        if ca is not None:
            context = ssl.create_default_context(cafile=str(ca))
            conn.sock = context.wrap_socket(raw, server_hostname=sni or host)
        conn.request("GET", path, headers={"Host": host, **(headers or {})})
        got = conn.getresponse()
        return Answer(got.status, got.getheaders(), got.read().decode())
    finally:
        conn.close()
        raw.close()


@pytest.fixture
def backend() -> Iterator[Callable[[str], int]]:
    """Starts small services: each answers its name, the path and the headers it got."""
    servers: list[ThreadingHTTPServer] = []

    def start(name: str) -> int:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen = {k.lower(): v for k, v in self.headers.items()}
                body = json.dumps({"name": name, "path": self.path, "headers": seen}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return None

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return int(server.server_address[1])

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def served_by(answer: Answer) -> str:
    assert answer.status == 200, answer
    return str(json.loads(answer.body)["name"])


def with_route(state: State, **values: Any) -> State:
    route = {"domain": APP, "path": "/", "transport": "http", "access": "local_http", **values}
    return propose(state, Change("save_route", route))


# -- the machine's own Caddy and the agent --------------------------------------------------


@dataclass
class Machine:
    """A machine with its own Caddy, its own Caddyfile and an agent that may add routes."""

    folder: Path
    admin: str
    root: Path
    process: subprocess.Popen[bytes]

    @property
    def caddyfile(self) -> Path:
        return self.folder / "Caddyfile"

    @property
    def managed(self) -> Path:
        return self.folder / "mvd.d/mvd.caddy"

    def agent(self) -> Applier:
        """A freshly started agent, as ``mvd-agent report --managed-file`` makes it."""
        return Applier(
            managed=self.managed, caddyfile=self.caddyfile, caddy=CADDY, admin=self.admin
        )

    def hosts(self) -> set[str]:
        return {s["host"] for s in collect.sites(collect.caddy_config(self.admin))}


def go(applier: Applier, state: State) -> Any:
    """One poll with the file MVD renders for ``state``, whose result MVD receives."""
    result = applier.step(
        {
            "machine": "server-a",
            "revision": state.revision,
            "file": render_caddyfile(state.routes, state.revision),
            "routes": [r.to_json() for r in state.routes],
        }
    )
    applier.delivered()
    return result


@pytest.fixture
def start_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., Machine]]:
    """Starts the machine's Caddy with site blocks (and global options) of its own."""
    running: list[subprocess.Popen[bytes]] = []

    def start(own: str, options: str = "") -> Machine:
        for port in (80, 443):
            try:
                socket.create_server(("", port)).close()
            except OSError as exc:
                pytest.fail(f"port {port} must be free and open to this user: {exc}")
        folder = tmp_path / "etc"
        (folder / "mvd.d").mkdir(parents=True)
        admin = f"127.0.0.1:{free_port()}"
        # The certificate authority of this Caddy stays in the test's directory.
        text = (
            f"{{\n\tadmin {admin}\n\tskip_install_trust\n{options}\n}}\nimport mvd.d/*.caddy\n{own}"
        )
        (folder / "Caddyfile").write_text(text)
        root = tmp_path / "home/data" / ROOT_CA
        with (tmp_path / "caddy.log").open("wb") as log:
            process = subprocess.Popen(
                [CADDY, "run", "--config", str(folder / "Caddyfile"), "--adapter", "caddyfile"],
                # Go reads this at the first check of a certificate: only our own authority.
                env={**os.environ, "SSL_CERT_FILE": str(root)},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        running.append(process)
        machine = Machine(folder, f"http://{admin}", root, process)
        wait_for(lambda: collect.caddy_config(machine.admin) is not None)
        return machine

    yield start
    for process in running:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


OWN_SITE = "http://own.example.test {\n\trespond own\n}\n"


def test_the_agent_applies_routes_and_they_answer(
    start_machine: Callable[[str], Machine], backend: Callable[[str], int]
) -> None:
    machine = start_machine(OWN_SITE)
    agent = machine.agent()
    state = with_route(State(), port=backend("web"))
    assert go(agent, state) == (1, True, None)
    assert served_by(ask(APP)) == "web"
    assert ask("own.example.test").body == "own"  # the machine's own site stays

    # Longest path first, a 404 outside the routes, and HTTPS from the local authority.
    state = with_route(state, path="/api", port=backend("api"))
    state = with_route(state, domain="tls.example.test", access="local_https", port=backend("tls"))
    assert go(agent, state) == (3, True, None)
    assert revision_of(machine.managed.read_text()) == 3
    assert served_by(ask(APP, "/api/x")) == "api"
    assert served_by(ask(APP, "/apix")) == "web"
    assert served_by(ask("tls.example.test", port=443, ca=machine.root)) == "tls"
    assert machine.hosts() == {APP, "own.example.test", "tls.example.test"}

    # An agent that restarts finds its own file, checks it and reports it once more.
    again = machine.agent()
    assert go(again, state) == (3, True, None)
    assert go(again, state) is None


def test_a_dead_service_rolls_the_agent_back_to_the_routes_before(
    start_machine: Callable[[str], Machine], backend: Callable[[str], int]
) -> None:
    machine = start_machine(OWN_SITE)
    agent = machine.agent()
    first = with_route(State(), port=backend("web"))
    dead = with_route(first, domain="dead.example.test", port=free_port())
    # Without a file before: the new one goes away again.
    assert go(agent, dead) == (2, False, "check_failed")
    assert not machine.managed.exists()
    assert machine.hosts() == {"own.example.test"}
    # With one: that file and its routes come back, over HTTPS too.
    first = State(3, first.routes)
    assert go(agent, first) == (3, True, None)
    before = machine.managed.read_text()
    secure = with_route(first, domain="dead.example.test", port=free_port(), access="local_https")
    assert go(agent, secure) == (4, False, "check_failed")
    assert machine.managed.read_text() == before
    assert machine.hosts() == {APP, "own.example.test"}
    assert served_by(ask(APP)) == "web"
    assert go(agent, secure) is None  # not tried again


def test_a_block_of_the_machine_with_the_same_name_wins(
    start_machine: Callable[[str], Machine], backend: Callable[[str], int]
) -> None:
    machine = start_machine(f"{OWN_SITE}http://{APP} {{\n\trespond foreign\n}}\n")
    agent = machine.agent()
    other = with_route(State(), domain="new.example.test", port=backend("new"))
    assert go(agent, other) == (1, True, None)
    before = machine.managed.read_text()
    assert go(agent, with_route(other, port=backend("web"))) == (2, False, "caddy_invalid")
    assert machine.managed.read_text() == before
    assert ask(APP).body == "foreign"
    assert served_by(ask("new.example.test")) == "new"


def test_a_caddy_that_does_not_run_is_a_failed_reload(
    start_machine: Callable[[str], Machine], backend: Callable[[str], int]
) -> None:
    machine = start_machine(OWN_SITE)
    machine.process.terminate()
    machine.process.wait(10)
    state = with_route(State(), port=backend("web"))
    assert go(machine.agent(), state) == (1, False, "reload_failed")
    assert not machine.managed.exists()


def test_a_private_network_route_uses_the_wildcard_certificate_of_the_machine(
    start_machine: Callable[[str], Machine], backend: Callable[[str], int]
) -> None:
    """The recipe in docs/domains/system.md: a wildcard site brings the certificate."""
    machine = start_machine("*.example.test {\n\ttls internal\n\trespond 404\n}\n")
    stored = machine.root.parents[3] / "certificates/local"
    wait_for(lambda: any(stored.glob("*/*.crt")))
    state = with_route(State(), access="tailnet_https", port=backend("private"))
    assert go(machine.agent(), state) == (1, True, None)
    assert served_by(ask(APP, port=443, ca=machine.root)) == "private"
    assert [p.name for p in stored.iterdir()] == ["wildcard_.example.test"]


def test_the_agent_reports_what_the_real_caddy_serves(
    start_machine: Callable[[str], Machine],
    backend: Callable[[str], int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = start_machine(OWN_SITE)
    port = backend("web")
    assert go(machine.agent(), with_route(State(), access="local_https", port=port))[1] is True
    sites = {s["host"]: s["upstreams"] for s in collect.sites(collect.caddy_config(machine.admin))}
    assert sites == {APP: [f"127.0.0.1:{port}"], "own.example.test": []}
    assert (collect.caddy_version(CADDY) or "").startswith("v2.")
    untrusted = collect.certificate(APP)  # this authority is not trusted here
    assert untrusted["verified"] is False
    monkeypatch.setenv("SSL_CERT_FILE", str(machine.root))
    found = collect.certificate(APP)
    assert found == {**untrusted, "verified": True}
    starts, ends = (datetime.fromisoformat(found[k]) for k in ("not_before", "not_after"))
    assert ends - starts < timedelta(days=1)
    assert expiry_state(ends, datetime.now(UTC), starts) == "valid"


# -- the managed Caddy of MVD ----------------------------------------------------------------


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[CaddyRuntime]:
    made = CaddyRuntime(tmp_path / "system", CADDY, free_port(pair=True))
    yield made
    made.stop()


def socket_mode(runtime: CaddyRuntime) -> int:
    info = runtime.admin.lstat()
    assert stat.S_ISSOCK(info.st_mode)
    return stat.S_IMODE(info.st_mode)


def test_the_managed_caddy_routes_http_and_https(
    runtime: CaddyRuntime, backend: Callable[[str], int]
) -> None:
    first = with_route(State(), port=backend("web"))
    assert runtime.start(first) is True
    assert socket_mode(runtime) == 0o600
    assert served_by(ask(APP, port=runtime.port)) == "web"

    second = with_route(first, path="/api", port=backend("api"))
    second = with_route(second, domain="tls.example.test", access="local_https", port=backend("s"))
    doc = runtime.config(second)
    runtime.validate(doc)
    runtime.load(doc)
    assert socket_mode(runtime) == 0o600  # Caddy makes the socket again on a load
    assert runtime.ping()
    assert served_by(ask(APP, "/api/x", port=runtime.port)) == "api"
    ca = runtime.directory / "caddy-data" / ROOT_CA
    secure = runtime.port + 1
    wait_for(lambda: runtime.certificates(second.routes, datetime.now(UTC))[0].state == "valid")
    assert served_by(ask("tls.example.test", port=secure, ca=ca)) == "s"

    # An unknown host, a host of the other listener and a name without a certificate.
    assert ask("other.example.test", port=runtime.port).status == 404
    assert ask("tls.example.test", port=runtime.port).status == 404
    with pytest.raises(ssl.SSLError):
        ask("other.example.test", port=secure, ca=ca)
    assert ask("other.example.test", port=secure, ca=ca, sni="tls.example.test").status >= 400


def test_a_refused_configuration_keeps_the_old_routes(
    runtime: CaddyRuntime, backend: Callable[[str], int]
) -> None:
    first = with_route(State(), port=backend("web"))
    runtime.start(first)
    unknown = runtime.config(first)
    unknown["apps"]["http"]["servers"]["local"]["routes"][0]["handle"] = [{"handler": "no_such"}]
    with pytest.raises(RuntimeFailure) as refused:
        runtime.validate(unknown)
    assert refused.value.code == "caddy_rejected"
    with pytest.raises(RuntimeFailure):
        runtime.load(unknown)
    assert served_by(ask(APP, port=runtime.port)) == "web"

    # Valid on paper, but a port it needs is taken: the load fails and is undone by Caddy.
    with socket.create_server(("127.0.0.1", 0)) as taken:
        busy = runtime.config(first)
        busy["apps"]["http"]["servers"]["extra"] = {
            "listen": [f"127.0.0.1:{taken.getsockname()[1]}"]
        }
        runtime.validate(busy)
        with pytest.raises(RuntimeFailure):
            runtime.load(busy)
    assert runtime.ping()
    assert socket_mode(runtime) == 0o600
    assert served_by(ask(APP, port=runtime.port)) == "web"


def test_a_running_caddy_is_adopted_and_a_crash_leaves_nothing_in_the_way(
    runtime: CaddyRuntime, backend: Callable[[str], int]
) -> None:
    first = with_route(State(), port=backend("one"))
    second = with_route(State(), port=backend("two"))
    assert runtime.start(first) is True
    other = CaddyRuntime(runtime.directory, CADDY, runtime.port)
    assert other.start(second) is False  # adopted: it loads its routes, it starts nothing
    assert other.process is None
    assert served_by(ask(APP, port=runtime.port)) == "two"
    other.stop()
    assert runtime.ping()  # and it stops nothing it did not start

    assert runtime.process is not None
    runtime.process.send_signal(signal.SIGKILL)
    runtime.process.wait(10)
    assert socket_mode(runtime) == 0o600  # the stale socket is still there
    assert not runtime.ping()
    assert runtime.start(first) is True
    assert socket_mode(runtime) == 0o600
    assert served_by(ask(APP, port=runtime.port)) == "one"
    runtime.stop()
    assert not runtime.ping()


def test_a_local_https_route_leaves_the_system_domain_healthy(
    runtime: CaddyRuntime, tmp_path: Path, backend: Callable[[str], int]
) -> None:
    core = build_core(tmp_path / "data")
    try:
        settings = Settings(caddy=Path(CADDY), directory=runtime.directory, proxy_port=runtime.port)
        runtime.start(State())
        service = Service(core, settings)
        route = {"domain": APP, "path": "/", "port": backend("web"), "access": "local_https"}
        service.apply_as_operator(Change("save_route", route), acknowledge=False)
        wait_for(lambda: service.certificates()[0]["state"] != "not_in_storage")
        (row,) = service.certificates()
        assert (row["state"], row["days_left"]) == ("valid", 0)  # Caddy's own 12 hours
        fresh = Service(core, settings).health()
        assert (fresh.status, fresh.reason) == (Status.OK, "")
    finally:
        core.store.close()


# -- the forward sign-in recipe in docs/sso.md --------------------------------------------------


def recipes() -> list[str]:
    """The Caddyfile blocks of the page: the service's site, and the options of MVD's Caddy."""
    text = (Path(__file__).parents[1] / "docs/sso.md").read_text(encoding="utf-8")
    return [part.split("```", 1)[0] for part in text.split("```caddyfile\n")[1:]]


def filled(text: str, *changes: tuple[str, str]) -> str:
    for old, new in changes:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


@pytest.mark.parametrize(
    ("elsewhere", "trusting"),
    [(False, False), (False, True), (True, True)],
    ids=["same machine", "same machine, trusted proxies", "another machine"],
)
def test_the_forward_sign_in_recipe_works(
    start_machine: Callable[..., Machine],
    backend: Callable[[str], int],
    tmp_path: Path,
    elsewhere: bool,
    trusting: bool,
) -> None:
    try:
        address = socket.gethostbyname(MVD_HOST)
    except OSError:
        address = "nothing"
    if elsewhere and address != "127.0.0.1":
        pytest.fail(f"{MVD_HOST} must resolve to 127.0.0.1 (a line in /etc/hosts), not {address}")
    origin = f"https://{MVD_HOST}"
    core = build_core(tmp_path / "data", origins=[origin])
    who = core.identities.add("person-a", Kind.PERSON)
    for grant in (
        {"role": "admin"},
        {"pattern": "core.service.manage"},
        {"pattern": "core.service.use", "scope": "service:svc"},
    ):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    token_id, token = core.identities.issue_token(who.id, "t")
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(core), host="127.0.0.1", port=port, proxy_headers=False, log_level="warning"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_for(lambda: server.started)
        with TestClient(create_app(core), base_url=origin) as client:
            # A second service on a port of its own, for which the person holds no grant.
            other_port = free_port()
            other = f"{OTHER_HOST}:{other_port}"
            _, made = (
                client.post(
                    "/api/core/services",
                    json={
                        "name": name,
                        "redirect_uris": [f"https://{host}/_mvd/callback"],
                        "forward": True,
                    },
                    headers=strong_headers(core, core.identities.issue_token(who.id, "setup")[1]),
                )
                for name, host in (("other", other), ("svc", SVC_HOST))
            )
        assert made.status_code == 201, made.text
        # The recipe as written; only addresses and the test's authority are filled in.
        site, options = recipes()
        upstream = origin if elsewhere else f"127.0.0.1:{port}"
        site = filled(
            site,
            ("reverse_proxy 127.0.0.1:8080", f"reverse_proxy 127.0.0.1:{backend('svc')}"),
            ("forward_auth 127.0.0.1:8470", f"forward_auth {upstream}"),
            (f"{SVC_HOST} {{\n", f"{SVC_HOST} {{\n\ttls internal\n"),
        )
        site += site.replace(SVC_HOST, other)
        trust = filled(options, ("192.0.2.10/32", "127.0.0.1/32")).strip()[1:-1]
        machine = start_machine(
            f"{MVD_HOST} {{\n\ttls internal\n\treverse_proxy 127.0.0.1:{port}\n}}\n{site}",
            trust if trusting else "",
        )

        def page(host: str, path: str, **headers: str) -> Answer:
            name, _, own_port = host.partition(":")
            port = int(own_port or 443)
            return ask(host, path, port=port, ca=machine.root, sni=name, headers=headers)

        def ready() -> bool:
            try:
                return all(page(h, "/").status < 500 for h in (SVC_HOST, MVD_HOST, other))
            except OSError:
                return False

        wait_for(ready)
        # A script gets 401, a page the way to MVD; the service sees neither.
        assert page(SVC_HOST, "/page", Accept="application/json").status == 401
        start = page(SVC_HOST, "/page?x=1", Accept="text/html")
        assert start.status == 302
        browser = start.cookie(BROWSER_COOKIE)
        target = urlsplit(start.header("location"))
        assert (target.netloc, target.path) == (MVD_HOST, "/oidc/authorize")

        # At MVD the person is signed in; MVD sends the browser back with a code.
        session, _, _ = core.sessions.start(token_id)
        back = page(MVD_HOST, f"{target.path}?{target.query}", Cookie=f"{COOKIE}={session}")
        assert back.status == 303, back
        callback = urlsplit(back.header("location"))
        assert (callback.netloc, callback.path) == (SVC_HOST, "/_mvd/callback")
        done = page(
            SVC_HOST, f"{callback.path}?{callback.query}", Cookie=f"{BROWSER_COOKIE}={browser}"
        )
        assert done.status == 303, done
        assert done.header("location") == f"https://{SVC_HOST}/page?x=1"

        # Signed in: the service gets the person from MVD, never from the browser.
        spoof = {"X-MVD-User": "spoofed", "X-MVD-Extra": "spoofed", "X-MVD-AMR": "spoofed"}
        spoof["X_MVD_User"] = "spoofed"  # many frameworks read "_" and "-" as the same
        cookie = f"{FORWARD_COOKIE}={done.cookie(FORWARD_COOKIE)}"
        inside = page(SVC_HOST, "/page?x=1", Accept="text/html", Cookie=cookie, **spoof)
        assert served_by(inside) == "svc"
        seen = json.loads(inside.body)["headers"]
        assert seen["x-mvd-user"] == core.oidc.subject(made.json()["client_id"], who.id)
        assert seen["x-mvd-name"] == "person-a"
        assert seen["x-mvd-amr"] == "pwd"
        # No X-MVD header of the browser, known to MVD or not.
        assert not {"x-mvd-extra", "x_mvd_user"} & set(seen)
        assert page(SVC_HOST, "/page", Accept="*/*", **spoof).status == 401

        # The check is for the site that was asked, whatever a trusted client claims: the
        # cookie of one service opens no other one, and the claims do not break the own one.
        for claimed in (
            {"X-Forwarded-Host": SVC_HOST},
            {"X-Forwarded-Host": SVC_HOST, "X-Forwarded-Proto": "https"},
        ):
            assert page(other, "/page", Accept="*/*", Cookie=cookie, **claimed).status == 401
        claims = {"X-Forwarded-Host": other, "X-Forwarded-Proto": "http"}
        assert served_by(page(SVC_HOST, "/page", Accept="*/*", Cookie=cookie, **claims)) == "svc"

        # Signing out of MVD ends it at the next request.
        core.sessions.end(session)
        assert page(SVC_HOST, "/page", Accept="*/*", Cookie=cookie).status == 401
    finally:
        server.should_exit = True
        thread.join(10)
        core.store.close()
