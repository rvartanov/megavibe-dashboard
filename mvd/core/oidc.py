"""One sign-in for every estate service: OpenID Connect (ADR 0005 decisions 1, 2, 3, 5, 6, 10).

MVD is the identity provider for people. A service is a client the maintainer registers
(never self-registered) with its exact redirect addresses; a service that can keep a secret
is a confidential client whose secret is stored as its SHA-256 digest only and shown once.
Who may use a service is the grant ``core.service.use`` on scope ``service:<name>``; without
it the service gets ``access_denied`` and learns nothing else.

The flow is the authorization code grant with PKCE (S256 only) and the ``openid`` scope. The
person's identity comes only from their MVD browser session: there is no second sign-in. The
service gets an ID token signed with Ed25519 (``EdDSA``) that holds a pairwise subject (an
HMAC of the principal id with the service's own salt, so two services cannot link a person),
the display name, how and when the person signed in (``amr``, ``acr``, ``auth_time``) and the
``nonce``. No e-mail address. Access tokens (for ``userinfo``) last one hour; refresh tokens
rotate at every use and work only while the MVD session that started them lives, the
service is enabled and the grant still stands. A code is used once within 60 seconds; a code
or refresh token used twice ends what it gave.

Signing keys are made on first use and rotated yearly. Their private halves are kept in the
database sealed with AES-256-GCM under a wrapping key in a private file next to the database
(``oidc-wrap.key``, mode 0600, never in a backup of the database). Without that file a new
signing key is made; services pick it up from the key set. The key set publishes the current
and the previous key, so tokens signed before a rotation still verify until they expire.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from mvd.core.identity import NAME, Identities, Kind, Principal
from mvd.core.oauth import (
    CHALLENGE,
    MAX_REDIRECT_URIS,
    MAX_STATE_LENGTH,
    MAX_TOKEN_LENGTH,
    REQUEST_SECONDS,
    OAuthError,
    RequestError,
    digest,
    pkce_matches,
    valid_redirect_uri,
    with_query,
)
from mvd.core.passkeys import https_host
from mvd.core.permissions import Permissions, scope_segment
from mvd.core.sessions import IDLE_MINUTES, LiveSession, Method, Sessions
from mvd.core.storage import Migration, Schema, Store, utc_now

USE_ACTION = "core.service.use"
CLIENT_PREFIX = "mvdsvc_"
SECRET_PREFIX = "mvdss_"  # noqa: S105 (a prefix, not a secret)
CODE_PREFIX = "mvdoc_"
ACCESS_PREFIX = "mvdoa_"
REFRESH_PREFIX = "mvdor_"
REQUEST_PREFIX = "oidr_"
CODE_SECONDS = 60
ACCESS_SECONDS = 60 * 60
ID_TOKEN_SECONDS = 60 * 60
LOGOUT_TOKEN_SECONDS = 2 * 60
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
KEY_DAYS = 365
MAX_NONCE_LENGTH = 500
MAX_SCOPE_LENGTH = 500
MAX_AGE_LIMIT = 10**9
MAX_PENDING_REQUESTS = 200
MAX_LABEL_LENGTH = 80
MAX_URL_LENGTH = 2000
SCOPES = frozenset({"openid", "profile", "offline_access"})
WRAP_FILE = "oidc-wrap.key"
REQUEST_ID = re.compile(r"oidr_[0-9a-f]{24}")
FORWARD_CALLBACK = "/_mvd/callback"
FORWARD_PREFIX = "mvdfs_"
FORWARD_SECONDS = 60 * 60
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"{_LABEL}(\.{_LABEL})+(:[1-9][0-9]{{0,4}})?")

# How long an old secret may go on working next to a new one; as for the tokens of agents.
MAX_SECRET_GRACE = timedelta(days=7)
_NOW = "strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')"
_IDLE = f"strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now', '-{IDLE_MINUTES} minutes')"

SCHEMA = Schema(
    "oidc",
    (
        Migration(
            1,
            "registered services, sign-in requests, codes, grants, tokens and signing keys",
            (
                """CREATE TABLE oidc_service (
                    name          TEXT PRIMARY KEY,
                    client_id     TEXT NOT NULL UNIQUE,
                    secret_hash   TEXT,
                    redirect_uris TEXT NOT NULL,
                    logout_uri    TEXT,
                    salt          TEXT NOT NULL,
                    created_at    TEXT NOT NULL,
                    created_by    TEXT NOT NULL,
                    disabled_at   TEXT
                ) STRICT""",
                """CREATE TABLE oidc_request (
                    id           TEXT PRIMARY KEY,
                    client_id    TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    challenge    TEXT NOT NULL,
                    state        TEXT,
                    nonce        TEXT,
                    max_age      INTEGER,
                    prompt       TEXT,
                    issuer       TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    expires_at   TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE oidc_grant (
                    id           TEXT PRIMARY KEY,
                    client_id    TEXT NOT NULL,
                    principal    TEXT NOT NULL REFERENCES principal(id),
                    session_hash TEXT NOT NULL,
                    issuer       TEXT NOT NULL,
                    auth_time    INTEGER NOT NULL,
                    by_passkey   INTEGER NOT NULL,
                    refresh_hash TEXT UNIQUE,
                    created_at   TEXT NOT NULL,
                    revoked_at   TEXT
                ) STRICT""",
                "CREATE INDEX oidc_grant_client ON oidc_grant (client_id)",
                """CREATE TABLE oidc_code (
                    hash         TEXT PRIMARY KEY,
                    grant_id     TEXT NOT NULL REFERENCES oidc_grant(id),
                    client_id    TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    challenge    TEXT NOT NULL,
                    nonce        TEXT,
                    issuer       TEXT NOT NULL,
                    expires_at   TEXT NOT NULL,
                    used_at      TEXT
                ) STRICT""",
                """CREATE TABLE oidc_old_refresh (
                    hash     TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL REFERENCES oidc_grant(id)
                ) STRICT""",
                """CREATE TABLE oidc_access (
                    hash       TEXT PRIMARY KEY,
                    grant_id   TEXT NOT NULL REFERENCES oidc_grant(id),
                    expires_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX oidc_access_grant ON oidc_access (grant_id)",
                """CREATE TABLE oidc_key (
                    kid        TEXT PRIMARY KEY,
                    public     BLOB NOT NULL,
                    sealed     BLOB NOT NULL,
                    nonce      BLOB NOT NULL,
                    created_at TEXT NOT NULL
                ) STRICT""",
            ),
        ),
        Migration(
            2,
            "forward sign-in: the host of a service, open starts and service sessions",
            (
                "ALTER TABLE oidc_service ADD COLUMN forward_host TEXT",
                "CREATE UNIQUE INDEX oidc_service_forward_host ON oidc_service (forward_host)",
                """CREATE TABLE oidc_forward_start (
                    state_hash   TEXT PRIMARY KEY,
                    browser_hash TEXT NOT NULL,
                    client_id    TEXT NOT NULL,
                    verifier     TEXT NOT NULL,
                    return_url   TEXT NOT NULL,
                    issuer       TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    expires_at   TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE oidc_forward_session (
                    hash       TEXT PRIMARY KEY,
                    grant_id   TEXT NOT NULL REFERENCES oidc_grant(id),
                    client_id  TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX oidc_forward_session_grant ON oidc_forward_session (grant_id)",
            ),
        ),
        Migration(
            3,
            "agent tokens: what each short token was issued for, for introspection",
            (
                """CREATE TABLE oidc_agent_token (
                    jti        TEXT PRIMARY KEY,
                    audience   TEXT NOT NULL,
                    credential TEXT NOT NULL,
                    issuer     TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX oidc_agent_token_expiry ON oidc_agent_token (expires_at)",
            ),
        ),
        Migration(
            4,
            "the Services page: a display name and the address people open",
            (
                "ALTER TABLE oidc_service ADD COLUMN label TEXT",
                "ALTER TABLE oidc_service ADD COLUMN url TEXT",
            ),
        ),
        Migration(
            5,
            "back-channel sign-out: the session id a service knows and the message queue",
            (
                # The ``sid`` claim of the ID token; empty when the service never got one (a
                # sign-in from before this step, or a forward service).
                "ALTER TABLE oidc_grant ADD COLUMN sid TEXT",
                # When the watch on this sign-in stopped: its end was queued for the service, or
                # there is nothing left to tell (see signout.py).
                "ALTER TABLE oidc_grant ADD COLUMN logout_at TEXT",
                # What ended before this step, in any way, stays ended and is not announced.
                f"UPDATE oidc_grant SET logout_at = {_NOW},"  # noqa: S608 (constants only)
                f" revoked_at = COALESCE(revoked_at, {_NOW})"
                " WHERE revoked_at IS NOT NULL"
                " OR client_id IN (SELECT client_id FROM oidc_service"
                " WHERE disabled_at IS NOT NULL)"
                " OR NOT EXISTS (SELECT 1 FROM web_session w JOIN token t ON t.id = w.token"
                " JOIN principal p ON p.id = w.principal WHERE w.hash = oidc_grant.session_hash"
                f" AND w.ended_at IS NULL AND w.expires_at > {_NOW}"
                f" AND w.last_seen_at > {_IDLE} AND t.revoked_at IS NULL"
                f" AND (t.expires_at IS NULL OR t.expires_at > {_NOW}) AND p.active = 1)",
                # Rights cannot be weighed here: 1 until the first round has looked at them.
                "ALTER TABLE oidc_grant ADD COLUMN from_before INTEGER NOT NULL DEFAULT 0",
                "UPDATE oidc_grant SET from_before = 1 WHERE logout_at IS NULL",
                # Grants are kept; the watch reads only the open ones.
                "CREATE INDEX oidc_grant_open ON oidc_grant (session_hash) WHERE logout_at IS NULL",
                "CREATE INDEX oidc_code_grant ON oidc_code (grant_id)",
                """CREATE TABLE oidc_logout (
                    id            TEXT PRIMARY KEY,
                    client_id     TEXT NOT NULL,
                    principal     TEXT NOT NULL REFERENCES principal(id),
                    issuer        TEXT NOT NULL,
                    sid           TEXT,
                    reason        TEXT NOT NULL,
                    created_at    TEXT NOT NULL,
                    due_at        TEXT NOT NULL,
                    tries         INTEGER NOT NULL DEFAULT 0,
                    -- set while one process delivers it; stale once this time has passed
                    claimed_until TEXT,
                    last_error    TEXT,
                    -- arrived, or given up (the audit log says which)
                    done_at       TEXT
                ) STRICT""",
                "CREATE INDEX oidc_logout_due ON oidc_logout (due_at) WHERE done_at IS NULL",
            ),
        ),
        Migration(
            6,
            "the secret before the last one, and until when it still works",
            (
                "ALTER TABLE oidc_service ADD COLUMN old_secret_hash TEXT",
                "ALTER TABLE oidc_service ADD COLUMN old_secret_until TEXT",
            ),
        ),
    ),
)


def _ahead(moment: object) -> bool:
    """Whether a stored moment is still to come; one that cannot be read is not."""
    try:
        return datetime.fromisoformat(str(moment)) > datetime.now(UTC)
    except (ValueError, TypeError):
        return False


class ServiceError(ValueError):
    """A service registration or change is not acceptable."""


class NoOldSecret(ServiceError):
    """There is no working secret that could go on next to a new one."""


class UnknownService(ServiceError):
    """There is no service with this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"no service named {name}")


class KeyFileError(Exception):
    """The wrapping key file exists but is not a private 32-byte file of this user."""


# Why a sign-in request is not followed: told to the person at MVD, never to the address.
UNKNOWN_SERVICE = "unknown or disabled service"
UNKNOWN_ADDRESS = "the redirect address is not one the service registered"


class Need(StrEnum):
    """What the person still has to do before the service gets a code."""

    SIGN_IN = "sign_in"
    FRESH = "fresh"  # sign in again (``prompt=login``)
    PASSKEY = "passkey"  # a recent strong sign-in (``max_age``)


@dataclass(frozen=True)
class Service:
    name: str
    client_id: str
    confidential: bool
    redirect_uris: tuple[str, ...]
    logout_uri: str | None
    created_at: str
    created_by: str
    disabled: bool
    forward_host: str | None = None
    label: str | None = None
    url: str | None = None
    # Until when the secret before the last one works too; None when only one works.
    old_secret_until: str | None = None

    @property
    def sign_in(self) -> str:
        """How people sign in: ``none`` (only a link on the Services page), ``oidc`` (the
        service speaks OpenID Connect) or ``forward`` (the estate proxy asks MVD)."""
        if self.forward_host is not None:
            return "forward"
        return "oidc" if self.redirect_uris else "none"

    @property
    def scope(self) -> str:
        return service_scope(self.name)

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "client_id": self.client_id,
            "confidential": self.confidential,
            "redirect_uris": list(self.redirect_uris),
            "logout_uri": self.logout_uri,
            "created_at": self.created_at,
            "created_by": self.created_by,
            "disabled": self.disabled,
            "forward_host": self.forward_host,
            "label": self.label,
            "url": self.url,
            "sign_in": self.sign_in,
            "old_secret_until": self.old_secret_until,
        }


@dataclass(frozen=True)
class ForwardUser:
    """Who a forward sign-in cookie belongs to, as the service may know it."""

    subject: str
    name: str
    auth_time: int
    amr: tuple[str, ...]


@dataclass(frozen=True)
class PendingSignIn:
    id: str
    service: Service
    redirect_uri: str
    challenge: str
    state: str | None
    nonce: str | None
    max_age: int | None
    prompt: str | None
    issuer: str
    created_at: datetime


# What a service hears about how the person signed in, with the values of RFC 8176. A passkey
# proves possession of a key with user verification; MVD does not verify hardware
# attestation, so it never says "hwk". A code from an authenticator app is a one-time password
# ("otp", which names RFC 6238) and a second factor. A code by mail reached the person over a
# second channel ("mca"); it proves no second device, so it is neither "otp" nor "mfa". A
# token or a one-time sign-in link is a shared secret.
AMR: dict[Method, tuple[str, ...]] = {
    Method.PASSKEY: ("pop", "user"),
    Method.PASSWORD_TOTP: ("pwd", "otp", "mfa"),
    Method.PASSWORD_MAIL: ("pwd", "mca"),
    Method.PASSWORD_STEP: ("pwd",),
    Method.SECRET: ("pwd",),
}


def acr_of(method: Method) -> str:
    if method is Method.PASSKEY:
        return "mvd:passkey"
    return "mvd:secret" if method is Method.SECRET else "mvd:strong"


def service_scope(name: str) -> str:
    return f"service:{scope_segment(name)}"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def thumbprint(x: str) -> str:
    """The RFC 7638 thumbprint of an Ed25519 public key (its ``kid``)."""
    return b64u(hashlib.sha256(_json_bytes({"crv": "Ed25519", "kty": "OKP", "x": x})).digest())


def sign_jwt(key: Ed25519PrivateKey, kid: str, claims: dict[str, Any], *, typ: str = "JWT") -> str:
    """A compact JWS (RFC 7515) with ``alg`` EdDSA (RFC 8037) over ``claims``; ``typ`` is
    ``JWT`` for ID tokens, ``at+jwt`` for access tokens (RFC 9068) and ``logout+jwt`` for
    logout tokens."""
    header = b64u(_json_bytes({"alg": "EdDSA", "kid": kid, "typ": typ}))
    payload = b64u(_json_bytes(claims))
    signing_input = f"{header}.{payload}".encode("ascii")
    return f"{header}.{payload}.{b64u(key.sign(signing_input))}"


def _later(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="microseconds")


def _past(value: object) -> bool:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return True
    return when.tzinfo is None or when <= datetime.now(UTC)


def _make_wrap_key(path: Path) -> None:
    """A new key under its name only once it is whole: two first users at the same moment end up
    with the same key, and never read half a file."""
    part = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    made = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(made, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(secrets.token_bytes(32))
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(FileExistsError):  # the other one was first: use that key
            os.link(part, path)
    finally:
        part.unlink(missing_ok=True)


def read_or_make_wrap_key(path: Path) -> bytes:
    """The 32-byte wrapping key from a private file, made (mode 0600) when absent. An
    existing file must be a regular 0400 or 0600 file of this user with exactly 32 bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        _make_wrap_key(path)
        fd = os.open(path, flags)
    except OSError as exc:
        raise KeyFileError(f"the signing key file cannot be opened: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) not in (0o400, 0o600)
        ):
            raise KeyFileError("the signing key file must be a private 0400 or 0600 file")
        data = handle.read(33)
    if len(data) != 32:
        raise KeyFileError("the signing key file must hold exactly 32 bytes")
    return data


class SigningKeys:
    """Ed25519 signing keys: the private half sealed in the store, the wrapping key in a file."""

    def __init__(self, store: Store, wrap_path: Path) -> None:
        self._store = store
        self._wrap_path = wrap_path
        self._lock = threading.Lock()
        self._current: tuple[str, Ed25519PrivateKey, datetime] | None = None

    def _wrap(self) -> AESGCM:
        return AESGCM(read_or_make_wrap_key(self._wrap_path))

    def derived(self, label: bytes) -> bytes:
        """A 32-byte key for ``label``, derived from the wrapping key (HMAC-SHA256)."""
        return hmac.new(read_or_make_wrap_key(self._wrap_path), label, hashlib.sha256).digest()

    def rotate(self) -> str:
        """Make a new signing key and use it from now on; returns its ``kid``."""
        with self._lock:
            return self._make()[0]

    def _make(self) -> tuple[str, Ed25519PrivateKey, datetime]:
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        kid = thumbprint(b64u(public))
        nonce = secrets.token_bytes(12)
        private = key.private_bytes_raw()
        sealed = self._wrap().encrypt(nonce, private, kid.encode("ascii"))
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO oidc_key (kid, public, sealed, nonce, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (kid, public, sealed, nonce, now.isoformat(timespec="microseconds")),
            )
        self._current = (kid, key, now)
        return self._current

    def current(self) -> tuple[str, Ed25519PrivateKey]:
        """The signing key: the newest one that opens with the wrapping key and is younger
        than a year, or a new one."""
        with self._lock:
            now = datetime.now(UTC)
            if self._current is None:
                with self._store.reading() as conn:
                    row = conn.execute(
                        "SELECT kid, sealed, nonce, created_at FROM oidc_key"
                        " ORDER BY created_at DESC LIMIT 1"
                    ).fetchone()
                if row is not None:
                    try:
                        private = self._wrap().decrypt(
                            bytes(row[2]), bytes(row[1]), str(row[0]).encode("ascii")
                        )
                        self._current = (
                            str(row[0]),
                            Ed25519PrivateKey.from_private_bytes(private),
                            datetime.fromisoformat(str(row[3])),
                        )
                    except Exception:  # noqa: BLE001 (another wrapping key: make a new key)
                        self._current = None
            found = self._current
            if found is None or now - found[2] > timedelta(days=KEY_DAYS):
                found = self._make()
            return found[0], found[1]

    def published(self) -> list[dict[str, str]]:
        """The key set: the current key and the one before it (public halves only)."""
        self.current()
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kid, public FROM oidc_key ORDER BY created_at DESC LIMIT 2"
            ).fetchall()
        return [
            {
                "kty": "OKP",
                "crv": "Ed25519",
                "x": b64u(bytes(row[1])),
                "kid": str(row[0]),
                "alg": "EdDSA",
                "use": "sig",
            }
            for row in rows
        ]


def _clean_uris(uris: object) -> tuple[str, ...]:
    if (
        not isinstance(uris, (list, tuple))
        or not uris
        or len(uris) > MAX_REDIRECT_URIS
        or not all(isinstance(u, str) and valid_redirect_uri(u) for u in uris)
        or len(set(uris)) != len(uris)
    ):
        raise ServiceError(
            f"give 1 to {MAX_REDIRECT_URIS} different redirect addresses: https, or http on"
            " this computer, without a fragment or a wildcard"
        )
    return tuple(str(u) for u in uris)


def forward_host_of(uris: tuple[str, ...]) -> str:
    """The host of a forward service from its one redirect address."""
    if len(uris) != 1:
        raise ServiceError("a forward service has exactly one redirect address")
    parts = urlsplit(uris[0])
    host = https_host(parts.netloc)
    if (
        parts.scheme != "https"
        or parts.path != FORWARD_CALLBACK
        or parts.query
        or not HOST.fullmatch(host)
    ):
        raise ServiceError(
            f"the redirect address of a forward service is https://<host>{FORWARD_CALLBACK}"
        )
    return host


def _clean_label(label: object) -> str | None:
    """The display name of a service: one line of 1 to 80 characters, or none."""
    if label is None:
        return None
    text = label.strip() if isinstance(label, str) else ""
    if not text or len(text) > MAX_LABEL_LENGTH or not text.isprintable():
        raise ServiceError(f"a display name is one line of 1 to {MAX_LABEL_LENGTH} characters")
    return text


def _clean_url(url: object) -> str | None:
    """The address people open: http or https, never with user info (it is shown as a link)."""
    if url is None:
        return None
    problem = ServiceError("the address of a service is a full http or https address")
    text = url.strip() if isinstance(url, str) else ""
    if not text or len(text) > MAX_URL_LENGTH or not text.isprintable() or " " in text:
        raise problem
    if "\\" in text:
        raise problem
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError:
        raise problem from None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise problem
    return text


def _clean_logout(uri: object) -> str | None:
    if uri is None:
        return None
    if not isinstance(uri, str) or not valid_redirect_uri(uri) or not uri.startswith("https://"):
        raise ServiceError("the sign-out address must be an https address")
    return uri


class OIDC:
    """Registered services, sign-in requests, codes, grants and tokens in one store."""

    def __init__(
        self,
        store: Store,
        identities: Identities,
        sessions: Sessions,
        permissions: Permissions,
        wrap_path: Path | None = None,
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the oidc schema")
        self._store = store
        self._identities = identities
        self._sessions = sessions
        self._permissions = permissions
        self.keys = SigningKeys(store, wrap_path or store.path.parent / WRAP_FILE)

    # -- the registry ---------------------------------------------------------------

    @staticmethod
    def _service(row: sqlite3.Row | tuple[Any, ...]) -> Service:
        return Service(
            name=str(row[0]),
            client_id=str(row[1]),
            confidential=row[2] is not None,
            redirect_uris=tuple(json.loads(str(row[3]))),
            logout_uri=str(row[4]) if row[4] is not None else None,
            created_at=str(row[5]),
            created_by=str(row[6]),
            disabled=row[7] is not None,
            forward_host=str(row[8]) if row[8] is not None else None,
            label=str(row[9]) if row[9] is not None else None,
            url=str(row[10]) if row[10] is not None else None,
            old_secret_until=str(row[11]) if row[11] is not None and _ahead(row[11]) else None,
        )

    _SELECT = (
        "SELECT name, client_id, secret_hash, redirect_uris, logout_uri, created_at, created_by,"
        " disabled_at, forward_host, label, url, old_secret_until FROM oidc_service"
    )

    def services(self) -> list[Service]:
        with self._store.reading() as conn:
            rows = conn.execute(self._SELECT + " ORDER BY name").fetchall()
        return [self._service(r) for r in rows]

    def service(self, name: str) -> Service | None:
        with self._store.reading() as conn:
            row = conn.execute(self._SELECT + " WHERE name = ?", (name,)).fetchone()
        return self._service(row) if row is not None else None

    def by_client(self, client_id: str) -> Service | None:
        if not client_id or len(client_id) > MAX_TOKEN_LENGTH:
            return None
        with self._store.reading() as conn:
            row = conn.execute(self._SELECT + " WHERE client_id = ?", (client_id,)).fetchone()
        return self._service(row) if row is not None else None

    def register(
        self,
        name: str,
        redirect_uris: object,
        *,
        confidential: bool,
        logout_uri: str | None,
        by: Principal,
        forward: bool = False,
        label: str | None = None,
        url: str | None = None,
    ) -> tuple[Service, str | None]:
        """Register a service: ``(service, secret)``; the secret (confidential clients
        only) is returned once and stored as its digest.

        Without redirect addresses it is only a link on the Services page: nobody signs in
        to it through MVD and it has no secret.

        A forward service (``forward``) is a web interface without sign-in code behind the
        estate proxy: its one redirect address is ``https://<host>/_mvd/callback``, MVD
        itself takes the code there, and it has no secret (no one else may use its code)."""
        if not NAME.fullmatch(name):
            raise ServiceError("a service name is 1 to 48 lower-case letters, digits, . _ or -")
        uris = _clean_uris(redirect_uris) if redirect_uris or forward else ()
        if confidential and not uris:
            raise ServiceError("a service without sign-in through MVD has no secret")
        shown, address = _clean_label(label), _clean_url(url)
        forward_host = None
        if forward:
            forward_host = forward_host_of(uris)
            if confidential:
                raise ServiceError("a forward service has no secret")
            if self.forward_service(forward_host) is not None:
                raise ServiceError(f"a forward service for {forward_host} exists")
        logout_uri = _clean_logout(logout_uri)
        if self.service(name) is not None:
            raise ServiceError(f"a service named {name} exists")
        client_id = CLIENT_PREFIX + secrets.token_urlsafe(16)
        secret = SECRET_PREFIX + secrets.token_urlsafe(32) if confidential else None
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO oidc_service (name, client_id, secret_hash, redirect_uris,"
                " logout_uri, salt, created_at, created_by, forward_host, label, url)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    client_id,
                    digest(secret) if secret else None,
                    json.dumps(list(uris)),
                    logout_uri,
                    secrets.token_hex(32),
                    utc_now(),
                    by.actor,
                    forward_host,
                    shown,
                    address,
                ),
            )
        found = self.service(name)
        if found is None:
            raise UnknownService(name)
        return found, secret

    def update(self, name: str, changes: Mapping[str, object]) -> tuple[Service, str | None]:
        """Change a service: ``(service, secret)``; only the fields in ``changes`` change
        (``label``, ``url``, ``redirect_uris``, ``logout_uri``, ``forward``). Its name,
        client id and subjects stay.

        When a service gets sign-in of its own (from no addresses to some) it also gets a
        new secret, returned once, unless ``confidential`` is given as false: a service
        never becomes a public client without someone saying so.

        A redirect address that goes away also ends what still pointed at it: open sign-in
        requests and unused codes. Without any address left, or when a forward service moves
        to another host, every sign-in it holds ends too. ``forward`` can only be chosen
        while the service has no sign-in yet."""
        unknown = set(changes) - {
            "label",
            "url",
            "redirect_uris",
            "logout_uri",
            "forward",
            "confidential",
        }
        if unknown:
            raise ServiceError("unknown field: " + ", ".join(sorted(unknown)))
        with self._store.unit() as conn:
            row = conn.execute(self._SELECT + " WHERE name = ?", (name,)).fetchone()
            if row is None:
                raise UnknownService(name)
            old = self._service(row)
            label = _clean_label(changes["label"]) if "label" in changes else old.label
            url = _clean_url(changes["url"]) if "url" in changes else old.url
            logout = (
                _clean_logout(changes["logout_uri"]) if "logout_uri" in changes else old.logout_uri
            )
            uris = old.redirect_uris
            if "redirect_uris" in changes:
                wanted = changes["redirect_uris"]
                uris = _clean_uris(wanted) if wanted else ()
            was_forward = old.forward_host is not None
            forward = bool(changes.get("forward", was_forward))
            if old.redirect_uris and uris and forward != was_forward:
                raise ServiceError("turn sign-in off first to change how people sign in")
            forward_host = forward_host_of(uris) if forward and uris else None
            if forward_host is not None and forward_host != old.forward_host:
                taken = conn.execute(
                    "SELECT 1 FROM oidc_service WHERE forward_host IN (?, ?) AND name <> ?",
                    (forward_host, f"{forward_host}:443", name),
                ).fetchone()
                if taken is not None:
                    raise ServiceError(f"a forward service for {forward_host} exists")
            starts = bool(uris) and not old.redirect_uris
            wants = changes.get("confidential")
            if wants is not None and (not starts or (forward and wants)):
                raise ServiceError(
                    "confidential is chosen when a service without a proxy gets its first"
                    " redirect addresses"
                )
            keeps = bool(old.redirect_uris and uris)
            secret = None
            if starts and not forward and wants is not False:
                secret = SECRET_PREFIX + secrets.token_urlsafe(32)
            conn.execute(
                "UPDATE oidc_service SET label = ?, url = ?, redirect_uris = ?, logout_uri = ?,"
                " forward_host = ?, secret_hash = CASE WHEN ? THEN secret_hash ELSE ? END,"
                " old_secret_hash = CASE WHEN ? THEN old_secret_hash END,"
                " old_secret_until = CASE WHEN ? THEN old_secret_until END"
                " WHERE name = ?",
                (
                    label,
                    url,
                    json.dumps(list(uris)),
                    logout,
                    forward_host,
                    keeps,
                    digest(secret) if secret else None,
                    keeps,
                    keeps,
                    name,
                ),
            )
            if old.redirect_uris and (not uris or forward_host != old.forward_host):
                self._end_sign_ins(conn, old.client_id)
            else:
                for gone in set(old.redirect_uris) - set(uris):
                    for table in ("oidc_request", "oidc_code"):
                        conn.execute(
                            f"DELETE FROM {table}"  # noqa: S608 (two fixed names)
                            " WHERE client_id = ? AND redirect_uri = ?"
                            + (" AND used_at IS NULL" if table == "oidc_code" else ""),
                            (old.client_id, gone),
                        )
            if logout is None and old.logout_uri is not None:
                # What ended before a new address is set is not announced there later.
                conn.execute(
                    "UPDATE oidc_grant SET logout_at = ?"
                    " WHERE client_id = ? AND revoked_at IS NOT NULL AND logout_at IS NULL",
                    (utc_now(), old.client_id),
                )
        found = self.service(name)
        if found is None:
            raise UnknownService(name)
        return found, secret

    def _end_sign_ins(self, conn: sqlite3.Connection, client_id: str) -> None:
        """End every sign-in a service holds and every one that is still under way."""
        for (grant_id,) in conn.execute(
            "SELECT id FROM oidc_grant WHERE client_id = ? AND revoked_at IS NULL", (client_id,)
        ).fetchall():
            self.end_grant(conn, str(grant_id))
        conn.execute("DELETE FROM oidc_request WHERE client_id = ?", (client_id,))
        conn.execute("DELETE FROM oidc_forward_start WHERE client_id = ?", (client_id,))

    def enable(self, name: str) -> bool:
        """Turn a service on again; False if it is on. Its secret works again as it was, but
        the sign-ins that ended when it was turned off stay ended."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT disabled_at FROM oidc_service WHERE name = ?", (name,)
            ).fetchone()
            if row is None:
                raise UnknownService(name)
            conn.execute("UPDATE oidc_service SET disabled_at = NULL WHERE name = ?", (name,))
        return row[0] is not None

    def disable(self, name: str) -> bool:
        """Turn a service off and end every sign-in it holds. False if already off. A secret
        that was on its way out ends too: turning on again brings back only the last one."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT client_id, disabled_at FROM oidc_service WHERE name = ?", (name,)
            ).fetchone()
            if row is None:
                raise UnknownService(name)
            if row[1] is not None:
                return False
            conn.execute(
                "UPDATE oidc_service SET disabled_at = ?, old_secret_hash = NULL,"
                " old_secret_until = NULL WHERE name = ?",
                (utc_now(), name),
            )
            self._end_sign_ins(conn, str(row[0]))
        return True

    def rotate_secret(self, name: str, *, grace: timedelta = timedelta(0)) -> str:
        """A new client secret (shown once). The old one stops working now, or after
        ``grace``, so a service can switch over without a gap; one from before that always
        stops now. A public client becomes confidential. Also while the service is off, so a
        leaked secret can be replaced before it is turned on again."""
        if not timedelta(0) <= grace <= MAX_SECRET_GRACE:
            raise ServiceError(f"the old secret can work for at most {MAX_SECRET_GRACE.days} days")
        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT secret_hash, disabled_at FROM oidc_service WHERE name = ?"
                " AND forward_host IS NULL AND redirect_uris <> '[]'",
                (name,),
            ).fetchone()
            if row is None:
                raise ServiceError(f"no service named {name} that can hold a secret")
            if grace and row[0] is None:
                raise NoOldSecret(f"{name} has no secret that could go on working")
            if grace and row[1] is not None:
                raise NoOldSecret(f"{name} is off, so its old secret does not work")
            until = (datetime.now(UTC) + grace).isoformat(timespec="microseconds")
            conn.execute(
                "UPDATE oidc_service SET secret_hash = ?, old_secret_hash = ?,"
                " old_secret_until = ? WHERE name = ?",
                (digest(secret), row[0] if grace else None, until if grace else None, name),
            )
        return secret

    def authenticate_client(self, client_id: str, secret: str | None) -> Service:
        """The service a token request comes from. A confidential client must send its
        secret; a public client must not send one."""
        failure = OAuthError("invalid_client", "client authentication failed", 401)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT name, secret_hash, disabled_at, forward_host, old_secret_hash,"
                " old_secret_until FROM oidc_service"
                " WHERE client_id = ?",
                (client_id,),
            ).fetchone()
        # A forward service's code is taken by MVD itself, never at the token endpoint.
        if row is None or row[2] is not None or row[3] is not None:
            raise failure
        if row[1] is None:
            matches = secret is None
        else:
            good = [str(row[1])]
            if row[4] is not None and _ahead(row[5]):
                good.append(str(row[4]))
            matches = (
                secret is not None
                and len(secret) <= MAX_TOKEN_LENGTH
                and any(hmac.compare_digest(digest(secret), one) for one in good)
            )
        found = self.service(str(row[0]))
        if not matches or found is None:
            raise failure
        return found

    def _salt(self, conn: sqlite3.Connection, client_id: str) -> bytes:
        row = conn.execute(
            "SELECT salt FROM oidc_service WHERE client_id = ?", (client_id,)
        ).fetchone()
        return bytes.fromhex(str(row[0]))

    def salt(self, client_id: str) -> bytes:
        """The service's own salt for pairwise ids."""
        with self._store.reading() as conn:
            return self._salt(conn, client_id)

    def subject(self, client_id: str, principal_id: str) -> str:
        """The pairwise subject of a person at one service: stable, and unlinkable across
        services without the salts."""
        with self._store.reading() as conn:
            salt = self._salt(conn, client_id)
        return b64u(hmac.new(salt, principal_id.encode("utf-8"), hashlib.sha256).digest())

    def _sid(self, conn: sqlite3.Connection, service: Service, session_hash: str) -> str | None:
        """The session id one service knows an MVD session by: opaque, and different at every
        service. A forward service gets no ID token, so it knows none."""
        if service.forward_host is not None:
            return None
        label = b"sid " + session_hash.encode("ascii")
        return b64u(hmac.new(self._salt(conn, service.client_id), label, hashlib.sha256).digest())

    def logout_token(
        self, message_id: str, client_id: str, principal_id: str, issuer: str, sid: str | None
    ) -> str:
        """A logout token (OpenID Connect Back-Channel Logout 1.0 section 2.4) for one try:
        two minutes, never a ``nonce``. The ``jti`` is the message's own random id, the same
        at every try, so a service can tell a repeat from a new sign-out. Without a ``sid``
        it ends every session the service has for this person."""
        now = int(datetime.now(UTC).timestamp())
        claims: dict[str, Any] = {
            "iss": issuer,
            "aud": client_id,
            "sub": self.subject(client_id, principal_id),
            "iat": now,
            "exp": now + LOGOUT_TOKEN_SECONDS,
            "jti": message_id,
            "events": {LOGOUT_EVENT: {}},
        }
        if sid is not None:
            claims["sid"] = sid
        kid, key = self.keys.current()
        return sign_jwt(key, kid, claims, typ="logout+jwt")

    # -- the authorization request -------------------------------------------------

    def start(
        self,
        *,
        issuer: str,
        params: dict[str, str],
    ) -> PendingSignIn:
        """Check an authorization request and keep it until the person is signed in.

        Raises :class:`RequestError` when the client or redirect address is not
        trustworthy (shown to the person, never redirected), and :class:`OAuthError`
        for every other problem (sent back to the service's redirect address).
        """
        service = self.by_client(params.get("client_id", ""))
        if service is None or service.disabled:
            raise RequestError(UNKNOWN_SERVICE)
        redirect_uri = params.get("redirect_uri")
        # Exact match only, also on this computer: a registered service knows its address.
        if redirect_uri is None or redirect_uri not in service.redirect_uris:
            raise RequestError(UNKNOWN_ADDRESS)
        if "request" in params:
            raise OAuthError("request_not_supported", "request objects are not supported")
        if "request_uri" in params:
            raise OAuthError("request_uri_not_supported", "request_uri is not supported")
        state = params.get("state")
        if state is not None and len(state) > MAX_STATE_LENGTH:
            raise OAuthError("invalid_request", "the state is too long")
        if params.get("response_type") != "code":
            raise OAuthError("unsupported_response_type", "only the code response type is served")
        if params.get("response_mode", "query") != "query":
            raise OAuthError("invalid_request", "only the query response mode is served")
        scope = params.get("scope", "")
        scopes = set(scope.split(" ")) if len(scope) <= MAX_SCOPE_LENGTH else set()
        if "openid" not in scopes:
            raise OAuthError("invalid_scope", "the openid scope is required")
        if not scopes <= SCOPES:
            raise OAuthError("invalid_scope", "only openid, profile and offline_access are served")
        challenge = params.get("code_challenge", "")
        if params.get("code_challenge_method") != "S256" or not CHALLENGE.fullmatch(challenge):
            raise OAuthError("invalid_request", "PKCE with S256 is required")
        nonce = params.get("nonce")
        if nonce is not None and not 0 < len(nonce) <= MAX_NONCE_LENGTH:
            raise OAuthError("invalid_request", "the nonce is empty or too long")
        max_age: int | None = None
        if "max_age" in params:
            text = params["max_age"]
            if not text.isascii() or not text.isdigit() or int(text) >= MAX_AGE_LIMIT:
                raise OAuthError("invalid_request", "max_age is a whole number of seconds")
            max_age = int(text)
        prompt = params.get("prompt")
        if prompt is not None and prompt not in ("none", "login"):
            raise OAuthError("invalid_request", "prompt is none or login")
        now = datetime.now(UTC)
        pending = PendingSignIn(
            REQUEST_PREFIX + secrets.token_hex(12),
            service,
            redirect_uri,
            challenge,
            state,
            nonce,
            max_age,
            prompt,
            issuer,
            now,
        )
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM oidc_request WHERE expires_at <= ?", (utc_now(),))
            conn.execute(
                "DELETE FROM oidc_request WHERE id IN (SELECT id FROM oidc_request"
                " ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (MAX_PENDING_REQUESTS - 1,),
            )
            conn.execute(
                "INSERT INTO oidc_request (id, client_id, redirect_uri, challenge, state, nonce,"
                " max_age, prompt, issuer, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pending.id,
                    service.client_id,
                    redirect_uri,
                    challenge,
                    state,
                    nonce,
                    max_age,
                    prompt,
                    issuer,
                    now.isoformat(timespec="microseconds"),
                    _later(REQUEST_SECONDS),
                ),
            )
        return pending

    def pending(self, request_id: str) -> PendingSignIn | None:
        """A sign-in request that still waits, for an enabled service."""
        if not REQUEST_ID.fullmatch(request_id or ""):
            return None
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, client_id, redirect_uri, challenge, state, nonce, max_age, prompt,"
                " issuer, created_at, expires_at FROM oidc_request WHERE id = ?",
                (request_id,),
            ).fetchone()
        if row is None or _past(row[10]):
            return None
        service = self.by_client(str(row[1]))
        # The address is checked again: it may be gone since the request came in.
        if service is None or service.disabled or str(row[2]) not in service.redirect_uris:
            return None
        return PendingSignIn(
            str(row[0]),
            service,
            str(row[2]),
            str(row[3]),
            str(row[4]) if row[4] is not None else None,
            str(row[5]) if row[5] is not None else None,
            int(row[6]) if row[6] is not None else None,
            str(row[7]) if row[7] is not None else None,
            str(row[8]),
            datetime.fromisoformat(str(row[9])),
        )

    @staticmethod
    def need(found: PendingSignIn, live: LiveSession | None) -> Need | None:
        """What the person still has to do, or None when the session is good enough. A
        sign-in made after the request came in always counts as fresh, so ``max_age=0``
        cannot loop."""
        if live is None:
            return Need.SIGN_IN
        if live.lapsed:
            # A remembered device: a service would take it for a sign-in with a passkey.
            return Need.PASSKEY
        after = live.started_at >= found.created_at
        if found.prompt == "login" and not after:
            return Need.FRESH
        if found.max_age is not None:
            age = (datetime.now(UTC) - live.started_at).total_seconds()
            if not live.strong or (age > found.max_age and not after):
                return Need.PASSKEY
        return None

    def _response(self, found: PendingSignIn, params: dict[str, str]) -> str:
        params = {**params, "iss": found.issuer}
        if found.state is not None:
            params["state"] = found.state
        return with_query(found.redirect_uri, params)

    def refuse(self, request_id: str, error: str, description: str) -> str:
        """End a request with an error: the address to send the browser back to."""
        found = self.pending(request_id)
        if found is None:
            raise OAuthError("invalid_request", "the request is unknown or has expired", 404)
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM oidc_request WHERE id = ?", (request_id,))
        return self._response(found, {"error": error, "error_description": description})

    def issue_code(self, request_id: str, live: LiveSession, session_hash: str) -> str:
        """The person is signed in and may use the service: record the grant, give a
        one-time code and return the address to send the browser back to. Runs in the
        caller's store unit (the audited ``core.service.use``)."""
        code = CODE_PREFIX + secrets.token_urlsafe(32)
        grant_id = "oig_" + secrets.token_hex(12)
        with self._store.unit() as conn:
            found = self.pending(request_id)
            if found is None:
                raise OAuthError("invalid_request", "the request is unknown or has expired", 404)
            conn.execute("DELETE FROM oidc_request WHERE id = ?", (request_id,))
            conn.execute(
                "INSERT INTO oidc_grant (id, client_id, principal, session_hash, issuer,"
                " auth_time, by_passkey, created_at, sid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant_id,
                    found.service.client_id,
                    live.principal.id,
                    session_hash,
                    found.issuer,
                    int(live.started_at.timestamp()),
                    # For the record only: what a service hears is read from the session.
                    int(live.method is Method.PASSKEY),
                    utc_now(),
                    self._sid(conn, found.service, session_hash),
                ),
            )
            conn.execute(
                "INSERT INTO oidc_code (hash, grant_id, client_id, redirect_uri, challenge,"
                " nonce, issuer, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(code),
                    grant_id,
                    found.service.client_id,
                    found.redirect_uri,
                    found.challenge,
                    found.nonce,
                    found.issuer,
                    _later(CODE_SECONDS),
                ),
            )
        return self._response(found, {"code": code})

    # -- the token endpoint --------------------------------------------------------

    def exchange_code(
        self,
        service: Service,
        *,
        code: str,
        redirect_uri: str,
        verifier: str,
        issuer: str,
    ) -> dict[str, object]:
        if len(code) > MAX_TOKEN_LENGTH or not code.startswith(CODE_PREFIX):
            raise OAuthError("invalid_grant", "the code is not valid")
        # The signing key first: it takes its own lock and the store, so it is never
        # asked for while this transaction holds the store (one lock order).
        signing = self.keys.current()
        with self._store.unit() as conn:
            redeemed = self._redeem(conn, service, code, redirect_uri, verifier, issuer)
            if not isinstance(redeemed, OAuthError):
                return self._issue(conn, redeemed[0], redeemed[2], issuer, redeemed[1], signing)
        # Raised outside the unit, so spending the code (or ending a replayed grant) stays.
        raise redeemed

    @staticmethod
    def _registered(conn: sqlite3.Connection, client_id: str) -> tuple[str, ...]:
        """The redirect addresses of a client as they are now."""
        row = conn.execute(
            "SELECT redirect_uris FROM oidc_service WHERE client_id = ?", (client_id,)
        ).fetchone()
        return tuple(json.loads(str(row[0]))) if row is not None else ()

    def _redeem(
        self,
        conn: sqlite3.Connection,
        service: Service,
        code: str,
        redirect_uri: str,
        verifier: str,
        issuer: str,
    ) -> tuple[str, str | None, LiveSession] | OAuthError:
        """Spend a code: ``(grant_id, nonce, session)`` of a grant that still stands, or the error
        to raise once the caller's unit is committed. A code used twice ends what it gave;
        a wrong detail spends it."""
        failure = OAuthError("invalid_grant", "the code is not valid")
        if len(code) > MAX_TOKEN_LENGTH or not code.startswith(CODE_PREFIX):
            return failure
        row = conn.execute(
            "SELECT grant_id, client_id, redirect_uri, challenge, expires_at, used_at,"
            " nonce, issuer FROM oidc_code WHERE hash = ?",
            (digest(code),),
        ).fetchone()
        if row is None:
            return failure
        grant_id = str(row[0])
        if row[5] is not None:
            # A code used twice was stolen or replayed: end what it gave.
            self._end_reused(conn, grant_id)
            failure = OAuthError("invalid_grant", "the code was already used")
        else:
            conn.execute(
                "UPDATE oidc_code SET used_at = ? WHERE hash = ?", (utc_now(), digest(code))
            )
            if (
                _past(row[4])
                or not hmac.compare_digest(str(row[1]), service.client_id)
                or not hmac.compare_digest(redirect_uri.encode(), str(row[2]).encode())
                or str(row[7]) != issuer
                or not pkce_matches(verifier, str(row[3]))
            ) or redirect_uri not in self._registered(conn, service.client_id):
                pass
            elif (live := self._live_grant(conn, grant_id)) is None:
                failure = OAuthError("invalid_grant", "the sign-in has ended")
            else:
                return grant_id, (str(row[6]) if row[6] is not None else None), live
        return failure

    def refresh(self, service: Service, *, refresh_token: str, issuer: str) -> dict[str, object]:
        if len(refresh_token) > MAX_TOKEN_LENGTH or not refresh_token.startswith(REFRESH_PREFIX):
            raise OAuthError("invalid_grant", "the refresh token is not valid")
        hashed = digest(refresh_token)
        failure = OAuthError("invalid_grant", "the refresh token is not valid")
        signing = self.keys.current()
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT id, client_id, issuer FROM oidc_grant WHERE refresh_hash = ?", (hashed,)
            ).fetchone()
            if row is None:
                old = conn.execute(
                    "SELECT grant_id FROM oidc_old_refresh WHERE hash = ?", (hashed,)
                ).fetchone()
                if old is not None:
                    # A refresh token used twice: someone else has a copy; end the sign-in.
                    self._end_reused(conn, str(old[0]))
                    failure = OAuthError("invalid_grant", "the refresh token was already used")
            elif not hmac.compare_digest(str(row[1]), service.client_id) or str(row[2]) != issuer:
                # A refresh keeps the issuer of the code exchange that started the grant.
                pass
            elif (live := self._live_grant(conn, str(row[0]))) is None:
                failure = OAuthError("invalid_grant", "the sign-in has ended")
            else:
                return self._issue(conn, str(row[0]), live, issuer, None, signing)
        raise failure

    def _issue(
        self,
        conn: sqlite3.Connection,
        grant_id: str,
        live: LiveSession,
        issuer: str,
        nonce: str | None,
        signing: tuple[str, Ed25519PrivateKey],
    ) -> dict[str, object]:
        row = conn.execute(
            "SELECT client_id, principal, auth_time, refresh_hash, sid FROM oidc_grant"
            " WHERE id = ?",
            (grant_id,),
        ).fetchone()
        client_id, principal_id = str(row[0]), str(row[1])
        if row[3] is not None:
            conn.execute(
                "INSERT OR IGNORE INTO oidc_old_refresh (hash, grant_id) VALUES (?, ?)",
                (str(row[3]), grant_id),
            )
        access = ACCESS_PREFIX + secrets.token_urlsafe(32)
        refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
        conn.execute(
            "UPDATE oidc_grant SET refresh_hash = ? WHERE id = ?", (digest(refresh), grant_id)
        )
        conn.execute("DELETE FROM oidc_access WHERE expires_at <= ?", (utc_now(),))
        conn.execute(
            "INSERT INTO oidc_access (hash, grant_id, expires_at) VALUES (?, ?, ?)",
            (digest(access), grant_id, _later(ACCESS_SECONDS)),
        )
        person = self._identities.get(principal_id)
        now = int(datetime.now(UTC).timestamp())
        claims: dict[str, Any] = {
            "iss": issuer,
            "aud": client_id,
            "azp": client_id,
            "sub": b64u(
                hmac.new(
                    self._salt(conn, client_id), principal_id.encode("utf-8"), hashlib.sha256
                ).digest()
            ),
            "name": person.name if person else "",
            "iat": now,
            "exp": now + ID_TOKEN_SECONDS,
            "auth_time": int(row[2]),
            "amr": list(AMR[live.method]),
            "acr": acr_of(live.method),
        }
        if row[4] is not None:
            claims["sid"] = str(row[4])
        if nonce is not None:
            claims["nonce"] = nonce
        kid, key = signing
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": ACCESS_SECONDS,
            "refresh_token": refresh,
            "id_token": sign_jwt(key, kid, claims),
            "scope": "openid profile",
        }

    @staticmethod
    def end_grant(conn: sqlite3.Connection, grant_id: str) -> None:
        """End one sign-in to a service, inside the caller's transaction."""
        conn.execute(
            "UPDATE oidc_grant SET revoked_at = ?, refresh_hash = NULL"
            " WHERE id = ? AND revoked_at IS NULL",
            (utc_now(), grant_id),
        )
        conn.execute("DELETE FROM oidc_access WHERE grant_id = ?", (grant_id,))
        conn.execute("DELETE FROM oidc_forward_session WHERE grant_id = ?", (grant_id,))

    def _end_reused(self, conn: sqlite3.Connection, grant_id: str) -> None:
        """A code or refresh token of this sign-in was used twice: end it, and every other one
        of the same MVD session at the same service. They share a ``sid``, so the service
        ends them all. A sign-in that had already ended takes no later one with it."""
        row = conn.execute(
            "SELECT session_hash, client_id FROM oidc_grant WHERE id = ? AND revoked_at IS NULL",
            (grant_id,),
        ).fetchone()
        if row is None:
            return
        self.end_grant(conn, grant_id)
        for (other,) in conn.execute(
            "SELECT id FROM oidc_grant INDEXED BY oidc_grant_open"
            " WHERE session_hash = ? AND client_id = ? AND logout_at IS NULL",
            (str(row[0]), str(row[1])),
        ).fetchall():
            self.end_grant(conn, str(other))

    def _live_grant(self, conn: sqlite3.Connection, grant_id: str) -> LiveSession | None:
        """The MVD session of a grant that still stands: not revoked, its service enabled, the
        MVD session that started it alive and the person still holding
        ``core.service.use`` on the service. Anything else ends the grant, except a session
        that only went idle or ran out: that is refused too, for good, but it is not a
        sign-out, so nothing is ended for the service to hear about (signout.py)."""
        row = conn.execute(
            "SELECT g.principal, g.session_hash, g.revoked_at, s.name, s.disabled_at"
            " FROM oidc_grant g JOIN oidc_service s ON s.client_id = g.client_id"
            " WHERE g.id = ?",
            (grant_id,),
        ).fetchone()
        if row is None or row[2] is not None:
            return None
        live = None if row[4] is not None else self._sessions.live_by_digest(str(row[1]))
        if live is None and row[4] is None and self._sessions.ran_out(str(row[1])):
            return None
        if (
            live is None
            or live.principal.id != str(row[0])
            or live.principal.kind is not Kind.PERSON
            or not self._permissions.allowed(live.principal, USE_ACTION, service_scope(str(row[3])))
        ):
            self.end_grant(conn, grant_id)
            return None
        return live

    def userinfo(self, token: str) -> dict[str, str] | None:
        """The claims for an access token, or None when it is not (or no longer) valid."""
        if len(token) > MAX_TOKEN_LENGTH or not token.startswith(ACCESS_PREFIX):
            return None
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT a.grant_id, a.expires_at, g.client_id FROM oidc_access a"
                " JOIN oidc_grant g ON g.id = a.grant_id WHERE a.hash = ?",
                (digest(token),),
            ).fetchone()
            if row is None or _past(row[1]):
                return None
            live = self._live_grant(conn, str(row[0]))
            if live is None:
                return None
            person = live.principal
            client_id = str(row[2])
        return {"sub": self.subject(client_id, person.id), "name": person.name}

    # -- forward sign-in (ADR 0005 decision 4) --------------------------------------

    def forward_service(self, host: str) -> Service | None:
        """The forward service for a host (``name`` or ``name:port``); the default https port
        may be there or not, also in a row stored with it. Where both forms are stored, the
        one that is not disabled counts."""
        host = https_host(host)
        if not HOST.fullmatch(host):
            return None
        with self._store.reading() as conn:
            row = conn.execute(
                self._SELECT + " WHERE forward_host IN (?, ?)"
                " ORDER BY disabled_at IS NOT NULL, length(forward_host)",
                (host, f"{host}:443"),
            ).fetchone()
        return self._service(row) if row is not None else None

    def forward_begin(
        self, service: Service, *, issuer: str, return_url: str, browser: str
    ) -> dict[str, str]:
        """Start a forward sign-in for a browser: the authorization request parameters MVD
        sends it to (MVD keeps the PKCE verifier). The start is bound to ``browser``, a
        random value in a cookie on the service's host, so a code meant for one browser
        cannot sign in another (no login cross-site request forgery)."""
        if service.forward_host is None or service.disabled:
            raise RequestError("not a forward service")
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = b64u(hashlib.sha256(verifier.encode("ascii")).digest())
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM oidc_forward_start WHERE expires_at <= ?", (utc_now(),))
            conn.execute(
                "DELETE FROM oidc_forward_start WHERE state_hash IN (SELECT state_hash FROM"
                " oidc_forward_start ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (MAX_PENDING_REQUESTS - 1,),
            )
            conn.execute(
                "INSERT INTO oidc_forward_start (state_hash, browser_hash, client_id, verifier,"
                " return_url, issuer, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(state),
                    digest(browser),
                    service.client_id,
                    verifier,
                    return_url,
                    issuer,
                    datetime.now(UTC).isoformat(timespec="microseconds"),
                    _later(REQUEST_SECONDS),
                ),
            )
        return {
            "response_type": "code",
            "client_id": service.client_id,
            "redirect_uri": service.redirect_uris[0],
            "scope": "openid",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }

    def forward_finish(
        self, service: Service, *, code: str, state: str, browser: str
    ) -> tuple[str, str]:
        """Take the code at the service's callback: ``(cookie value, return address)``.
        The start must belong to this browser and service; the code is spent as at the
        token endpoint. The cookie value is kept as its digest and lasts one hour."""
        failure = OAuthError("invalid_grant", "the sign-in could not be finished", 403)
        if (
            service.forward_host is None
            or service.disabled
            or not 0 < len(state) <= MAX_STATE_LENGTH
            or not 0 < len(browser) <= MAX_TOKEN_LENGTH
        ):
            raise failure
        token = FORWARD_PREFIX + secrets.token_urlsafe(32)
        outcome: tuple[str, str] | OAuthError = failure
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT browser_hash, client_id, verifier, return_url, issuer, expires_at"
                " FROM oidc_forward_start WHERE state_hash = ?",
                (digest(state),),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "DELETE FROM oidc_forward_start WHERE state_hash = ?", (digest(state),)
                )
            if (
                row is not None
                and not _past(row[5])
                and hmac.compare_digest(str(row[0]), digest(browser))
                and hmac.compare_digest(str(row[1]), service.client_id)
            ):
                redeemed = self._redeem(
                    conn, service, code, service.redirect_uris[0], str(row[2]), str(row[4])
                )
                if isinstance(redeemed, OAuthError):
                    outcome = OAuthError(redeemed.error, redeemed.description, 403)
                else:
                    conn.execute(
                        "DELETE FROM oidc_forward_session WHERE expires_at <= ?", (utc_now(),)
                    )
                    conn.execute(
                        "INSERT INTO oidc_forward_session (hash, grant_id, client_id,"
                        " expires_at) VALUES (?, ?, ?, ?)",
                        (digest(token), redeemed[0], service.client_id, _later(FORWARD_SECONDS)),
                    )
                    outcome = (token, str(row[3]))
        # Raised outside the unit, so a spent start or code stays spent.
        if isinstance(outcome, OAuthError):
            raise outcome
        return outcome

    def forward_user(self, service: Service, token: str) -> ForwardUser | None:
        """The person a forward cookie names, checked against the MVD session at every
        call: None when it expired, belongs to another service, or the grant has ended."""
        if (
            service.disabled
            or len(token) > MAX_TOKEN_LENGTH
            or not token.startswith(FORWARD_PREFIX)
        ):
            return None
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT f.grant_id, f.client_id, f.expires_at, g.auth_time"
                " FROM oidc_forward_session f JOIN oidc_grant g ON g.id = f.grant_id"
                " WHERE f.hash = ?",
                (digest(token),),
            ).fetchone()
            if row is None or not hmac.compare_digest(str(row[1]), service.client_id):
                return None
            if _past(row[2]):
                conn.execute("DELETE FROM oidc_forward_session WHERE hash = ?", (digest(token),))
                return None
            live = self._live_grant(conn, str(row[0]))
            if live is None:
                return None
            person = live.principal
            subject = b64u(
                hmac.new(
                    self._salt(conn, service.client_id),
                    person.id.encode("utf-8"),
                    hashlib.sha256,
                ).digest()
            )
        return ForwardUser(subject, person.name, int(row[3]), AMR[live.method])
