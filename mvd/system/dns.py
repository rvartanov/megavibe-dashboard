"""DNS at the provider (ADR 0006 decision 6): read in step 4, changed in step 5.

DNS is an API at the provider, not a machine, so the system domain talks to it itself. This
first step reads every record of the zones and shows them; nothing is changed. Each record is
marked ``public`` or ``private``: an ``A`` or ``AAAA`` record that points into a private range
(RFC 1918, the shared range Tailscale uses, unique local IPv6, loopback) only resolves to
something on the private network, so changing it later needs ``system.dns.manage``; anything
else resolves for the public and will need ``system.dns.publish``.

The first provider is TransIP (REST API v6). The account name, the zones and the private key
are server settings (Settings > DNS, ADR 0011): saved from the page, the key write only in the
vault (``mvd/dns-transip-key``), or set on the server, which wins and locks them:
``MVD_DNS_TRANSIP_LOGIN``, ``MVD_DNS_ZONES``, and ``MVD_DNS_TRANSIP_KEY_FILE`` or the systemd
credential ``dns-transip-key``; a key file must be private (:mod:`mvd.core.secret_file`).
Read tokens are asked read only and kept until shortly before they expire; a change asks a
short write token of its own (:mod:`mvd.system.dns_changes` decides what may change).
``MVD_DNS_ZONES`` (comma separated) limits the zones; without it every domain on the account
is read. MVD never changes a record from a page: these settings only feed the read-only
overview and the Concierge's change tools.
"""

from __future__ import annotations

import asyncio
import base64
import errno
import ipaddress
import json
import os
import secrets
import ssl
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mvd.core.paths import InsecurePathError
from mvd.core.secret_file import read_secret_file
from mvd.core.settings import SettingError
from mvd.core.settings import Settings as ServerSettings
from mvd.system.errors import StateError

API = "https://api.transip.nl/v6"
CREDENTIAL = "dns-transip-key"
# The server settings (Settings > DNS).
LOGIN = "system.dns.login"
ZONES = "system.dns.zones"
KEY = "system.dns.transip_key"
TOKEN_SECONDS = 30 * 60
CACHE_SECONDS = 60
TIMEOUT = 10.0  # for one step: connecting, or the next piece of an answer
DEADLINE = 30.0  # for one request in all
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ZONES = 100
MAX_KEY_BYTES = 64 * 1024
# Ranges that only resolve to something on the private network.
PRIVATE = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
        "::1/128",
    )
)

Fetch = Callable[[urllib.request.Request], bytes]


def _fetch(request: urllib.request.Request) -> bytes:
    """The body of a successful answer; a redirect is not followed. It takes at most
    :data:`DEADLINE` seconds: a limit per read alone would let a provider that drips its answer
    hold a change, and everybody who reads DNS, for ever. When the time is up the connection is
    closed, so nothing is sent afterwards. Not for a thread that runs an event loop."""

    async def ask() -> bytes:
        async with (
            asyncio.timeout(DEADLINE),
            httpx.AsyncClient(
                timeout=TIMEOUT, follow_redirects=False, verify=ssl.create_default_context()
            ) as client,
            client.stream(
                request.get_method(),
                request.full_url,
                headers={"Accept-Encoding": "identity", **dict(request.header_items())},
                content=request.data if isinstance(request.data, bytes) else None,
            ) as answer,
        ):
            if not answer.is_success:
                raise StateError("dns_unavailable", f"provider answered {answer.status_code}")
            body = bytearray()
            async for piece in answer.aiter_bytes():
                body += piece
                if len(body) > MAX_RESPONSE_BYTES:
                    raise StateError("dns_unavailable", "answer too large")
            return bytes(body)

    # Its own loop, not asyncio.run: that waits for a name lookup that is still busy.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(ask())
    except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL) as error:
        raise StateError("dns_unavailable", type(error).__name__) from None
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())  # an answer left halfway
        loop.close()


def reach(kind: str, content: str) -> str:
    """``private`` for an address record into a private range, ``public`` otherwise."""
    if kind not in ("A", "AAAA"):
        return "public"
    try:
        address = ipaddress.ip_address(content.strip())
    except ValueError:
        return "public"
    return "private" if any(address in net for net in PRIVATE) else "public"


@dataclass(frozen=True)
class Settings:
    login: str
    key_file: Path | None
    zones: tuple[str, ...] = ()
    api: str = API
    # Reads the key at use (a vault secret set on the page) when there is no key file.
    key_reader: Callable[[], str | None] | None = None
    # ``$CREDENTIALS_DIRECTORY``: a key file directly in it may be systemd's root-owned file.
    credentials_directory: str | None = None


def _zones(text: str) -> tuple[str, ...]:
    zones = (z.strip().lower().rstrip(".") for z in text.split(","))
    return tuple(z for z in zones if z)


def settings_from(server: ServerSettings) -> Settings | None:
    """DNS settings from the server settings in force (environment, saved), or ``None``
    when no provider is set up. A login without a key is a settings problem, and so is a
    value set on the server that does not fit: an invalid ``MVD_DNS_ZONES`` must never fall
    back to every zone on the account, so nothing is read or changed until it is fixed."""
    invalid = server.invalid("dns")
    if invalid:
        raise StateError("dns_settings_invalid", "not valid: " + ", ".join(invalid))
    login = server.text(LOGIN).strip()
    if not login:
        return None
    zones = _zones(server.text(ZONES))
    path = server.path(KEY)
    if path is not None:
        return Settings(
            login, path, zones, credentials_directory=server.environ.get("CREDENTIALS_DIRECTORY")
        )
    if server.resolved(KEY).present:
        return Settings(login, None, zones, key_reader=lambda: server.secret(KEY))
    raise StateError("dns_settings_invalid", "no key")


def check_key(text: str) -> str:
    """A pasted key for Settings > DNS: a PEM RSA private key without a password. The
    message never repeats the key."""
    try:
        key = serialization.load_pem_private_key(text.encode("utf-8"), password=None)
    except TypeError:
        raise SettingError("the key needs a password: paste a key without one") from None
    except (ValueError, UnicodeError):
        raise SettingError("not a PEM private key") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SettingError("not an RSA key")
    return text.strip() + "\n"


def settings_from_env(env: Mapping[str, str] | None = None) -> Settings | None:
    """DNS settings, or ``None`` when no provider is configured."""
    env = os.environ if env is None else env
    login = env.get("MVD_DNS_TRANSIP_LOGIN", "").strip()
    if not login:
        return None
    path = env.get("MVD_DNS_TRANSIP_KEY_FILE", "").strip()
    if not path and env.get("CREDENTIALS_DIRECTORY"):
        path = str(Path(env["CREDENTIALS_DIRECTORY"]) / CREDENTIAL)
    if not path:
        raise StateError("dns_settings_invalid", "no key file")
    raw = env.get("MVD_DNS_ZONES", "")
    zones = _zones(raw)
    if raw.strip() and not zones:
        # A zone list that names nothing never widens to every zone on the account.
        raise StateError("dns_settings_invalid", "MVD_DNS_ZONES names no zone")
    return Settings(
        login, Path(path), zones, credentials_directory=env.get("CREDENTIALS_DIRECTORY")
    )


def _key_from_settings(settings: Settings) -> rsa.RSAPrivateKey:
    if settings.key_file is not None:
        return _private_key(settings.key_file, settings.credentials_directory)
    text = settings.key_reader() if settings.key_reader is not None else None
    if not text:
        raise StateError("dns_settings_invalid", "the key cannot be read")
    try:
        key = serialization.load_pem_private_key(text.encode("utf-8"), password=None)
    except (TypeError, ValueError, UnicodeError):
        raise StateError("dns_settings_invalid", "the key is not a PEM key") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise StateError("dns_settings_invalid", "the key is not an RSA key")
    return key


def _private_key(path: Path, credentials_directory: str | None) -> rsa.RSAPrivateKey:
    try:
        data = read_secret_file(path, credentials_directory, limit=MAX_KEY_BYTES)
        key = serialization.load_pem_private_key(data, password=None)
    except InsecurePathError:
        raise StateError("dns_settings_invalid", "the key file must be private") from None
    except OSError as exc:
        why = "must not be a symlink" if exc.errno == errno.ELOOP else "cannot be read"
        raise StateError("dns_settings_invalid", f"the key file {why}") from None
    except TypeError:
        raise StateError("dns_settings_invalid", "the key file needs a password") from None
    except ValueError:
        raise StateError("dns_settings_invalid", "the key file is not a PEM key") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise StateError("dns_settings_invalid", "the key is not an RSA key")
    return key


@dataclass(frozen=True)
class Record:
    name: str
    type: str
    content: str
    ttl: int
    reach: str

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "content": self.content,
            "ttl": self.ttl,
            "reach": self.reach,
        }


class TransIP:
    """A client for TransIP's REST API v6: reads with a read-only token, and adds or removes
    one exact record at a time with a short write token."""

    def __init__(
        self,
        settings: Settings,
        *,
        fetch: Fetch | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._given = fetch
        self._clock = clock
        self.zones_left_out = 0
        self._token: tuple[str, float] | None = None

    def _token_now(self) -> str:
        if self._token is not None and self._clock() < self._token[1]:
            return self._token[0]
        token = self._new_token(write=False)
        # Renew a minute early, so a token never runs out during a read.
        self._token = (token, self._clock() + TOKEN_SECONDS - 60)
        return token

    def _new_token(self, *, write: bool) -> str:
        body = json.dumps(
            {
                "login": self.settings.login,
                "nonce": secrets.token_hex(16),
                "read_only": not write,
                "expiration_time": "5 minutes" if write else "30 minutes",
                "label": f"mvd {'write' if write else 'read'} {secrets.token_hex(4)}",
                "global_key": True,
            }
        ).encode("utf-8")
        key = _key_from_settings(self.settings)
        signature = key.sign(body, padding.PKCS1v15(), hashes.SHA512())
        request = urllib.request.Request(  # noqa: S310 (fixed https address)
            self.settings.api + "/auth",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Signature": base64.b64encode(signature).decode("ascii"),
            },
            method="POST",
        )
        token = self._json(request).get("token")
        if not isinstance(token, str) or not token:
            raise StateError("dns_unavailable", "no token in the answer")
        return token

    def write_token(self) -> str:
        """A write token for one change, never kept: the next change asks again."""
        return self._new_token(write=True)

    def add(self, zone: str, record: Record, token: str) -> None:
        """Add one record (``POST``, 201)."""
        self._write("POST", zone, record, token)

    def remove(self, zone: str, record: Record, token: str) -> None:
        """Remove one exact record (``DELETE``, 204); with duplicates, the provider removes
        one of them."""
        self._write("DELETE", zone, record, token)

    def _write(self, method: str, zone: str, record: Record, token: str) -> None:
        body = json.dumps(
            {
                "dnsEntry": {
                    "name": record.name,
                    "expire": record.ttl,
                    "type": record.type,
                    "content": record.content,
                }
            }
        ).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 (fixed https address)
            self.settings.api + f"/domains/{urllib.parse.quote(zone, safe='')}/dns",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method=method,
        )
        # A success has no body (201 or 204); a refusal is an HTTP error.
        (self._given or _fetch)(request)

    def _json(self, request: urllib.request.Request) -> dict[str, Any]:
        try:
            answer = json.loads((self._given or _fetch)(request))
        except (ValueError, UnicodeError, RecursionError):
            raise StateError("dns_unavailable", "answer is not JSON") from None
        if not isinstance(answer, dict):
            raise StateError("dns_unavailable", "answer is not an object")
        return answer

    def _get(self, path: str) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 (fixed https address)
            self.settings.api + path,
            headers={"Authorization": f"Bearer {self._token_now()}", "Accept": "application/json"},
        )
        return self._json(request)

    def zones(self) -> list[str]:
        """The zones to read, at most :data:`MAX_ZONES`; :attr:`zones_left_out` counts the
        domains past that limit, so a partial inventory is never shown as complete."""
        self.zones_left_out = 0
        if self.settings.zones:
            return list(self.settings.zones)
        listed = self._get("/domains").get("domains")
        if not isinstance(listed, list):
            raise StateError("dns_unavailable", "no domain list")
        names = [d.get("name") for d in listed if isinstance(d, dict)]
        unique = sorted({n.lower() for n in names if isinstance(n, str) and n})
        self.zones_left_out = max(0, len(unique) - MAX_ZONES)
        return unique[:MAX_ZONES]

    def records(self, zone: str) -> list[Record]:
        entries = self._get(f"/domains/{urllib.parse.quote(zone, safe='')}/dns").get("dnsEntries")
        if not isinstance(entries, list):
            raise StateError("dns_unavailable", "no record list")
        found = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name, kind = entry.get("name"), entry.get("type")
            content, ttl = entry.get("content"), entry.get("expire")
            if not (isinstance(name, str) and isinstance(kind, str) and isinstance(content, str)):
                continue
            if not isinstance(ttl, int) or isinstance(ttl, bool):
                ttl = 0
            kind = kind.upper()
            found.append(Record(name, kind, content, ttl, reach(kind, content)))
        return sorted(found, key=lambda r: (r.name, r.type, r.content))


@dataclass
class Dns:
    """The zones as last read, kept :data:`CACHE_SECONDS` so a page reload does not ask the
    provider again. Shared by all requests of one process."""

    client: TransIP | None
    problem: StateError | None = None
    clock: Callable[[], float] = time.monotonic
    _cached: tuple[float, dict[str, Any]] | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Dns:
        """From the environment; a bad setting is kept and reported on use, so it never
        stops MVD from starting."""
        try:
            settings = settings_from_env(env)
        except StateError as problem:
            return cls(None, problem)
        return cls(None if settings is None else TransIP(settings))

    @classmethod
    def from_settings(cls, server: ServerSettings) -> Dns:
        """From the server settings in force; a bad setting is reported on use."""
        try:
            settings = settings_from(server)
        except StateError as problem:
            return cls(None, problem)
        return cls(None if settings is None else TransIP(settings))

    def forget(self) -> None:
        """Drop the kept answer, so the next read asks the provider (after a change)."""
        with self._lock:
            self._cached = None

    def read(self, *, fresh: bool = False) -> dict[str, Any]:
        if self.problem is not None:
            raise self.problem
        if self.client is None:
            return {"configured": False, "zones": []}
        with self._lock:
            now = self.clock()
            if not fresh and self._cached and now - self._cached[0] < CACHE_SECONDS:
                return self._cached[1]
            zones = [
                {"name": z, "records": [r.to_json() for r in self.client.records(z)]}
                for z in self.client.zones()
            ]
            result = {
                "configured": True,
                "provider": "transip",
                "zones": zones,
                "zones_left_out": self.client.zones_left_out,
                "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self._cached = (now, result)
            return result


class SharedDns:
    """One :class:`Dns` per core, so the page and the Concierge's tools share one kept answer
    (a change through a tool drops it for the page too)."""

    def __init__(self, given: Dns | None = None) -> None:
        self._given = given
        self._lock = threading.Lock()
        self._held: tuple[object, object, Dns] | None = None

    def get(self, core: object) -> Dns:
        """The reader for the settings in force; a change on Settings > DNS makes a new one
        (and drops the kept answer)."""
        if self._given is not None:
            return self._given
        server = getattr(core, "settings", None)
        if not isinstance(server, ServerSettings):
            with self._lock:
                if self._held is None or self._held[0] is not core:
                    self._held = (core, None, Dns.from_env())
                return self._held[2]
        mark = _fingerprint(server)
        with self._lock:
            if self._held is None or self._held[0] is not core or self._held[1] != mark:
                self._held = (core, mark, Dns.from_settings(server))
            return self._held[2]


def _fingerprint(server: ServerSettings) -> tuple[object, ...]:
    """What the reader depends on, without the key itself: a change of any of it (a new
    login, other zones, a key replaced or removed) gives a new reader."""
    key = server.resolved(KEY)
    path = server.path(KEY)
    return (server.text(LOGIN), server.text(ZONES), key.source, key.set_at, str(path or ""))
