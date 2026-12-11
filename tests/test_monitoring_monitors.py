"""The pull monitor types, against local servers and fakes. Synthetic data only."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from mvd.monitoring.model import Status
from mvd.monitoring.monitors import dns, domain, http, tls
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
    assert obs.summary_nl.startswith("Geen antwoord")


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
    monkeypatch.setattr(dns, "resolve", lambda host: {"192.0.2.10"})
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
