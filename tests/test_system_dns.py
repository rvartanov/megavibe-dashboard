"""DNS read from the provider (ADR 0006 step 4, read only): a signed, read-only token, every
record of the zones, each marked public or private. The provider is faked. Synthetic data
only."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core import secret_file
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import dns
from mvd.system.dns import Dns, Settings, TransIP, reach, settings_from_env
from mvd.system.errors import StateError

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ENTRIES = {
    "example.test": [
        {"name": "@", "expire": 300, "type": "A", "content": "203.0.113.10"},
        {"name": "app", "expire": 300, "type": "A", "content": "100.64.0.5"},
        {"name": "app", "expire": 300, "type": "AAAA", "content": "fd7a:115c:a1e0::5"},
        {"name": "www", "expire": 3600, "type": "CNAME", "content": "@"},
        {"name": "@", "expire": 3600, "type": "mx", "content": "10 mail.example.test."},
        {"name": "odd", "expire": True, "type": "TXT", "content": "v=spf1 -all"},
        "not a record",
    ],
    "example.nl": [{"name": "@", "expire": 300, "type": "A", "content": "198.51.100.7"}],
}


class Provider:
    """A fake TransIP: checks the signature on /auth and counts calls."""

    def __init__(self) -> None:
        self.auths = 0
        self.gets: list[str] = []
        self.down = False
        self.domains = list(ENTRIES)

    def __call__(self, request: urllib.request.Request) -> bytes:
        if self.down:
            raise StateError("dns_unavailable", "down")
        path = request.full_url.removeprefix(dns.API)
        if path == "/auth":
            body = request.data
            assert isinstance(body, bytes)
            signature = base64.b64decode(request.get_header("Signature") or "")
            KEY.public_key().verify(signature, body, padding.PKCS1v15(), hashes.SHA512())
            asked = json.loads(body)
            assert asked["read_only"] is True
            assert asked["login"] == "account-a"
            self.auths += 1
            return json.dumps({"token": f"tok-{self.auths}"}).encode()
        assert request.get_header("Authorization") == f"Bearer tok-{self.auths}"
        self.gets.append(path)
        if path == "/domains":
            return json.dumps({"domains": [{"name": n} for n in self.domains]}).encode()
        zone = path.removeprefix("/domains/").removesuffix("/dns")
        return json.dumps({"dnsEntries": ENTRIES[zone]}).encode()


def key_file(tmp_path: Path, mode: int = 0o600) -> Path:
    path = tmp_path / "transip.pem"
    path.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.chmod(mode)
    return path


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_records_are_read_and_marked_public_or_private(tmp_path: Path) -> None:
    provider = Provider()
    client = TransIP(Settings("account-a", key_file(tmp_path)), fetch=provider)
    assert client.zones() == ["example.nl", "example.test"]
    records = {(r.name, r.type): r for r in client.records("example.test")}
    assert records[("@", "A")].reach == "public"
    assert records[("app", "A")].reach == "private"
    assert records[("app", "AAAA")].reach == "private"
    assert records[("www", "CNAME")].reach == "public"
    assert records[("@", "MX")].content == "10 mail.example.test."
    assert records[("odd", "TXT")].ttl == 0
    assert len(records) == 6
    assert provider.auths == 1  # one token for all reads


def test_the_token_is_renewed_before_it_runs_out(tmp_path: Path) -> None:
    provider = Provider()
    clock = Clock()
    client = TransIP(Settings("account-a", key_file(tmp_path)), fetch=provider, clock=clock)
    client.records("example.nl")
    clock.now += dns.TOKEN_SECONDS - 61
    client.records("example.nl")
    assert provider.auths == 1
    clock.now += 2
    client.records("example.nl")
    assert provider.auths == 2


def test_zones_past_the_limit_are_counted(tmp_path: Path) -> None:
    provider = Provider()
    provider.domains = [f"zone-{i:03}.example" for i in range(dns.MAX_ZONES + 3)]
    client = TransIP(Settings("account-a", key_file(tmp_path), ()), fetch=provider)
    assert len(client.zones()) == dns.MAX_ZONES
    assert client.zones_left_out == 3


def test_configured_zones_limit_what_is_read(tmp_path: Path) -> None:
    provider = Provider()
    client = TransIP(Settings("account-a", key_file(tmp_path), ("example.nl",)), fetch=provider)
    assert client.zones() == ["example.nl"]
    assert "/domains" not in provider.gets


@pytest.mark.parametrize(
    ("kind", "content", "expected"),
    [
        ("A", "10.1.2.3", "private"),
        ("A", "192.168.1.1", "private"),
        ("A", "100.100.1.1", "private"),
        ("A", "8.8.8.8", "public"),
        ("AAAA", "2001:db8::1", "public"),
        ("AAAA", "fd00::1", "private"),
        ("A", "not-an-address", "public"),
        ("CNAME", "10.0.0.1", "public"),
    ],
)
def test_reach(kind: str, content: str, expected: str) -> None:
    assert reach(kind, content) == expected


def test_a_key_file_others_can_read_is_refused(tmp_path: Path) -> None:
    client = TransIP(Settings("account-a", key_file(tmp_path, 0o644)), fetch=Provider())
    with pytest.raises(StateError) as caught:
        client.zones()
    assert caught.value.code == "dns_settings_invalid"


@pytest.mark.parametrize("name_it", [False, True])
def test_the_systemd_credential_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name_it: bool
) -> None:
    """systemd gives the service a root-owned 0440 file, with or without the file setting."""
    creds = tmp_path / "credentials"
    creds.mkdir()
    key = key_file(tmp_path, 0o440).rename(creds / "dns-transip-key")
    creds.chmod(0o550)
    real = os.geteuid()
    monkeypatch.setattr(secret_file, "ROOT_UID", real)
    monkeypatch.setattr(os, "geteuid", lambda: real + 12345)
    env = {"MVD_DNS_TRANSIP_LOGIN": "account-a", "CREDENTIALS_DIRECTORY": str(creds)}
    if name_it:
        env["MVD_DNS_TRANSIP_KEY_FILE"] = str(key)
    made = settings_from_env(env)
    assert made is not None
    assert TransIP(made, fetch=Provider()).zones()
    # The same file is refused when it is not systemd's credentials directory.
    loose = TransIP(Settings("account-a", key), fetch=Provider())
    with pytest.raises(StateError) as caught:
        loose.zones()
    assert caught.value.code == "dns_settings_invalid"


def test_a_key_with_a_password_is_a_settings_error(tmp_path: Path) -> None:
    path = tmp_path / "locked.pem"
    path.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"secret"),
        )
    )
    path.chmod(0o600)
    client = TransIP(Settings("account-a", path), fetch=Provider())
    with pytest.raises(StateError) as caught:
        client.zones()
    assert caught.value.code == "dns_settings_invalid"


def test_settings_come_from_the_environment(tmp_path: Path) -> None:
    assert settings_from_env({}) is None
    made = settings_from_env(
        {
            "MVD_DNS_TRANSIP_LOGIN": "account-a",
            "CREDENTIALS_DIRECTORY": str(tmp_path),
            "MVD_DNS_ZONES": "Example.test., example.nl",
        }
    )
    assert made is not None
    assert made.key_file == tmp_path / "dns-transip-key"
    assert made.zones == ("example.test", "example.nl")
    with pytest.raises(StateError):
        settings_from_env({"MVD_DNS_TRANSIP_LOGIN": "account-a"})
    broken = Dns.from_env({"MVD_DNS_TRANSIP_LOGIN": "account-a"})
    with pytest.raises(StateError):
        broken.read()  # reported on use, never at start


def test_reads_are_kept_a_minute(tmp_path: Path) -> None:
    provider = Provider()
    clock = Clock()
    reader = Dns(TransIP(Settings("account-a", key_file(tmp_path)), fetch=provider), clock=clock)
    first = reader.read()
    assert first["configured"] is True
    assert [z["name"] for z in first["zones"]] == ["example.nl", "example.test"]
    calls = len(provider.gets)
    reader.read()
    assert len(provider.gets) == calls
    reader.read(fresh=True)
    assert len(provider.gets) == 2 * calls
    clock.now += dns.CACHE_SECONDS
    reader.read()
    assert len(provider.gets) == 3 * calls


# -- over HTTP ---------------------------------------------------------------------------


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, TestClient, Provider]]:
    provider = Provider()
    monkeypatch.setenv("MVD_DNS_TRANSIP_LOGIN", "account-a")
    monkeypatch.setenv("MVD_DNS_TRANSIP_KEY_FILE", str(key_file(tmp_path)))
    monkeypatch.setattr(dns, "_fetch", provider)
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core)), provider
    core.store.close()


def person(core: Core, name: str, **grant: str) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    if grant:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def test_a_system_viewer_sees_the_records(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, _ = world
    answer = client.get("/api/system/dns", headers=person(core, "viewer", role="system-viewer"))
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    assert body["configured"] is True
    zone = next(z for z in body["zones"] if z["name"] == "example.test")
    assert {
        "name": "app",
        "type": "A",
        "content": "100.64.0.5",
        "ttl": 300,
        "reach": "private",
    } in (zone["records"])


def test_without_the_grant_the_records_stay_hidden(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    answer = client.get("/api/system/dns", headers=person(core, "nobody"))
    assert answer.status_code == 403
    assert provider.auths == 0


def test_dns_alone_opens_the_domains_page_in_the_menu(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, _ = world
    dns_only = person(core, "dns-reader", pattern="system.dns.read")
    menu = client.get("/api/core/nav", headers=dns_only).json()
    assert [i["path"] for d in menu if d["domain"] == "system" for i in d["items"]] == ["/domains"]
    nobody = client.get("/api/core/nav", headers=person(core, "nobody")).json()
    assert all(d["domain"] != "system" for d in nobody)


def test_a_provider_outage_is_a_clear_error(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, provider = world
    provider.down = True
    answer = client.get("/api/system/dns", headers=person(core, "viewer", role="system-viewer"))
    assert answer.status_code == 502
    assert answer.json()["detail"]["code"] == "dns_unavailable"


def test_without_a_provider_dns_is_not_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MVD_DNS_TRANSIP_LOGIN", raising=False)
    core = build_core(tmp_path / "data")
    try:
        client = TestClient(create_app(core))
        answer = client.get("/api/system/dns", headers=person(core, "v", role="system-viewer"))
        assert answer.json() == {"configured": False, "zones": []}
    finally:
        core.store.close()


@pytest.fixture
def answering() -> Iterator[Callable[..., tuple[str, list[bytes]]]]:
    """A server on this machine that sends one made-up answer, and then drips when asked."""
    stop = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    # A backstop, so that a missing deadline fails the test instead of hanging it.
    backstop = threading.Timer(12, stop.set)
    backstop.start()

    def serve(answer: bytes, drip: bytes = b"") -> tuple[str, list[bytes]]:
        asked: list[bytes] = []

        def run() -> None:
            connection, _ = listener.accept()
            with connection, contextlib.suppress(OSError):
                asked.append(connection.recv(65536))
                connection.sendall(answer)
                while drip and not stop.wait(0.05):
                    connection.sendall(drip)

        threading.Thread(target=run, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}/domains", asked

    yield serve
    stop.set()
    backstop.cancel()
    listener.close()


def test_an_answer_that_breaks_off_is_a_provider_that_is_away(
    answering: Callable[..., tuple[str, list[bytes]]],
) -> None:
    url, _ = answering(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{")
    with pytest.raises(StateError) as told:
        dns._fetch(urllib.request.Request(url))  # noqa: S310 (this machine)
    assert told.value.code == "dns_unavailable"


@pytest.mark.parametrize(
    ("start", "drip"),
    [
        (b"HTTP/1.1 200 OK\r\nX-Slow: ", b"a"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n", b" "),
    ],
    ids=["head", "body"],
)
def test_a_provider_that_drips_its_answer_is_cut_off(
    answering: Callable[..., tuple[str, list[bytes]]],
    monkeypatch: pytest.MonkeyPatch,
    start: bytes,
    drip: bytes,
) -> None:
    monkeypatch.setattr(dns, "DEADLINE", 0.5)
    url, _ = answering(start, drip)
    began = time.monotonic()
    with pytest.raises(StateError) as told:
        dns._fetch(urllib.request.Request(url))  # noqa: S310 (this machine)
    assert told.value.code == "dns_unavailable"
    assert told.value.detail == "TimeoutError"
    assert time.monotonic() - began < 6


def test_a_request_goes_out_as_it_was_made(
    answering: Callable[..., tuple[str, list[bytes]]],
) -> None:
    url, asked = answering(b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\n\r\n")
    headers = {"Authorization": "Bearer made-up", "Content-Type": "application/json"}
    request = urllib.request.Request(  # noqa: S310 (this machine)
        url, data=b"{}", headers=headers, method="DELETE"
    )
    assert dns._fetch(request) == b""
    head, _, _ = asked[0].partition(b"\r\n\r\n")
    sent = head.decode().lower().split("\r\n")
    assert sent[0] == "delete /domains http/1.1"
    assert {
        "authorization: bearer made-up",
        "content-type: application/json",
        "content-length: 2",
    } <= set(sent)


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (
            b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\n\r\n",
            "provider answered 302",
        ),
        (
            b"HTTP/1.1 406 Not Acceptable\r\nContent-Length: 0\r\n\r\n",
            "provider answered 406",
        ),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n123456789", "answer too large"),
    ],
)
def test_an_answer_that_is_no_use_says_why(
    answering: Callable[..., tuple[str, list[bytes]]],
    monkeypatch: pytest.MonkeyPatch,
    answer: bytes,
    why: str,
) -> None:
    monkeypatch.setattr(dns, "MAX_RESPONSE_BYTES", 8)
    url, _ = answering(answer)
    with pytest.raises(StateError) as told:
        dns._fetch(urllib.request.Request(url))  # noqa: S310 (this machine)
    assert told.value.code == "dns_unavailable"
    assert told.value.detail == why
