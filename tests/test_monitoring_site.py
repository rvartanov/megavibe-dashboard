"""The `site` monitor type, against local servers with synthetic certificates."""

from __future__ import annotations

import errno
import socket
import ssl
import struct
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import handshake, http, net, site
from mvd.monitoring.registry import Check

T0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
SITE = "www.example.test"
INTERNAL = "vault.example.test"
GOOD = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
KNOWS_MLKEM = ssl.OPENSSL_VERSION_INFO >= (3, 5)


@pytest.fixture(scope="module")
def cert(tmp_path_factory: pytest.TempPathFactory) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic test")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("*.example.test")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("cert") / "site.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    return path


# What a server says to a Host: (status, headers, body), or None to close the connection.
Answer = tuple[int, dict[str, str], bytes] | None


class Estate:
    """One public machine: https and plain HTTP on 127.0.0.1, with an answer per name."""

    def __init__(self, cert: Path) -> None:
        self.https: dict[str, Answer] = {SITE: (200, dict(GOOD), b"hello")}
        self.http: dict[str, Answer] = {SITE: (308, {"Location": f"https://{SITE}/"}, b"")}
        self.other: Answer = (421, {}, b"")  # every name that is not listed
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert)
        self._servers = [self._serve(self.https, True), self._serve(self.http, False)]
        self.port, self.http_port = (s.server_address[1] for s in self._servers)

    def _serve(self, answers: dict[str, Answer], secure: bool) -> ThreadingHTTPServer:
        estate = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                name = self.headers.get("Host", "").split(":")[0]
                answer = answers.get(name, estate.other)
                if answer is None:
                    self.close_connection = True
                    return
                status, headers, body = answer
                self.send_response(status)
                for key, value in headers.items():
                    for one in value.split("\n"):
                        self.send_header(key, one)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        class Server(ThreadingHTTPServer):
            def finish_request(self, request: Any, client_address: Any) -> None:
                if secure:
                    try:
                        request = estate.context.wrap_socket(request, server_side=True)
                    except OSError:
                        return
                super().finish_request(request, client_address)
                if secure:
                    request.close()

            def handle_error(self, request: Any, client_address: Any) -> None:
                pass

        server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        return server

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


@pytest.fixture
def estate(cert: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Estate]:
    made = Estate(cert)

    def getaddrinfo(host: str, port: object, proto: int = 0) -> list[Any]:
        if host != SITE:
            raise socket.gaierror(socket.EAI_NONAME, "unknown")
        return [(socket.AF_INET, 0, 0, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(net, "_getaddrinfo", getaddrinfo)
    monkeypatch.setattr(net, "is_public", lambda address: address.startswith("127."))
    monkeypatch.setattr(site, "HTTP_PORT", made.http_port)
    monkeypatch.setattr(site, "_context", lambda: ssl.create_default_context(cafile=str(cert)))
    yield made
    made.close()


@pytest.fixture
def quantum(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests about something else: the server has post-quantum, whatever OpenSSL this is."""
    monkeypatch.setattr(handshake, "post_quantum", lambda *a: True)


def look(estate: Estate, *internal: str, **settings: object) -> Observation:
    return site.run(
        Check(
            id="www.site",
            system="www",
            type="site",
            interval_seconds=3600,
            severity=2,
            settings={
                "url": f"https://{SITE}:{estate.port}/",
                "internal_names": list(internal),
                **settings,
            },
        ),
        T0,
    )


# -- the whole check -------------------------------------------------------------------------


@pytest.mark.usefixtures("quantum")
def test_a_site_that_is_set_up_safely_is_healthy(estate: Estate) -> None:
    obs = look(estate, INTERNAL)
    assert obs.status is Status.HEALTHY, obs.summary_en
    assert obs.source == "monitoring.site"
    assert obs.facts == {
        "status_code": 200,
        "old_tls": False,
        "post_quantum": True,
        "ipv6": False,
    }


# -- IPv4 and IPv6 ---------------------------------------------------------------------------


@pytest.fixture
def two_sides(estate: Estate, cert: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Estate]:
    """The site also has an IPv6 address, on a machine of its own (which is returned). The
    connection is led there by hand, so the test needs no IPv6."""
    other = Estate(cert)
    v6 = "2001:db8::1"
    monkeypatch.setattr(
        net,
        "_getaddrinfo",
        lambda host, *a, **k: [(0, 0, 0, "", (address, 0)) for address in ("127.0.0.1", v6)],
    )
    monkeypatch.setattr(net, "is_public", lambda address: True)
    ports = {estate.port: other.port, estate.http_port: other.http_port}
    real = socket.create_connection

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        host, port = address
        return real(("127.0.0.1", ports[port] if host == v6 else port), timeout=timeout)

    monkeypatch.setattr(socket, "create_connection", connect)
    yield other
    other.close()


@pytest.mark.usefixtures("quantum")
def test_both_sides_the_same_is_healthy(estate: Estate, two_sides: Estate) -> None:
    obs = look(estate)
    assert obs.status is Status.HEALTHY, obs.summary_en
    assert obs.facts["ipv6"] is True


@pytest.mark.usefixtures("quantum")
def test_a_finding_says_which_side_it_holds_for(estate: Estate, two_sides: Estate) -> None:
    del two_sides.https[SITE][1]["Referrer-Policy"]  # type: ignore[index]
    obs = look(estate)
    assert obs.status is Status.DEGRADED
    assert obs.summary_en == "IPv6: Referrer-Policy is missing or too weak."
    del estate.https[SITE][1]["Referrer-Policy"]  # type: ignore[index]
    assert look(estate).summary_en == "Referrer-Policy is missing or too weak."


@pytest.mark.usefixtures("quantum")
def test_another_answer_over_ipv6_is_noticed(estate: Estate, two_sides: Estate) -> None:
    two_sides.https[SITE] = (200, {**GOOD, "Content-Type": "text/plain"}, b"default")
    obs = look(estate)
    assert obs.status is Status.DEGRADED
    assert obs.summary_nl == "IPv4 en IPv6 geven niet hetzelfde antwoord."


@pytest.mark.usefixtures("quantum")
def test_a_side_that_does_not_answer_is_failed(estate: Estate, two_sides: Estate) -> None:
    two_sides.close()
    obs = look(estate)
    assert obs.status is Status.FAILED
    assert obs.summary_en.startswith("IPv6: The connection was refused.")


@pytest.mark.usefixtures("quantum")
def test_an_internal_name_only_on_ipv6_is_failed(estate: Estate, two_sides: Estate) -> None:
    two_sides.https[INTERNAL] = (200, {}, b"x")  # a body of one byte is a page too
    assert look(estate, INTERNAL).status is Status.FAILED


@pytest.mark.usefixtures("quantum", "two_sides")
def test_a_machine_without_ipv6_cannot_tell(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    onward = socket.create_connection

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        if ":" in address[0]:
            raise OSError(errno.ENETUNREACH, "no route")
        return onward(address, timeout=timeout)

    monkeypatch.setattr(socket, "create_connection", connect)
    obs = look(estate, INTERNAL)
    assert obs.status is Status.UNKNOWN
    assert "IPv6" in obs.summary_en
    assert INTERNAL in obs.summary_en
    estate.https[INTERNAL] = (200, {}, b"vault")  # what IPv4 shows still counts
    assert look(estate, INTERNAL).status is Status.FAILED


# -- each part -------------------------------------------------------------------------------


@pytest.mark.skipif(not KNOWS_MLKEM, reason="this OpenSSL has no ML-KEM")
def test_post_quantum_against_a_real_server(estate: Estate) -> None:
    assert look(estate).facts["post_quantum"] is True
    estate.context.set_ecdh_curve("prime256v1")
    obs = look(estate)
    assert obs.facts["post_quantum"] is False
    assert obs.status is Status.DEGRADED
    assert "X25519MLKEM768" in obs.summary_nl


@pytest.mark.usefixtures("quantum")
def test_an_old_tls_version_is_degraded(estate: Estate) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        estate.context.minimum_version = ssl.TLSVersion.TLSv1
    estate.context.set_ciphers("ALL:@SECLEVEL=0")
    obs = look(estate)
    assert obs.facts["old_tls"] is True
    assert obs.status is Status.DEGRADED
    assert obs.summary_en == "Accepts TLS older than 1.2."


@pytest.mark.usefixtures("quantum")
@pytest.mark.parametrize(
    "answer",
    [(200, {}, b"hello"), (301, {"Location": "http://www.example.test/x"}, b""), (302, {}, b"")],
)
def test_plain_http_that_does_not_redirect_to_https(estate: Estate, answer: Answer) -> None:
    estate.http[SITE] = answer
    obs = look(estate)
    assert obs.status is Status.DEGRADED
    assert obs.summary_en == "Plain HTTP does not redirect to https."


@pytest.mark.usefixtures("quantum")
def test_no_plain_http_at_all_is_fine(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        monkeypatch.setattr(site, "HTTP_PORT", spare.getsockname()[1])
    assert look(estate).status is Status.HEALTHY


@pytest.mark.usefixtures("quantum")
def test_a_page_that_does_not_answer_200_is_unknown(estate: Estate) -> None:
    estate.https[SITE] = (302, {**GOOD, "Location": "/login"}, b"")
    obs = look(estate)
    assert obs.status is Status.UNKNOWN
    assert "302" in obs.summary_nl


def test_an_untrusted_certificate_is_failed(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site, "_context", ssl.create_default_context)
    obs = look(estate)
    assert obs.status is Status.FAILED
    assert "not trusted" in obs.summary_en


def test_a_site_on_a_private_address_is_unknown(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(net, "is_public", lambda address: False)
    obs = look(estate, INTERNAL)
    assert obs.status is Status.UNKNOWN
    assert "private address" in obs.summary_en


def test_a_part_that_cannot_be_measured_is_unknown_never_healthy(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unclear(*args: object) -> bool:
        raise handshake.Unclear("x")

    monkeypatch.setattr(handshake, "post_quantum", unclear)
    obs = look(estate)
    assert obs.status is Status.UNKNOWN
    assert "post_quantum" not in obs.facts


# -- internal names --------------------------------------------------------------------------


@pytest.mark.usefixtures("quantum")
@pytest.mark.parametrize(
    "answer",
    [
        (200, {}, b"vault"),
        (401, {}, b""),
        (302, {"Location": "/login"}, b""),
        (404, {}, b"not here"),
        (200, {}, b""),
        (502, {}, b""),
    ],
)
@pytest.mark.parametrize("plain", [False, True])
def test_an_internal_name_that_answers_is_failed(
    estate: Estate, answer: Answer, plain: bool
) -> None:
    (estate.http if plain else estate.https)[INTERNAL] = answer
    del estate.https[SITE][1]["Referrer-Policy"]  # type: ignore[index]
    obs = look(estate, INTERNAL, "other.example.test")
    assert obs.status is Status.FAILED
    # The worst comes first, the rest is still told.
    assert obs.summary_en.startswith(f"Internal name answers on the public side: {INTERNAL}.")
    assert "Referrer-Policy" in obs.summary_en


@pytest.mark.usefixtures("quantum")
@pytest.mark.parametrize(
    "other",
    [
        None,
        (403, {}, b"no"),
        (421, {}, b""),
        (404, {}, b"not here"),
        (200, {}, b""),
        (503, {}, b"no backend"),
        (400, {}, b""),
        (301, {"Location": f"https://{SITE}/"}, b""),
    ],
)
def test_what_a_server_says_to_any_unknown_name_is_a_refusal(estate: Estate, other: Answer) -> None:
    estate.other = other
    assert look(estate, INTERNAL).status is Status.HEALTHY


@pytest.mark.usefixtures("quantum")
def test_a_404_of_its_own_is_an_answer(estate: Estate) -> None:
    estate.other = (404, {}, b"unknown host")
    estate.https[INTERNAL] = (404, {"Content-Type": "application/json"}, b'{"detail":"no"}')
    assert look(estate, INTERNAL).status is Status.FAILED


@pytest.mark.usefixtures("quantum")
def test_the_public_page_itself_for_every_name_is_no_leak(estate: Estate) -> None:
    estate.other = estate.https[SITE]
    estate.http[INTERNAL] = None
    assert look(estate, INTERNAL).status is Status.HEALTHY


@pytest.mark.usefixtures("quantum")
def test_a_server_that_gives_every_name_a_page_is_failed(estate: Estate) -> None:
    estate.other = (200, {}, b"the default app")
    assert look(estate, INTERNAL).status is Status.FAILED


@pytest.mark.usefixtures("quantum")
def test_a_tls_refusal_of_the_name_is_no_answer(estate: Estate) -> None:
    def pick(sock: ssl.SSLObject, name: str | None, context: ssl.SSLContext) -> int | None:
        return None if name == SITE else ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

    estate.context.sni_callback = pick
    estate.other = (200, {}, b"never reached over TLS")
    estate.http[INTERNAL] = None
    assert look(estate, INTERNAL).status is Status.HEALTHY


@pytest.mark.usefixtures("quantum")
def test_the_public_address_of_the_internal_name_itself_is_asked_too(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = {SITE: "127.0.0.1", INTERNAL: "127.0.0.2"}
    monkeypatch.setattr(
        net, "_getaddrinfo", lambda host, *a, **k: [(0, 0, 0, "", (table[host], 0))]
    )
    asked: list[str] = []
    monkeypatch.setattr(site, "answers", lambda n, address, *a: asked.append(address))
    monkeypatch.setattr(site, "_open", lambda *a: True)
    look(estate, INTERNAL)
    assert set(asked) == {"127.0.0.1", "127.0.0.2"}


@pytest.mark.usefixtures("quantum")
def test_names_that_time_does_not_allow_are_unknown(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: object) -> bool:
        raise net.DeadlineExceeded

    monkeypatch.setattr(site, "answers", slow)
    obs = look(estate, INTERNAL)
    assert obs.status is Status.UNKNOWN
    assert INTERNAL in obs.summary_nl


# -- headers ---------------------------------------------------------------------------------


def gaps(**changed: str | None) -> str:
    headers = {k.lower(): v for k, v in GOOD.items()}
    for name, value in changed.items():
        key = name.replace("_", "-")
        if value is None:
            headers.pop(key, None)
        else:
            headers[key] = value
    findings = site.Findings()
    site.judge_headers(headers, findings)
    assert all(status is Status.DEGRADED for status, _, _ in findings.items)
    return " ".join(en for _, en, _ in findings.items)


def test_good_headers_have_no_gaps() -> None:
    assert gaps() == ""


@pytest.mark.parametrize(
    "value", [None, "max-age=0", "max-age=86400", "includeSubDomains", "max-age=x"]
)
def test_hsts(value: str | None) -> None:
    assert "Strict-Transport-Security" in gaps(strict_transport_security=value)


@pytest.mark.parametrize(
    ("policy", "gap"),
    [
        (None, "Policy is missing"),
        ("default-src 'self' 'unsafe-eval'; frame-ancestors 'none'", "unsafe-eval"),
        ("default-src 'self'; script-src 'unsafe-eval'; frame-ancestors 'none'", "unsafe-eval"),
        ("frame-ancestors 'none'", "unsafe-eval"),  # nothing limits scripts at all
        ("default-src 'unsafe-eval'; script-src 'self'; frame-ancestors 'none'", ""),
        # Two policies: a browser enforces both, so one that blocks is enough.
        ("script-src 'unsafe-eval', default-src 'self'; frame-ancestors 'self'", ""),
        ("default-src 'self'", "frame"),
        ("default-src 'self'; frame-ancestors *", "frame"),
        ("default-src 'self'; frame-ancestors https:", "frame"),
        ("default-src 'self'; frame-ancestors https://*", "frame"),
        ("default-src 'self'; frame-ancestors *:*", "frame"),
        ("default-src 'self'; frame-ancestors https://*.example.test", ""),
    ],
)
def test_content_security_policy(policy: str | None, gap: str) -> None:
    found = gaps(content_security_policy=policy)
    assert gap in found if gap else found == ""


def test_framing_may_also_be_limited_by_the_older_header() -> None:
    assert gaps(content_security_policy="default-src 'self'", x_frame_options="DENY") == ""
    assert "frame" in gaps(content_security_policy="default-src 'self'", x_frame_options="ALLOWALL")
    # frame-ancestors wins from the older header in a browser.
    open_policy = "default-src 'self'; frame-ancestors *"
    assert "frame" in gaps(content_security_policy=open_policy, x_frame_options="DENY")


@pytest.mark.parametrize("value", [None, "unsafe-url", "nonsense", "same-origin, unsafe-url"])
def test_referrer_policy(value: str | None) -> None:
    assert "Referrer-Policy" in gaps(referrer_policy=value)


def test_nosniff() -> None:
    assert "X-Content-Type-Options" in gaps(x_content_type_options=None)


@pytest.mark.usefixtures("quantum")
def test_a_repeated_header_is_read_as_one_list(estate: Estate) -> None:
    policies = "default-src 'self'\nframe-ancestors 'none'"
    estate.https[SITE] = (200, {**GOOD, "Content-Security-Policy": policies}, b"hello")
    assert look(estate).status is Status.HEALTHY


# -- the hand-written hello ------------------------------------------------------------------


def _once(answer: Callable[[socket.socket], None]) -> int:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            conn.recv(4096)
            answer(conn)
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return int(server.getsockname()[1])


def _hello_answer(version: int, random: bytes, extensions: dict[int, bytes]) -> bytes:
    ext = b"".join(struct.pack("!HH", n, len(d)) + d for n, d in extensions.items())
    body = struct.pack("!H", version) + random + b"\x00" + b"\x13\x01\x00"
    body += struct.pack("!H", len(ext)) + ext
    record = b"\x02" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x03" + struct.pack("!H", len(record)) + record


RETRY = {43: b"\x03\x04", 51: b"\x11\xec"}


def _ask(answer: bytes, question: Any = handshake.post_quantum) -> bool:
    port = _once(lambda conn: conn.sendall(answer))
    return bool(question(SITE, "127.0.0.1", port, net.Deadline(3)))


def test_a_retry_that_names_the_group_is_post_quantum() -> None:
    assert _ask(_hello_answer(0x0303, handshake.RETRY_RANDOM, RETRY)) is True


@pytest.mark.parametrize("answer", [b"\x15\x03\x03\x00\x02\x02\x28", b""])
def test_an_alert_or_a_closed_connection_is_a_refusal(answer: bytes) -> None:
    assert _ask(answer) is False


@pytest.mark.parametrize(
    "answer",
    [
        b"HTTP/1.1 400 Bad Request\r\n\r\n",
        b"\x16\x03\x03\x00\x01\x02",
        b"\x16\x03\x03\x00\x04\x02\x00\x00\x00",
        _hello_answer(0x0303, b"r" * 32, RETRY),  # an ordinary hello: no retry
        _hello_answer(0x0303, handshake.RETRY_RANDOM, {**RETRY, 51: b"\x00\x1d"}),
    ],
)
def test_any_other_answer_settles_nothing(answer: bytes) -> None:
    with pytest.raises(OSError, match=r"answer|hello"):
        _ask(answer)


def test_an_old_hello_reads_the_version_the_server_picks() -> None:
    assert _ask(_hello_answer(0x0301, b"r" * 32, {}), handshake.old_tls) is True
    warned = b"\x15\x03\x01\x00\x02\x01\x70"  # "unrecognized name", and on it goes
    assert _ask(warned + _hello_answer(0x0302, b"r" * 32, {}), handshake.old_tls) is True
    with pytest.raises(handshake.Unclear):
        _ask(_hello_answer(0x0303, b"r" * 32, {}), handshake.old_tls)


def test_a_server_that_says_nothing_ends_at_the_deadline() -> None:
    port = _once(lambda conn: time.sleep(3))
    started = time.monotonic()
    with pytest.raises(net.DeadlineExceeded):
        handshake.post_quantum(SITE, "127.0.0.1", port, net.Deadline(0.3))
    assert time.monotonic() - started < 2


def test_the_socket_running_out_first_is_the_deadline_too(monkeypatch: pytest.MonkeyPatch) -> None:
    def out_of_time(*args: object) -> bytes:
        raise TimeoutError("timed out")

    monkeypatch.setattr(handshake, "_read", out_of_time)
    with pytest.raises(net.DeadlineExceeded):
        _ask(b"")


# -- settings --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"url": "http://www.example.test/"},
        {"url": "https://user@www.example.test/"},
        {"url": "https://www.example.test:x/"},
        {"url": "https://localhost/"},
        {"url": "https://192.0.2.5/"},
        {"url": "https://www.example.test/", "internal_name": ["vault.example.test"]},
        {"url": "https://www.example.test/", "internal_names": ["vault.example.test\n"]},
        {"url": "https://www.example.test/", "internal_names": "vault.example.test"},
        {"url": "https://www.example.test/", "internal_names": ["https://vault.example.test"]},
        {"url": "https://www.example.test/", "internal_names": ["WWW.example.test"]},
        {"url": "https://www.example.test/", "internal_names": ["a.example.test"] * 21},
        {"url": "https://www.example.test/", "timeout_seconds": 0},
    ],
)
def test_invalid_settings(settings: dict[str, object]) -> None:
    check = Check("www.site", "www", "site", 3600, 2, settings)
    with pytest.raises(ValueError, match=r"check www\.site"):
        site.validate(check)


def test_a_complete_answer_on_a_closing_connection_is_read() -> None:
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello"
    port = _once(lambda conn: conn.sendall(answer))
    settings: dict[str, object] = {"url": f"http://127.0.0.1:{port}/", "contains": "hello"}
    assert http.run(Check("a", "a", "http", 60, 1, settings), T0).status is Status.HEALTHY


def test_the_http_type_still_reads_a_closed_connection_as_failed() -> None:
    port = _once(lambda conn: None)
    settings: dict[str, object] = {"url": f"http://127.0.0.1:{port}/"}
    obs = http.run(Check("a", "a", "http", 60, 1, settings), T0)
    assert obs.status is Status.FAILED
    assert obs.summary_en == "The connection was broken off."
