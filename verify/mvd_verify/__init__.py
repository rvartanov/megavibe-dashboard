"""Check an MVD agent token in an estate service (ADR 0007 decision 4).

An agent proves who it is to a service with a short token from MVD: a JWT access token
(RFC 9068, ``typ`` ``at+jwt``) signed with Ed25519, for exactly one audience, valid five
minutes. This module is all a Python service needs to check one:

    keys = KeySet("https://mvd.example.test/oidc/jwks")
    verifier = Verifier("https://mvd.example.test", "service:svc", keys)
    agent = verifier.verify(token)          # AgentToken, or InvalidToken
    # before a risky step, ask MVD whether the token still stands:
    live = Introspector("https://mvd.example.test/oidc/introspect", client_id, secret)
    live.check(token)                       # AgentToken, or InvalidToken / Unavailable

The check is offline: the key set is fetched from MVD and kept at most :data:`MAX_KEY_AGE`
seconds; a token with an unknown key id fetches it again (at most once per
:data:`REFETCH_SECONDS`). When the key set cannot be fetched and the copy is older than
:data:`MAX_KEY_AGE`, every token is refused with :class:`Unavailable`: a withdrawn key
(ADR 0007 decision 10) must stop working within that time.

A token says who is asking, not what to do. The service decides with its own rights what the
role may do there.

The module has one dependency (``cryptography``) and no other imports outside the standard
library, so a service may copy this file as ``mvd_verify.py``.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

__version__ = "0.0.1"

MAX_KEY_AGE = 5 * 60
"""Seconds a fetched key set may be used (ADR 0007 decision 4)."""
REFETCH_SECONDS = 30
"""At least this long between fetches caused by an unknown key id."""
LEEWAY = 30
"""Seconds of clock difference allowed on ``exp``, ``iat`` and ``nbf``."""
MAX_TOKEN_LENGTH = 4096
MAX_RESPONSE_BYTES = 64 * 1024
TIMEOUT = 5.0
TYPES = ("at+jwt", "application/at+jwt")

Fetch = Callable[[urllib.request.Request], bytes]


class InvalidToken(Exception):
    """The token is not a valid MVD agent token for this service. The message says why,
    for the service's own log; do not show it to the caller."""


class Unavailable(Exception):
    """MVD (its key set or its introspection) could not be reached in time."""


@dataclass(frozen=True)
class AgentToken:
    """Who asks: the role (``subject``) and the entity that acts for it (``actor``).

    ``subject``, ``actor`` and ``assignment`` are ids for this service only (pairwise): stable
    here, different at every other service. ``actor`` is ``None`` when the agent acts as
    itself; then ``subject`` is the agent. ``role`` is the role's name (``None`` when the agent
    acts as itself) and ``name`` a readable name such as ``director (service-a)``."""

    subject: str
    actor: str | None
    actor_name: str | None
    role: str | None
    assignment: str | None
    name: str
    audience: str
    issuer: str
    issued_at: int
    expires_at: int
    token_id: str
    claims: Mapping[str, Any]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _fetch(request: urllib.request.Request) -> bytes:
    """GET or POST with a time limit, no redirects and a size limit."""
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as answer:
            if answer.status != 200:
                raise Unavailable(f"MVD answered {answer.status}")
            body: bytes = answer.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise Unavailable(f"MVD answered {error.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
        raise Unavailable(f"MVD could not be reached: {type(error).__name__}") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise Unavailable("MVD's answer is too large")
    return body


def _check_url(url: str, *, allow_http: bool) -> str:
    parts = urllib.parse.urlsplit(url)
    scheme_ok = parts.scheme == "https" or (allow_http and parts.scheme == "http")
    if scheme_ok and parts.hostname and not parts.username and not parts.password:
        return url
    raise ValueError("the MVD address must be https:// with a host name")


def _b64d(text: str) -> bytes:
    if not text or "=" in text:
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _ed25519(jwk: object) -> Ed25519PublicKey | None:
    if not isinstance(jwk, dict):
        return None
    if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
        return None
    if jwk.get("use", "sig") != "sig" or jwk.get("alg", "EdDSA") != "EdDSA":
        return None
    try:
        raw = _b64d(str(jwk.get("x", "")))
        return Ed25519PublicKey.from_public_bytes(raw) if len(raw) == 32 else None
    except (ValueError, binascii.Error):
        return None


class KeySet:
    """MVD's public signing keys, fetched from its ``/oidc/jwks`` and kept at most
    ``max_age`` seconds. Safe to share between threads."""

    def __init__(
        self,
        url: str,
        *,
        max_age: int = MAX_KEY_AGE,
        refetch: int = REFETCH_SECONDS,
        fetch: Fetch = _fetch,
        clock: Callable[[], float] = time.monotonic,
        allow_http: bool = False,
    ) -> None:
        if not 0 < max_age <= MAX_KEY_AGE:
            raise ValueError(f"max_age must be between 1 and {MAX_KEY_AGE} seconds")
        self.url = _check_url(url, allow_http=allow_http)
        self._max_age = max_age
        self._refetch = refetch
        self._fetch = fetch
        self._clock = clock
        self._keys: dict[str, Ed25519PublicKey] = {}
        self._fetched: float | None = None
        self._refetched: float | None = None
        self._lock = threading.Lock()

    def _load(self) -> None:
        started = self._clock()
        request = urllib.request.Request(  # noqa: S310 (https checked in _check_url)
            self.url, headers={"Accept": "application/json"}
        )
        try:
            document = json.loads(self._fetch(request))
        except (ValueError, UnicodeError, RecursionError):
            raise Unavailable("MVD's key set is not JSON") from None
        listed = document.get("keys") if isinstance(document, dict) else None
        if not isinstance(listed, list):
            raise Unavailable("MVD's key set has no keys")
        keys: dict[str, Ed25519PublicKey] = {}
        for jwk in listed:
            public = _ed25519(jwk)
            kid = jwk.get("kid") if isinstance(jwk, dict) else None
            if public is not None and isinstance(kid, str) and kid:
                keys[kid] = public
        self._keys = keys
        self._fetched = started

    def key(self, kid: str) -> Ed25519PublicKey | None:
        """The key with this id, fetching the set when it is too old or the id is new.
        :class:`Unavailable` when no fresh enough copy can be had."""
        with self._lock:
            now = self._clock()
            fresh = self._fetched is not None and now - self._fetched < self._max_age
            if not fresh:
                try:
                    self._load()
                except Unavailable:
                    self._keys = {}
                    self._fetched = None
                    raise
            elif kid not in self._keys and (
                self._refetched is None or now - self._refetched >= self._refetch
            ):
                self._refetched = now
                with contextlib.suppress(Unavailable):  # the copy we have is still fresh
                    self._load()
            return self._keys.get(kid)


def _claims_of(token: str, keys: KeySet) -> dict[str, Any]:
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise InvalidToken("not a token")
    parts = token.split(".")
    if len(parts) != 3:
        raise InvalidToken("not a signed JWT")
    header_b64, payload_b64, signature_b64 = parts
    try:
        header = json.loads(_b64d(header_b64))
        signature = _b64d(signature_b64)
    except (ValueError, binascii.Error, UnicodeError, RecursionError):
        raise InvalidToken("unreadable header") from None
    if not isinstance(header, dict):
        raise InvalidToken("unreadable header")
    if header.get("alg") != "EdDSA":
        raise InvalidToken("wrong algorithm")
    if str(header.get("typ", "")).lower() not in TYPES:
        raise InvalidToken("not an access token (typ)")
    if "crit" in header or "jku" in header or "jwk" in header or "x5u" in header:
        raise InvalidToken("unsupported header")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise InvalidToken("no key id")
    public = keys.key(kid)
    if public is None:
        raise InvalidToken("unknown key")
    try:
        public.verify(signature, f"{header_b64}.{payload_b64}".encode("ascii"))
    except (InvalidSignature, UnicodeError):
        raise InvalidToken("bad signature") from None
    try:
        claims = json.loads(_b64d(payload_b64))
    except (ValueError, binascii.Error, UnicodeError, RecursionError):
        raise InvalidToken("unreadable claims") from None
    if not isinstance(claims, dict):
        raise InvalidToken("unreadable claims")
    return claims


def _text(claims: Mapping[str, Any], name: str) -> str:
    value = claims.get(name)
    if not isinstance(value, str) or not value:
        raise InvalidToken(f"no {name}")
    return value


def _number(claims: Mapping[str, Any], name: str) -> int:
    value = claims.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidToken(f"no {name}")
    return value


def _agent(claims: Mapping[str, Any], *, issuer: str, audience: str, now: int) -> AgentToken:
    if claims.get("iss") != issuer:
        raise InvalidToken("wrong issuer")
    aud = claims.get("aud")
    if aud != audience and aud != [audience]:
        raise InvalidToken("wrong audience")
    expires = _number(claims, "exp")
    issued = _number(claims, "iat")
    if expires <= now - LEEWAY:
        raise InvalidToken("expired")
    if issued > now + LEEWAY:
        raise InvalidToken("issued in the future")
    if "nbf" in claims and _number(claims, "nbf") > now + LEEWAY:
        raise InvalidToken("not valid yet")
    subject = _text(claims, "sub")
    act = claims.get("act")
    actor = actor_name = None
    if act is not None:
        if not isinstance(act, dict):
            raise InvalidToken("unreadable act")
        actor = _text(act, "sub")
        name = act.get("name")
        actor_name = name if isinstance(name, str) else None
    role = claims.get("mvd_role")
    assignment = claims.get("mvd_assignment")
    readable = claims.get("name")
    return AgentToken(
        subject=subject,
        actor=actor,
        actor_name=actor_name,
        role=role if isinstance(role, str) and role else None,
        assignment=assignment if isinstance(assignment, str) and assignment else None,
        name=readable if isinstance(readable, str) and readable else subject,
        audience=audience,
        issuer=issuer,
        issued_at=issued,
        expires_at=expires,
        token_id=_text(claims, "jti"),
        claims=dict(claims),
    )


class Verifier:
    """Checks agent tokens offline for one service: signature with MVD's key set, type,
    issuer, this service's audience and the time claims."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        keys: KeySet,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not issuer or not audience.startswith(("service:", "role:")):
            raise ValueError("audience must be service:<name> or role:<name>")
        self.issuer = issuer
        self.audience = audience
        self._keys = keys
        self._clock = clock

    def verify(self, token: str) -> AgentToken:
        """The agent behind ``token``; :class:`InvalidToken` when it is not valid here,
        :class:`Unavailable` when MVD's key set cannot be had."""
        claims = _claims_of(token, self._keys)
        return _agent(claims, issuer=self.issuer, audience=self.audience, now=int(self._clock()))


class Introspector:
    """Asks MVD whether a token still stands (RFC 7662), for a risky step. Only a
    registered service with a client secret may ask, and only about its own tokens.
    :class:`Unavailable` means: refuse the risky step."""

    def __init__(
        self,
        url: str,
        client_id: str,
        client_secret: str,
        *,
        issuer: str,
        audience: str,
        fetch: Fetch = _fetch,
        clock: Callable[[], float] = time.time,
        allow_http: bool = False,
    ) -> None:
        if not client_id or not client_secret:
            raise ValueError("a client id and secret are needed")
        self.url = _check_url(url, allow_http=allow_http)
        self.issuer = issuer
        self.audience = audience
        pair = (
            f"{urllib.parse.quote(client_id, safe='')}:{urllib.parse.quote(client_secret, safe='')}"
        )
        self._basic = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
        self._fetch = fetch
        self._clock = clock

    def check(self, token: str) -> AgentToken:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise InvalidToken("not a token")
        request = urllib.request.Request(  # noqa: S310 (https checked in _check_url)
            self.url,
            data=urllib.parse.urlencode({"token": token}).encode("ascii"),
            headers={
                "Authorization": self._basic,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            answer = json.loads(self._fetch(request))
        except (ValueError, UnicodeError, RecursionError):
            raise Unavailable("MVD's introspection answer is not JSON") from None
        if not isinstance(answer, dict):
            raise Unavailable("MVD's introspection answer is not an object")
        if answer.get("active") is not True:
            raise InvalidToken("not active")
        return _agent(answer, issuer=self.issuer, audience=self.audience, now=int(self._clock()))


__all__ = [
    "LEEWAY",
    "MAX_KEY_AGE",
    "AgentToken",
    "Introspector",
    "InvalidToken",
    "KeySet",
    "Unavailable",
    "Verifier",
]
