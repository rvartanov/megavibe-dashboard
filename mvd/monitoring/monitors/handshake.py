"""Two questions about a TLS entrance that Python's ``ssl`` cannot ask.

``ssl`` cannot offer one chosen key exchange (before Python 3.15) and cannot reliably offer an
old TLS version (the system's OpenSSL policy decides). So this sends one hand-written
ClientHello (RFC 8446) and reads only the first answer:

* post-quantum: TLS 1.3 with only ``X25519MLKEM768`` and no key share. A server that supports
  the group must answer with a HelloRetryRequest that names it; any other server refuses.
* old versions: at most TLS 1.1. A server that accepts it answers with a ServerHello.

No handshake is finished and nothing secret is sent or received. The answer is not
authenticated: the certificate is judged separately, with a normal connection.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
import struct

from mvd.monitoring.monitors import net

X25519MLKEM768 = 0x11EC
TLS_1_1 = 0x0302
TLS_1_2 = 0x0303
TLS_1_3 = 0x0304
RETRY_RANDOM = hashlib.sha256(b"HelloRetryRequest").digest()  # RFC 8446, section 4.1.3
ALERT = 21
HANDSHAKE = 22
WARNING = 1  # an alert that does not end the connection
MAX_WARNINGS = 4
MAX_RECORD = 16 * 1024 + 256


class Unclear(OSError):
    """The answer is not a TLS answer that settles the question."""


def _block(data: bytes, size: int = 2) -> bytes:
    """The data with its length in front, in ``size`` bytes."""
    return len(data).to_bytes(size, "big") + data


def _extension(number: int, data: bytes) -> bytes:
    return struct.pack("!H", number) + _block(data)


def _numbers(*values: int) -> bytes:
    return b"".join(struct.pack("!H", v) for v in values)


def _hello(host: str, version: int, ciphers: bytes, extensions: bytes) -> bytes:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        name = b"\x00" + _block(host.encode("ascii"))
        extensions = _extension(0, _block(name)) + extensions
    body = (
        struct.pack("!H", version)
        + os.urandom(32)
        + _block(os.urandom(32), 1)
        + _block(ciphers)
        + _block(b"\x00", 1)  # no compression
        + _block(extensions)
    )
    return b"\x16\x03\x01" + _block(b"\x01" + _block(body, 3))


def post_quantum_hello(host: str) -> bytes:
    return _hello(
        host,
        TLS_1_2,  # the legacy field; supported_versions says 1.3
        _numbers(0x1301, 0x1302, 0x1303),
        _extension(10, _block(_numbers(X25519MLKEM768)))
        + _extension(13, _block(_numbers(0x0403, 0x0503, 0x0603, 0x0804, 0x0805, 0x0806, 0x0807)))
        + _extension(43, _block(_numbers(TLS_1_3), 1))
        + _extension(51, _block(b"")),  # no key share: ask the server to name its group
    )


def old_hello(host: str) -> bytes:
    return _hello(
        host,
        TLS_1_1,
        # ECDHE, DHE and RSA with AES, 3DES and RC4: whatever an old server may still speak.
        _numbers(0xC009, 0xC00A, 0xC013, 0xC014, 0x0033, 0x0039, 0x002F, 0x0035)
        + _numbers(0xC008, 0xC012, 0x0016, 0x000A, 0xC007, 0xC011, 0x0005),
        _extension(10, _block(_numbers(0x001D, 0x0017, 0x0018)))
        + _extension(11, _block(b"\x00", 1)),
    )


def _read(sock: socket.socket, size: int, deadline: net.Deadline) -> bytes:
    data = b""
    while len(data) < size:
        sock.settimeout(deadline.remaining())
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionResetError("closed during the answer")
        data += chunk
    return data


def ask(address: str, port: int, hello: bytes, deadline: net.Deadline) -> bytes | None:
    """The body of the server's first hello, or None when it refuses (an alert, or closing the
    connection). :class:`Unclear` or a timeout when neither happens."""
    sock = net.connect(address, port, deadline)
    try:
        with net.watchdog(sock, deadline):
            try:
                sock.settimeout(deadline.remaining())
                sock.sendall(hello)
                for _ in range(MAX_WARNINGS):
                    kind, _version, size = struct.unpack("!BHH", _read(sock, 5, deadline))
                    if kind != ALERT:
                        break
                    if size != 2 or _read(sock, 2, deadline)[0] != WARNING:
                        return None
                if kind != HANDSHAKE or not 4 <= size <= MAX_RECORD:
                    raise Unclear("not a TLS answer")
                record = _read(sock, size, deadline)
            except ConnectionError:
                # When it was the deadline that cut the connection, the watchdog says so.
                return None
    except TimeoutError as exc:
        # The socket's own time limit can come just before the watchdog: the same deadline.
        raise net.DeadlineExceeded("the check took longer than its time limit") from exc
    finally:
        sock.close()
    length = int.from_bytes(record[1:4], "big")
    if record[0] != 2 or len(record) < 4 + length:
        raise Unclear("not a server hello")
    return record[4 : 4 + length]


def _parse(body: bytes) -> tuple[int, bytes, dict[int, bytes]]:
    """``(version, random, extensions)`` of a server hello."""
    try:
        version = int.from_bytes(body[:2], "big")
        random = body[2:34]
        at = 35 + body[34] + 3  # the session id, the cipher suite and the compression
        extensions: dict[int, bytes] = {}
        end = at + 2 + int.from_bytes(body[at : at + 2], "big")
        if len(body) < at or (len(body) > at and len(body) != end):
            raise Unclear("a server hello of the wrong length")
        at += 2
        while at < len(body):
            number, size = struct.unpack("!HH", body[at : at + 4])
            extensions[number] = body[at + 4 : at + 4 + size]
            at += 4 + size
    except (IndexError, struct.error) as exc:
        raise Unclear("a server hello that cannot be read") from exc
    return version, random, extensions


def post_quantum(host: str, address: str, port: int, deadline: net.Deadline) -> bool:
    """True when the server chooses ``X25519MLKEM768`` in TLS 1.3 when only that is offered."""
    body = ask(address, port, post_quantum_hello(host), deadline)
    if body is None:
        return False
    _version, random, extensions = _parse(body)
    if (
        random == RETRY_RANDOM
        and extensions.get(43) == _numbers(TLS_1_3)
        and extensions.get(51) == _numbers(X25519MLKEM768)
    ):
        return True
    raise Unclear("an answer that does not fit the question")


def old_tls(host: str, address: str, port: int, deadline: net.Deadline) -> bool:
    """True when the server accepts TLS 1.1 or older."""
    body = ask(address, port, old_hello(host), deadline)
    if body is None:
        return False
    if _parse(body)[0] <= TLS_1_1:
        return True
    raise Unclear("an answer that does not fit the question")
