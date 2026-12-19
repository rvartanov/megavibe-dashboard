"""The agent's readers on synthetic input: Caddy configuration, ss output, Tailscale status,
the token file and the address check."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from mvd_agent import collect
from mvd_agent.client import AgentError, check_url, read_token, write_token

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
