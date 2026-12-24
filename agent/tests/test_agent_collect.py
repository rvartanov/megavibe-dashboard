"""The agent's readers on synthetic input: Caddy configuration, ss output, Tailscale status,
the token file and the address check."""

from __future__ import annotations

import contextlib
import os
import socket
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mvd_agent import collect, messages
from mvd_agent.client import AgentError, call, check_url, read_token, write_token

from .listening import answering

CONFIG = {
    "apps": {
        "http": {
            "servers": {
                "srv0": {
                    "routes": [
                        {
                            "match": [{"host": ["app.example.test", "www.example.test"]}],
                            "handle": [
                                {
                                    "handler": "subroute",
                                    "routes": [
                                        {
                                            "handle": [
                                                {
                                                    "handler": "reverse_proxy",
                                                    "upstreams": [{"dial": "127.0.0.1:8080"}],
                                                }
                                            ]
                                        }
                                    ],
                                }
                            ],
                        },
                        {"match": [{"path": ["/x"]}], "handle": [{"handler": "static_response"}]},
                        "not a route",
                    ]
                }
            }
        }
    }
}


def test_sites_list_hosts_with_their_upstreams() -> None:
    assert collect.sites(CONFIG) == [
        {"host": "app.example.test", "managed": False, "upstreams": ["127.0.0.1:8080"]},
        {"host": "www.example.test", "managed": False, "upstreams": ["127.0.0.1:8080"]},
    ]
    assert collect.sites(None) == []
    assert collect.sites({"apps": {"http": {"servers": []}}}) == []


def test_the_admin_interface_is_only_read_on_this_machine() -> None:
    assert collect.caddy_config("http://admin.example.test:2019") is None


def test_ss_lines_become_listeners() -> None:
    text = (
        'LISTEN 0 4096 127.0.0.1:8080 0.0.0.0:* users:(("app-a",pid=11,fd=3))\n'
        "LISTEN 0 4096 [::]:22 [::]:*\n"
        "LISTEN 0 4096 *:443 *:*\n"
        "LISTEN 0 4096 [fe80::1%eth0]:5353 [::]:*\n"
        "garbage\n"
        "LISTEN 0 1 127.0.0.1:99999 0.0.0.0:*\n"
    )
    assert collect.parse_ss(text) == [
        {"bind": "::", "port": 22, "process": None},
        {"bind": "*", "port": 443, "process": None},
        {"bind": "fe80::1", "port": 5353, "process": None},
        {"bind": "127.0.0.1", "port": 8080, "process": "app-a"},
    ]


def test_tailscale_serve_and_funnel_entries() -> None:
    status = {
        "TCP": {
            "443": {"HTTPS": True},
            "8443": {"HTTPS": True},
            "2222": {"TCPForward": "127.0.0.1:22"},
        },
        "Web": {
            "node-a.tail-example.ts.net:443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}
            },
            "node-a.tail-example.ts.net:8443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:28443"}}
            },
        },
        "AllowFunnel": {"node-a.tail-example.ts.net:8443": True},
    }
    assert collect.parse_serve(status) == [
        {"port": 443, "target": "/ -> http://127.0.0.1:8080", "funnel": False},
        {"port": 2222, "target": "tcp -> 127.0.0.1:22", "funnel": False},
        {"port": 8443, "target": "/ -> http://127.0.0.1:28443", "funnel": True},
    ]
    assert collect.parse_serve(None) == []


def test_certificates_skip_wildcards_and_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(collect, "certificate", lambda host: seen.append(host) or {"host": host})
    collect.certificates(["app.example.test", "*.example.test", "10.0.0.1", "localhost"])
    assert seen == ["app.example.test"]


HOST = "app.example.test"
UNKNOWN = {
    "host": HOST,
    "issuer": None,
    "not_before": None,
    "not_after": None,
    "verified": None,
}


@contextlib.contextmanager
def tls_server(pem: Path, start: datetime, end: datetime, names: list[str]) -> Iterator[int]:
    """A TLS server on loopback with a certificate of its own for ``names``."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example CA")])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), False)
        .sign(key, hashes.SHA256())
    )
    pem.write_bytes(
        made.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    with socket.create_server(("127.0.0.1", 0)) as listening:

        def serve() -> None:
            with contextlib.suppress(OSError):  # until the listener closes
                while True:
                    raw, _peer = listening.accept()
                    with raw, contextlib.suppress(OSError):
                        context.wrap_socket(raw, server_side=True).close()

        with answering(listening, serve):
            yield listening.getsockname()[1]


@pytest.mark.parametrize("age", [timedelta(hours=1), timedelta(days=2)], ids=["valid", "expired"])
def test_a_certificate_is_reported_with_its_dates_and_whether_it_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: timedelta
) -> None:
    start = datetime.now(UTC).replace(microsecond=0) - age
    end = start + timedelta(hours=12)
    pem = tmp_path / "server.pem"
    found = {
        "host": HOST,
        "issuer": "Example CA",
        "not_before": start.isoformat(),
        "not_after": end.isoformat(),
    }
    with tls_server(pem, start, end, [HOST]) as port:
        # Not trusted here: the dates are still read, so an expiry cannot go unnoticed.
        assert collect.certificate(HOST, port) == {**found, "verified": False}
        monkeypatch.setenv("SSL_CERT_FILE", str(pem))
        trusted = end > datetime.now(UTC)
        assert collect.certificate(HOST, port) == {**found, "verified": trusted}


def test_a_certificate_for_another_name_says_nothing_about_this_one(tmp_path: Path) -> None:
    start = datetime.now(UTC) - timedelta(hours=1)
    pem = tmp_path / "server.pem"
    with tls_server(pem, start, start + timedelta(hours=12), ["other.example.test"]) as port:
        assert collect.certificate(HOST, port) == UNKNOWN


def test_a_host_that_does_not_answer_has_an_unknown_certificate() -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
    assert collect.certificate(HOST, port) == UNKNOWN


def test_the_token_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "token"
    write_token(path, "secret-token")
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_token(path) == "secret-token"
    os.chmod(path, 0o644)
    with pytest.raises(AgentError, match="0600"):
        read_token(path)
    with pytest.raises(AgentError, match="cannot read"):
        read_token(tmp_path / "missing")


def test_the_address_must_be_https() -> None:
    assert check_url("https://mvd.example.test/") == "https://mvd.example.test"
    assert check_url("http://127.0.0.1:8790") == "http://127.0.0.1:8790"
    for bad in ("http://mvd.example.test", "https://u:p@mvd.example.test", "ftp://x"):
        with pytest.raises(AgentError):
            check_url(bad)


def test_hosts_inside_subroutes_are_found() -> None:
    config = {
        "apps": {
            "http": {
                "servers": {
                    "srv0": {
                        "routes": [
                            {
                                "handle": [
                                    {
                                        "handler": "subroute",
                                        "routes": [
                                            {
                                                "match": [{"host": ["inner.example.test"]}],
                                                "handle": [
                                                    {
                                                        "handler": "reverse_proxy",
                                                        "upstreams": [{"dial": "127.0.0.1:9001"}],
                                                    }
                                                ],
                                            }
                                        ],
                                    }
                                ]
                            },
                            {
                                "match": [{"host": ["outer.example.test"]}],
                                "handle": [
                                    {
                                        "handler": "subroute",
                                        "routes": [
                                            {
                                                "handle": [
                                                    {
                                                        "handler": "reverse_proxy",
                                                        "upstreams": [{"dial": "127.0.0.1:9002"}],
                                                    }
                                                ]
                                            }
                                        ],
                                    }
                                ],
                            },
                        ]
                    }
                }
            }
        }
    }
    assert collect.sites(config) == [
        {"host": "inner.example.test", "managed": False, "upstreams": ["127.0.0.1:9001"]},
        {"host": "outer.example.test", "managed": False, "upstreams": ["127.0.0.1:9002"]},
    ]


def test_messages_follow_the_operator_language() -> None:
    assert "https" in messages.text_in("nl", "error.url_scheme")
    assert messages.language({"LANG": "nl_NL.UTF-8"}) == "nl"
    assert messages.language({"MVD_LANG": "en", "LANG": "nl_NL.UTF-8"}) == "en"
    assert messages.language({"LANG": "C.UTF-8"}) == "en"
    assert set(messages.TEXTS["nl"]) == set(messages.TEXTS["en"])


def test_authenticated_calls_do_not_follow_redirects() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: list[str | None] = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization"))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/next")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Redirect)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        with pytest.raises(AgentError) as caught:
            call(base, "GET", "/first", token="secret-token")
        assert caught.value.key == "error.redirect"
        assert len(seen) == 1  # the redirect target was never asked
    finally:
        server.shutdown()


def test_serve_entries_in_foreground_and_services_scopes() -> None:
    status = {
        "Foreground": {
            "abc": {
                "Web": {
                    "node.example.test:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:1"}}}
                },
                "AllowFunnel": {"node.example.test:8443": True},
            }
        },
        "Services": {"svc:a": {"TCP": {"9000": {"TCPForward": "127.0.0.1:9001"}}}},
    }
    assert collect.parse_serve(status) == [
        {"port": 8443, "target": "/ -> http://127.0.0.1:1", "funnel": True},
        {"port": 9000, "target": "tcp -> 127.0.0.1:9001", "funnel": False},
    ]


def test_a_large_report_is_shortened_to_fit() -> None:
    from mvd_agent import cli

    report = {
        "version": "0",
        "caddy": {
            "version": None,
            "sites": [
                {
                    "host": f"site-number-{i}.example.test",
                    "managed": False,
                    "upstreams": [
                        f"backend-{j}.internal.example.test:{10000 + j}" for j in range(20)
                    ],
                }
                for i in range(500)
            ],
        },
        "listeners": [{"bind": "127.0.0.1", "port": p, "process": "x"} for p in range(1, 501)],
        "certificates": [],
        "tailscale": [],
    }
    assert cli._size(report) > cli.REPORT_BUDGET
    small = cli.fit(report)
    assert cli._size(small) <= cli.REPORT_BUDGET
    assert small["caddy"]["sites"]
    assert small["listeners"]


def test_a_tcp_forwarder_keeps_its_funnel_flag() -> None:
    status = {
        "TCP": {"443": {"TCPForward": "127.0.0.1:9443"}},
        "AllowFunnel": {"node.example.test:443": True},
    }
    assert collect.parse_serve(status) == [
        {"port": 443, "target": "tcp -> 127.0.0.1:9443", "funnel": True}
    ]
