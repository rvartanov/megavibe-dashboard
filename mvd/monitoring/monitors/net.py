"""Network helpers shared by the pull monitor types: one total deadline per check, resolving
with a time limit, and a small HTTP client that connects to an address it chose itself.

A check has one :class:`Deadline` that covers resolving, connecting and the whole response, so
a server that answers one byte at a time cannot keep a check (and the run lock) alive.

Targets the operator wrote into the registry (``http``, ``tls``, ``dns``) may be internal:
watching the inside of a network is the point. Addresses that come from somewhere else (the
RDAP server list, a redirect) are only used when every address they resolve to is public
(``public_only``), and the connection goes to the address that was checked, so the name cannot
be changed between the check and the connect.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

CHUNK = 16 * 1024
MAX_REDIRECTS = 3
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

# Replaced in tests; the real resolver has no time limit of its own.
_getaddrinfo = socket.getaddrinfo


class DeadlineExceeded(TimeoutError):
    """The check used up its total time."""


class NotPublic(OSError):
    """An address that must be public is not (or the URL is not https)."""


class Deadline:
    """A fixed moment after which a check stops, on the monotonic clock."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        """Seconds left; raises :class:`DeadlineExceeded` when there are none."""
        left = self._end - self._clock()
        if left <= 0:
            raise DeadlineExceeded("the check took longer than its time limit")
        return left

    def within(self, seconds: float) -> Deadline:
        """A deadline for one part of the check: this many seconds, never past the whole."""
        return Deadline(min(seconds, self.remaining()), self._clock)


def resolve(host: str, port: int, deadline: Deadline) -> list[str]:
    """The addresses of a name, resolved in a worker thread so the deadline holds even when
    the system resolver hangs. A resolver that never answers leaves one idle daemon thread."""
    try:
        return [str(ipaddress.ip_address(host))]  # an address needs no resolving
    except ValueError:
        pass
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["infos"] = _getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            box["error"] = exc

    worker = threading.Thread(target=work, daemon=True, name="monitoring-resolve")
    worker.start()
    worker.join(deadline.remaining())
    if worker.is_alive():
        raise DeadlineExceeded("resolving the name took longer than the time limit")
    if "error" in box:
        error = box["error"]
        if isinstance(error, OSError):
            raise error
        raise OSError(f"cannot resolve: {type(error).__name__}")
    found: list[str] = []
    for info in box["infos"]:
        address = str(ipaddress.ip_address(info[4][0]))
        if address not in found:
            found.append(address)
    if not found:
        raise OSError("the name has no address")
    return found


def is_public(address: str) -> bool:
    """True for an address that is reachable on the public internet: not loopback, private,
    link-local, multicast, reserved or unspecified, in IPv4 and IPv6, and not an IPv6 form
    that carries such an IPv4 address (IPv4-mapped, 6to4, NAT64) or a tunnel (Teredo)."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public(str(ip.ipv4_mapped))
        if ip in ipaddress.ip_network("2002::/16"):  # 6to4: the IPv4 address follows the prefix
            return is_public(str(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)))
        if ip in ipaddress.ip_network("64:ff9b::/96"):  # NAT64: the IPv4 address is the tail
            return is_public(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        if ip in ipaddress.ip_network("2001::/32"):  # Teredo
            return False
    return ip.is_global and not (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def connect(
    host: str, port: int, deadline: Deadline, *, public_only: bool = False
) -> socket.socket:
    """A connected socket. The name is resolved once; with ``public_only`` every address it
    resolves to must be public, and the connection goes to one of those addresses."""
    addresses = resolve(host, port, deadline)
    if public_only and not all(is_public(a) for a in addresses):
        raise NotPublic(f"{host} does not resolve to a public address")
    last: OSError | None = None
    for address in addresses:
        try:
            sock = socket.create_connection((address, port), timeout=deadline.remaining())
        except DeadlineExceeded:
            raise
        except OSError as exc:
            last = exc
            continue
        return sock
    raise last or OSError("no address to connect to")


@contextmanager
def watchdog(sock: socket.socket, deadline: Deadline) -> Iterator[None]:
    """Cut the connection when the deadline passes, whatever the socket is doing.

    A socket timeout counts per operation, so a server that sends one byte just inside each
    timeout (in the headers, or during a TLS handshake) could hold a check far past its
    deadline. A timer shuts the socket down at the deadline; the error that follows becomes
    :class:`DeadlineExceeded`.
    """
    seconds = deadline.remaining()
    fired = threading.Event()
    lock = threading.Lock()
    done = False
    # A duplicate of the descriptor: wrapping the socket in TLS detaches the original object,
    # but a shutdown through any descriptor of the connection ends it for all of them.
    handle = sock.dup()

    def cut() -> None:
        # Under the lock, so the handle cannot be closed (and its number reused by another
        # connection) between the check and the shutdown.
        with lock:
            if done:
                return
            fired.set()
            with suppress(OSError):
                handle.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(seconds, cut)
    timer.daemon = True
    try:
        timer.start()
        yield
    except (OSError, ssl.SSLError, http.client.HTTPException):
        if fired.is_set():
            raise DeadlineExceeded("the check took longer than its time limit") from None
        raise
    finally:
        timer.cancel()
        with lock:
            done = True
            handle.close()
    if fired.is_set():
        raise DeadlineExceeded("the check took longer than its time limit")


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    truncated: bool = False


def get(
    url: str,
    deadline: Deadline,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = 0,
    public_only: bool = False,
    context: ssl.SSLContext | None = None,
    address: str | None = None,
) -> Response:
    """One GET, no redirects. ``max_bytes`` of the body are read (0: none); the connection
    stops at the deadline even when the server answers slowly. With ``address`` the connection
    goes there, while the server name and the Host header stay those of the URL."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not an http or https address")
    secure = parts.scheme == "https"
    if public_only and not secure:
        raise NotPublic("only https addresses are used here")
    host = parts.hostname
    port = parts.port or (443 if secure else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    sock = connect(address or host, port, deadline, public_only=public_only)
    try:
        with watchdog(sock, deadline):
            return _exchange(sock, host, port, path, secure, deadline, headers, max_bytes, context)
    except http.client.RemoteDisconnected:
        raise ConnectionResetError("closed without an answer") from None
    except http.client.HTTPException as exc:
        raise OSError(f"not a valid HTTP answer ({type(exc).__name__})") from None
    except TimeoutError as exc:
        if isinstance(exc, DeadlineExceeded):
            raise
        raise DeadlineExceeded("the check took longer than its time limit") from None
    finally:
        sock.close()


def _exchange(
    sock: socket.socket,
    host: str,
    port: int,
    path: str,
    secure: bool,
    deadline: Deadline,
    headers: dict[str, str] | None,
    max_bytes: int,
    context: ssl.SSLContext | None,
) -> Response:
    try:
        sock.settimeout(deadline.remaining())
        if secure:
            sock = (context or ssl.create_default_context()).wrap_socket(sock, server_hostname=host)
        conn: http.client.HTTPConnection = (
            http.client.HTTPSConnection(host, port)
            if secure
            else http.client.HTTPConnection(host, port)
        )
        conn.sock = sock  # the connection we chose, to the address we checked
        sock.settimeout(deadline.remaining())
        conn.request("GET", path, headers=headers or {})
        sock.settimeout(deadline.remaining())
        response = conn.getresponse()
        out = Response(response.status)
        for name, value in response.getheaders():  # a repeated header is one list (RFC 9110)
            key = name.lower()
            out.headers[key] = f"{out.headers[key]}, {value}" if key in out.headers else value
        body = bytearray()
        # A complete answer closes itself, and then the socket may be gone already.
        while len(body) < max_bytes and not response.isclosed():
            sock.settimeout(deadline.remaining())
            chunk = response.read1(min(CHUNK, max_bytes - len(body)))
            if not chunk:
                if response.length:  # the server promised more than it sent
                    raise OSError("the answer ended before its announced length")
                break
            body += chunk
        if len(body) >= max_bytes > 0 and not response.isclosed():
            sock.settimeout(deadline.remaining())
            out.truncated = bool(response.read1(1))
        out.body = bytes(body)
        return out
    finally:
        sock.close()


def get_following(
    url: str,
    deadline: Deadline,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = 0,
    first_public_only: bool = True,
) -> Response:
    """GET with redirects followed by hand: at most :data:`MAX_REDIRECTS`, and only to https
    addresses whose names resolve to public addresses only. The first address is checked the
    same way unless the operator chose it (``first_public_only=False``)."""
    public_only = first_public_only
    for _ in range(MAX_REDIRECTS + 1):
        response = get(url, deadline, headers=headers, max_bytes=max_bytes, public_only=public_only)
        location = response.headers.get("location")
        if response.status not in REDIRECT_CODES or not location:
            return response
        url = urllib.parse.urljoin(url, location)
        public_only = True  # a redirect is never trusted, whatever the first address was
    raise OSError("too many redirects")
