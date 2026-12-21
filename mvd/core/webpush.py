"""Web Push on the wire (ADR 0014): the message encryption of RFC 8291 (``aes128gcm``, RFC
8188) and the VAPID sender proof of RFC 8292, on ``cryptography`` only.

The application server key pair is derived from MVD's wrapping key, so it is never stored
and stays the same across restarts: a browser that subscribed keeps working. Nothing here
talks to the network; :mod:`mvd.core.push` does that.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

RECORD_SIZE = 4096
# One record holds the whole message: the plaintext, its delimiter and the 16-byte tag.
MAX_PLAINTEXT = RECORD_SIZE - 16 - 1
VAPID_HOURS = 12
_P256_ORDER = int("FFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551", 16)


class WebPushError(ValueError):
    """A subscription or message that cannot be used."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise WebPushError("not base64url") from exc


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    """The uncompressed point (65 bytes)."""
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def load_public(raw: bytes) -> ec.EllipticCurvePublicKey:
    if len(raw) != 65 or raw[0] != 4:
        raise WebPushError("the browser key must be an uncompressed P-256 point")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError as exc:
        raise WebPushError("the browser key is not on the curve") from exc


def server_key(seed: bytes) -> ec.EllipticCurvePrivateKey:
    """The application server key (VAPID) for a 32-byte secret ``seed``."""
    value = int.from_bytes(hashlib.sha256(b"mvd webpush vapid " + seed).digest(), "big")
    return ec.derive_private_key(value % (_P256_ORDER - 1) + 1, ec.SECP256R1())


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    salt: bytes | None = None,
    sender: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """The ``aes128gcm`` body for one browser subscription (RFC 8291 section 3.4). ``salt``
    and ``sender`` (the one-time key pair) are random unless given, for tests."""
    if len(plaintext) > MAX_PLAINTEXT:
        raise WebPushError("the message is too long")
    if len(auth_secret) != 16:
        raise WebPushError("the browser auth secret must be 16 bytes")
    receiver = load_public(ua_public)
    salt = os.urandom(16) if salt is None else salt
    sender = ec.generate_private_key(ec.SECP256R1()) if sender is None else sender
    as_public = public_bytes(sender.public_key())
    shared = sender.exchange(ec.ECDH(), receiver)
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    record = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + record


def audience(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    return f"{parts.scheme}://{parts.netloc}"


@dataclass(frozen=True)
class Vapid:
    """Signs the sender proof for a push service. ``subject`` is a contact URL for the push
    service (``https://...`` or ``mailto:...``)."""

    key: ec.EllipticCurvePrivateKey
    subject: str

    @property
    def public_key(self) -> str:
        """The key a browser subscribes with (``applicationServerKey``), base64url."""
        return b64url(public_bytes(self.key.public_key()))

    def header(self, endpoint: str, now: float | None = None) -> str:
        """The ``Authorization`` header value for a request to ``endpoint``."""
        issued = int(time.time() if now is None else now)
        head = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = {
            "aud": audience(endpoint),
            "exp": issued + VAPID_HOURS * 3600,
            "sub": self.subject,
        }
        body = b64url(json.dumps(claims, separators=(",", ":")).encode())
        signing = f"{head}.{body}".encode()
        r, s = decode_dss_signature(self.key.sign(signing, ec.ECDSA(hashes.SHA256())))
        signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"vapid t={head}.{body}.{b64url(signature)}, k={self.public_key}"
