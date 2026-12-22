"""The pull monitor types, against local servers and fakes. Synthetic data only."""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from mvd.monitoring.model import Status
from mvd.monitoring.monitors import dns, domain, http, net, tcp, tls
from mvd.monitoring.registry import Check

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def check(kind: str, **settings: object) -> Check:
    return Check(
        id=f"site.{kind}",
        system="site",
        type=kind,
        interval_seconds=3600,
        severity=2,
        settings=settings,
    )


# -- http ---------------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/slow":
            time.sleep(0.3)
        if self.path == "/moved":
            self.send_response(301)
            self.send_header("Location", "/")
            self.end_headers()
            return
        self.send_response(500 if self.path == "/broken" else 200)
        self.end_headers()
        self.wfile.write(b"hello example")

    def log_message(self, format: str, *args: object) -> None:
        pass


def _serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    yield from _serve(Handler)


def test_http_healthy(base_url: str) -> None:
    obs = http.run(check("http", url=base_url + "/", contains="hello"), T0)
    assert obs.status is Status.HEALTHY
    assert obs.facts["status_code"] == 200
    assert "response_ms" in obs.metrics
    assert obs.source == "monitoring.http"


def test_http_wrong_code(base_url: str) -> None:
    obs = http.run(check("http", url=base_url + "/broken"), T0)
    assert obs.status is Status.FAILED
    assert "500" in obs.summary_en


def test_http_redirect_is_not_followed(base_url: str) -> None:
    assert http.run(check("http", url=base_url + "/moved"), T0).status is Status.FAILED
    moved = check("http", url=base_url + "/moved", expect_status=301)
    assert http.run(moved, T0).status is Status.HEALTHY


def test_http_missing_text(base_url: str) -> None:
    assert http.run(check("http", url=base_url, contains="absent"), T0).status is Status.FAILED


def test_http_slow_is_degraded(base_url: str) -> None:
    assert (
        http.run(check("http", url=base_url + "/slow", slow_ms=100), T0).status is Status.DEGRADED
    )


def test_http_no_answer() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    obs = http.run(check("http", url=f"http://127.0.0.1:{port}/", timeout_seconds=2), T0)
    assert obs.status is Status.FAILED
    # Said as a person reads it, never the raw exception text.
    assert obs.summary_nl == "De verbinding werd geweigerd."
    assert "Errno" not in obs.summary_en
    assert obs.facts["error"] == "ConnectionRefusedError"


@pytest.mark.parametrize("url", [None, "ftp://example.test", "example.test"])
def test_http_invalid_url(url: object) -> None:
    with pytest.raises(ValueError, match="url"):
        http.validate(check("http", url=url))


# -- tls ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (90.0, Status.HEALTHY),
        (30.0, Status.DEGRADED),
        (8.0, Status.DEGRADED),
        (7.0, Status.FAILED),
        (-1.0, Status.FAILED),
    ],
)
def test_tls_judge(days: float, expected: Status) -> None:
    assert tls.judge(days, warn_days=30, fail_days=7) is expected


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"host": "https://example.test"},
        {"host": "example.test", "warn_days": 5, "fail_days": 7},
    ],
)
def test_tls_invalid_settings(settings: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"host|fail_days"):
        tls.validate(check("tls", **settings))


@pytest.mark.parametrize("lifetime", [None, 398.0, 90.0, 89.9999, 0.0, -1.0])
def test_the_day_limits_stay_for_a_normal_or_unknown_lifetime(lifetime: float | None) -> None:
    assert tls.limits(lifetime, warn_days=30, fail_days=7) == (30, 7)


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (12.0, Status.HEALTHY),  # new
        (4.0, Status.HEALTHY),  # Caddy renews with a third left
        (2.1, Status.HEALTHY),
        (2.0, Status.DEGRADED),  # the last sixth
        (0.5, Status.DEGRADED),
        (0.4, Status.FAILED),  # 7/30 of that sixth, as fail_days is of warn_days
        (-1.0, Status.FAILED),
    ],
)
def test_a_short_lived_certificate_is_judged_by_its_own_lifetime(
    hours: float, expected: Status
) -> None:
    warn, fail = tls.limits(0.5, warn_days=30, fail_days=7)
    assert tls.judge(hours / 24, warn, fail) is expected


@pytest.mark.parametrize("lifetime", [6.0, 30.0, 30.1, 45.0, 47.0, 64.0])
def test_a_certificate_that_is_renewed_in_time_never_warns(lifetime: float) -> None:
    warn, fail = tls.limits(lifetime, warn_days=30, fail_days=7)
    assert tls.judge(lifetime / 3, warn, fail) is Status.HEALTHY
    assert tls.judge(lifetime / 6, warn, fail) is Status.DEGRADED


def test_the_limits_of_a_short_lifetime_keep_their_proportion() -> None:
    warn, fail = tls.limits(30.0, warn_days=30, fail_days=7)
    assert (warn, round(fail, 3)) == (5.0, 1.167)
    assert tls.limits(6.0, warn_days=2, fail_days=0) == (2, 0)
    assert tls.limits(6.0, warn_days=30, fail_days=0) == (1.0, 0.0)


@pytest.fixture
def tls_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[timedelta, timedelta], int]]:
    """Starts a server on 127.0.0.1 whose trusted certificate started and ends at these
    distances from now; returns its port."""
    servers: list[socket.socket] = []

    def start(since: timedelta, left: timedelta) -> int:
        now = datetime.now(UTC)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Example CA")])
        address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(1)
            .not_valid_before(now - since)
            .not_valid_after(now + left)
            .add_extension(x509.SubjectAlternativeName([address]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        chain, private = tmp_path / "cert.pem", tmp_path / "key.pem"
        chain.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        private.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        monkeypatch.setenv("SSL_CERT_FILE", str(chain))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain, private)
        server = socket.create_server(("127.0.0.1", 0))
        servers.append(server)

        def serve() -> None:
            try:
                conn, _ = server.accept()
                with context.wrap_socket(conn, server_side=True) as peer:
                    peer.recv(1)
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()
        return int(server.getsockname()[1])

    yield start
    for server in servers:
        server.close()


@pytest.mark.parametrize(
    ("since", "left", "status", "text"),
    [
        # A 12-hour certificate of an internal CA: healthy, then in its last sixth.
        (timedelta(hours=3), timedelta(hours=9), Status.HEALTHY, "(9 hours)"),
        (timedelta(hours=11), timedelta(hours=1), Status.DEGRADED, "(1 hour)"),
        (timedelta(days=30), timedelta(days=15), Status.HEALTHY, "(15 days)"),
        # A 90-day certificate keeps the day limits.
        (timedelta(days=50), timedelta(days=40), Status.HEALTHY, "(40 days)"),
        (timedelta(days=70), timedelta(days=20), Status.DEGRADED, "(20 days)"),
        (timedelta(days=85), timedelta(days=5), Status.FAILED, "(5 days)"),
    ],
)
def test_tls_reads_the_lifetime_from_the_certificate(
    tls_server: Callable[[timedelta, timedelta], int],
    since: timedelta,
    left: timedelta,
    status: Status,
    text: str,
) -> None:
    port = tls_server(since, left)
    obs = tls.run(check("tls", host="127.0.0.1", port=port), datetime.now(UTC))
    assert (obs.status, obs.facts.get("issuer")) == (status, "Example CA"), obs.summary_en
    assert text in obs.summary_en


def test_a_server_without_tls_is_failed() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def accept_and_close() -> None:
        try:
            conn, _ = server.accept()
            conn.close()
        except OSError:
            pass

    threading.Thread(target=accept_and_close, daemon=True).start()
    try:
        port = int(server.getsockname()[1])
        obs = tls.run(check("tls", host="127.0.0.1", port=port, timeout_seconds=2), T0)
    finally:
        server.close()
    assert obs.status is Status.FAILED


# -- domain registration (RDAP) -----------------------------------------------------------


def rdap(expires_in_days: float | None, status: list[str] | None = None) -> dict[str, Any]:
    events = [{"eventAction": "registration", "eventDate": "2001-01-01T00:00:00Z"}]
    if expires_in_days is not None:
        at = (T0 + timedelta(days=expires_in_days)).isoformat().replace("+00:00", "Z")
        events.append({"eventAction": "expiration", "eventDate": at})
    return {"status": status or ["active"], "events": events}


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (rdap(200), Status.HEALTHY),
        (rdap(20), Status.DEGRADED),
        (rdap(3), Status.FAILED),
        (rdap(None), Status.HEALTHY),
        (rdap(200, ["active", "client hold"]), Status.FAILED),
        (rdap(None, ["Pending Delete"]), Status.FAILED),
    ],
)
def test_judge_rdap(data: dict[str, Any], expected: Status) -> None:
    assert domain.judge_rdap(data, T0, 30, 7)[0] is expected


class Rdap(BaseHTTPRequestHandler):
    busy = 0

    def do_GET(self) -> None:
        if self.path == "/domain/busy.test" and Rdap.busy < 1:
            Rdap.busy += 1
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.end_headers()
            return
        if self.path in ("/domain/example.test", "/domain/busy.test"):
            body = json.dumps(rdap(10)).encode()
            self.send_response(200)
        else:
            body = b"{}"
            self.send_response(404)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def rdap_url() -> Iterator[str]:
    yield from _serve(Rdap)


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Nobody waits for the registry's rate limit in a test; the waits are recorded."""
    recorded: list[float] = []
    monkeypatch.setattr(domain, "_sleep", recorded.append)
    return recorded


def test_domain_run(rdap_url: str) -> None:
    obs = domain.run(check("domain", name="example.test", rdap_base=rdap_url), T0)
    assert obs.status is Status.DEGRADED
    assert obs.facts["expires"]


def test_domain_unreachable_registry_is_unknown(rdap_url: str) -> None:
    obs = domain.run(check("domain", name="other.test", rdap_base=rdap_url), T0)
    assert obs.status is Status.UNKNOWN


@pytest.mark.parametrize("name", [None, "localhost", "https://example.test"])
def test_domain_invalid(name: object) -> None:
    with pytest.raises(ValueError, match="name"):
        domain.validate(check("domain", name=name))


def test_domain_retries_once_after_a_429(rdap_url: str, waits: list[float]) -> None:
    obs = domain.run(check("domain", name="busy.test", rdap_base=rdap_url), T0)
    assert obs.status is Status.DEGRADED
    assert 1.0 in waits


# -- dns ----------------------------------------------------------------------------------


def test_dns_resolves_localhost() -> None:
    assert dns.run(check("dns", host="localhost"), T0).status is Status.HEALTHY


def test_dns_unexpected_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dns, "resolve", lambda host, seconds=10.0: {"192.0.2.10"})
    same = check("dns", host="a.example.test", expect=["192.0.2.10"])
    other = check("dns", host="a.example.test", expect=["192.0.2.11"])
    assert dns.run(same, T0).status is Status.HEALTHY
    assert dns.run(other, T0).status is Status.FAILED


def test_dns_does_not_resolve() -> None:
    assert dns.run(check("dns", host="nothing.invalid"), T0).status is Status.FAILED


@pytest.mark.parametrize("expect", [[], ["not-an-ip"], "192.0.2.1"])
def test_dns_invalid(expect: object) -> None:
    with pytest.raises(ValueError, match=r"expect|address"):
        dns.validate(check("dns", host="a.example.test", expect=expect))


# -- review: public addresses, deadlines, malformed answers -------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "100.64.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "0.0.0.0",  # noqa: S104
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    ],
)
def test_addresses_that_are_not_public(address: str) -> None:
    assert net.is_public(address) is False


@pytest.mark.parametrize("address", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_addresses(address: str) -> None:
    assert net.is_public(address) is True


def _resolver(monkeypatch: pytest.MonkeyPatch, table: dict[str, list[str]]) -> list[str]:
    asked: list[str] = []

    def getaddrinfo(host: str, port: object, proto: int = 0) -> list[Any]:
        asked.append(host)
        return [(socket.AF_INET, 0, 0, "", (a, 0)) for a in table[host]]

    monkeypatch.setattr(net, "_getaddrinfo", getaddrinfo)
    return asked


def test_the_connection_goes_to_the_address_that_was_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _resolver(monkeypatch, {"rdap.example.test": ["8.8.8.8"]})
    targets: list[object] = []

    def refuse(address: tuple[str, int], timeout: float) -> socket.socket:
        targets.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", refuse)
    with pytest.raises(ConnectionRefusedError):
        net.connect("rdap.example.test", 443, net.Deadline(5), public_only=True)
    assert targets == [("8.8.8.8", 443)]
    assert asked == ["rdap.example.test"]  # resolved once, so it cannot change before connecting


def test_a_name_with_any_private_address_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolver(monkeypatch, {"mixed.example.test": ["8.8.8.8", "10.0.0.5"]})
    called: list[object] = []
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: called.append(a))
    with pytest.raises(net.NotPublic):
        net.connect("mixed.example.test", 443, net.Deadline(5), public_only=True)
    assert called == []


class Redirect(BaseHTTPRequestHandler):
    target = ""

    def do_GET(self) -> None:
        self.send_response(302)
        self.send_header("Location", Redirect.target)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def redirect_url() -> Iterator[str]:
    yield from _serve(Redirect)


@pytest.mark.parametrize(
    "target",
    [
        "http://rdap.example.test/domain/example.test",  # not https
        "https://internal.example.test/domain/example.test",  # resolves to a private address
        "https://127.0.0.1/domain/example.test",
        "https://[::ffff:10.0.0.1]/domain/example.test",
    ],
)
def test_domain_does_not_follow_a_redirect_to_an_internal_or_plain_address(
    redirect_url: str, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    asked = _resolver(
        monkeypatch, {"internal.example.test": ["10.0.0.5"], "rdap.example.test": ["8.8.8.8"]}
    )
    called: list[object] = []
    real = socket.create_connection

    def watch(address: tuple[str, int], timeout: float) -> socket.socket:
        called.append(address[0])
        return real(address, timeout=timeout)

    monkeypatch.setattr(socket, "create_connection", watch)
    Redirect.target = target
    obs = domain.run(check("domain", name="example.test", rdap_base=redirect_url), T0)
    assert obs.status is Status.UNKNOWN
    assert called == ["127.0.0.1"]  # only the operator's own address was ever connected to
    assert "rdap.example.test" not in asked or target.startswith("http://")


def test_the_registry_list_must_resolve_to_public_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolver(monkeypatch, {"data.iana.org": ["10.0.0.5"]})
    monkeypatch.setattr(domain, "_bootstrap", {})
    obs = domain.run(check("domain", name="example.test"), T0)
    assert obs.status is Status.UNKNOWN
    assert "public" in obs.summary_en


class Trickle(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "100000")
        self.end_headers()
        try:
            for _ in range(200):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_a_trickled_answer_stops_at_the_total_deadline() -> None:
    for url in _serve(Trickle):
        started = time.monotonic()
        obs = http.run(check("http", url=url, contains="never", timeout_seconds=0.5), T0)
        assert time.monotonic() - started < 3
        assert obs.status is Status.FAILED
        assert obs.summary_en == "No answer in time."


class TrickleHeaders(BaseHTTPRequestHandler):
    """Sends the header block one byte every 0.2 s, each well inside any socket timeout."""

    def do_GET(self) -> None:
        try:
            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            for _ in range(200):
                self.wfile.write(b"X")
                self.wfile.flush()
                time.sleep(0.2)
        except OSError:
            pass

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_trickled_headers_stop_at_the_total_deadline() -> None:
    for url in _serve(TrickleHeaders):
        started = time.monotonic()
        obs = http.run(check("http", url=url, contains="never", timeout_seconds=1), T0)
        assert time.monotonic() - started < 2.5
        assert obs.status is Status.FAILED
        assert obs.summary_en == "No answer in time."


def test_a_trickled_tls_handshake_stops_at_the_total_deadline() -> None:
    # A server that starts a TLS handshake record and then sends it a byte at a time.
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    stop = threading.Event()

    def drip() -> None:
        conn, _ = server.accept()
        try:
            # The header of a handshake record of 16 KiB, then its body one byte at a time.
            conn.sendall(b"\x16\x03\x03\x40\x00")
            while not stop.is_set():
                conn.sendall(b"\x00")
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()

    threading.Thread(target=drip, daemon=True).start()
    try:
        started = time.monotonic()
        obs = tls.run(check("tls", host="127.0.0.1", port=port, timeout_seconds=1), T0)
        assert time.monotonic() - started < 2.5
        assert obs.status is Status.FAILED
    finally:
        stop.set()
        server.close()


def test_the_watchdog_cuts_a_waiting_socket_and_reports_the_deadline() -> None:
    a, b = socket.socketpair()
    try:
        started = time.monotonic()
        a.settimeout(5)
        with pytest.raises(net.DeadlineExceeded), net.watchdog(a, net.Deadline(0.3)):
            a.recv(1)
        assert time.monotonic() - started < 2
    finally:
        a.close()
        b.close()


def _raw_server(answer: bytes) -> Iterator[str]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.recv(4096)
                conn.sendall(answer)

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}/"
    server.close()


def test_a_broken_http_answer_is_a_failure_not_a_crash() -> None:
    for url in _raw_server(b"NOT HTTP AT ALL\r\n\r\n"):
        obs = http.run(check("http", url=url, contains="hello"), T0)
        assert obs.status is Status.FAILED


def test_a_body_shorter_than_its_length_is_not_healthy() -> None:
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\nConnection: close\r\n\r\nhello"
    for url in _raw_server(answer):
        obs = http.run(check("http", url=url, contains="hello"), T0)
        assert obs.status is Status.FAILED


def test_a_trickled_registry_answer_is_unknown_at_the_deadline() -> None:
    for url in _serve(Trickle):
        started = time.monotonic()
        obs = domain.run(
            check("domain", name="example.test", rdap_base=url, timeout_seconds=0.5), T0
        )
        assert time.monotonic() - started < 3
        assert obs.status is Status.UNKNOWN


def test_a_resolver_that_hangs_cannot_hold_a_check(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(net, "_getaddrinfo", lambda *a, **k: release.wait(10))
    try:
        for kind, extra in (
            ("dns", {"host": "a.example.test"}),
            ("http", {"url": "http://a.example.test/"}),
            ("tls", {"host": "a.example.test"}),
        ):
            started = time.monotonic()
            module = {"dns": dns, "http": http, "tls": tls}[kind]
            obs = module.run(check(kind, timeout_seconds=0.3, **extra), T0)
            assert time.monotonic() - started < 3
            assert obs.status is Status.FAILED
    finally:
        release.set()


@pytest.mark.parametrize(
    "data",
    [
        {},
        [],
        "text",
        {"status": "active"},
        {"status": [1, 2]},
        {"status": ["active"], "events": "nope"},
        {"status": ["active"], "events": ["nope"]},
        {"events": [{"eventAction": "expiration", "eventDate": "not a date"}]},
        {"events": [{"eventAction": "expiration", "eventDate": None}]},
    ],
)
def test_a_malformed_rdap_answer_is_refused(data: Any) -> None:
    with pytest.raises(domain.RdapError):
        domain.judge_rdap(data, T0, 30, 7)


class Odd(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        bodies = {
            "/domain/empty.test": b"{}",
            "/domain/shape.test": b'{"status": 5}',
            "/domain/date.test": b'{"events": [{"eventAction": "expiration", "eventDate": "x"}]}',
            "/domain/big.test": json.dumps(
                {"status": ["active"] + ["z" * 400] * 100, "events": []}
            ).encode(),
            "/domain/deep.test": b"[" * 100000,
            "/domain/junk.test": b"\xff\xfe",
        }
        body = bodies[self.path]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.mark.parametrize("name", ["empty", "shape", "date", "deep", "junk"])
def test_domain_run_turns_an_odd_answer_into_unknown(name: str) -> None:
    for url in _serve(Odd):
        obs = domain.run(check("domain", name=f"{name}.test", rdap_base=url), T0)
        assert obs.status is Status.UNKNOWN


def test_domain_run_keeps_a_large_status_list_within_the_limits() -> None:
    for url in _serve(Odd):
        obs = domain.run(check("domain", name="big.test", rdap_base=url), T0)
        assert obs.status is Status.HEALTHY
        assert len(str(obs.facts["rdap_status"])) <= 500


def test_plain_error_tells_a_missing_name_from_a_lookup_hiccup() -> None:
    from mvd.monitoring.monitors.common import plain_error

    missing = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    hiccup = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
    assert plain_error(missing)[0] == "This name does not exist."
    assert plain_error(hiccup) == (
        "The name could not be looked up right now.",
        "De naam kon nu niet worden opgezocht.",
    )


# -- tcp --------------------------------------------------------------------------------


def test_tcp_an_open_port_answers() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        port = server.getsockname()[1]
        observed = tcp.run(check("tcp", host="127.0.0.1", port=port), T0)
        assert observed.status is Status.HEALTHY
        assert observed.source == "monitoring.tcp"
        assert "connect_ms" in observed.metrics
    finally:
        server.close()


def test_tcp_a_closed_port_fails() -> None:
    spare = socket.socket()
    spare.bind(("127.0.0.1", 0))
    port = spare.getsockname()[1]
    spare.close()  # nothing listens there now
    observed = tcp.run(check("tcp", host="127.0.0.1", port=port, timeout_seconds=2), T0)
    assert observed.status is Status.FAILED


@pytest.mark.parametrize(
    "settings",
    [
        {"port": 22},
        {"host": "nas-a", "port": 0},
        {"host": "nas-a", "port": 70000},
        {"host": "nas-a", "port": "22"},
        {"host": "nas-a", "port": True},
        {"host": "nas-a/x", "port": 22},
        {"host": "user@nas-a", "port": 22},
    ],
)
def test_tcp_invalid_settings(settings: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"check site\.tcp"):
        tcp.validate(check("tcp", **settings))
