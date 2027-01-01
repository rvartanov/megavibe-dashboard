"""OAuth for MCP clients (ADR 0003 decisions 9a and 10).

MVD is its own OAuth 2.1 authorization server for its MCP server at ``/mcp``, following
the MCP authorization specification (revision 2026-07-28): protected resource metadata
(RFC 9728), authorization server metadata (RFC 8414), the authorization code grant with
PKCE (S256 only), resource indicators (RFC 8707), the ``iss`` response parameter
(RFC 9207), client ID metadata documents and, for older clients, dynamic client
registration (RFC 7591). Every client is public: there are no client secrets.

When a client asks for access, a signed-in person picks the role the connection gets.
That makes an agent entity and its assignment exactly as connecting with a token does
(:meth:`mvd.core.roles.Roles.connect`), plus an OAuth grant. The client then only ever
holds short-lived access tokens (15 minutes) and a refresh token that rotates at every
use; a refresh token used twice ends the grant. Access tokens work only at
``/mcp``, and at the bare address, which is the same server.
Ending the assignment, disabling the role or the entity, or revoking the grant stops the
connection at its next request.

Tokens carry 256 bits of randomness and are stored as their SHA-256 digest only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import socket
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

from mvd.core import choices, idle
from mvd.core.ends import End
from mvd.core.identity import (
    Identities,
    IdentityError,
    Kind,
    Principal,
    acting_roles,
    key_end,
    live_assignment,
)
from mvd.core.passkeys import https_host
from mvd.core.storage import Migration, Schema, Store, utc_now

ACCESS_PREFIX = "mvda_"
REFRESH_PREFIX = "mvdr_"
GRANT_PREFIX = "og_"
CODE_PREFIX = "mvdc_"
log = logging.getLogger(__name__)

ACCESS_SECONDS = 15 * 60
CODE_SECONDS = 60
REQUEST_SECONDS = 10 * 60
CLIENT_CACHE_SECONDS = 10 * 60
MAX_PENDING_REQUESTS = 100
MAX_PENDING_PER_CLIENT = 10
MAX_UNUSED_CLIENTS = 100
MAX_REDIRECT_URIS = 10
MAX_TOKEN_LENGTH = 200
MAX_STATE_LENGTH = 500
MAX_METADATA_BYTES = 64 * 1024
FETCH_TIMEOUT = 5.0
FAILED_FETCH_SECONDS = 60.0
MAX_FAILED_FETCHES = 1000
MCP_RESOURCE_PATH = "/mcp"
# What every connection gets: MCP, and keys it renews itself. What it may do there is in its role.
MCP_SCOPE = "mcp"
SCOPES = (MCP_SCOPE, "offline_access")
SCOPE_TEXT = re.compile(r"[A-Za-z0-9._:/+-]{1,100}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
CUSTOM_SCHEME = re.compile(r"[a-z][a-z0-9+-]*(\.[a-z0-9+-]+)+")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

SCHEMA = Schema(
    "oauth",
    (
        Migration(
            1,
            "oauth clients, requests, codes, grants and access tokens",
            (
                """CREATE TABLE oauth_client (
                    id            TEXT PRIMARY KEY,
                    kind          TEXT NOT NULL CHECK (kind IN ('metadata', 'registered')),
                    name          TEXT NOT NULL,
                    redirect_uris TEXT NOT NULL,
                    created_at    TEXT NOT NULL,
                    fetched_at    TEXT,
                    used_at       TEXT
                ) STRICT""",
                """CREATE TABLE oauth_request (
                    id           TEXT PRIMARY KEY,
                    client       TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    challenge    TEXT NOT NULL,
                    state        TEXT,
                    resource     TEXT NOT NULL,
                    issuer       TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    expires_at   TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE oauth_grant (
                    id                 TEXT PRIMARY KEY,
                    client             TEXT NOT NULL,
                    principal          TEXT NOT NULL REFERENCES principal(id),
                    assignment         TEXT NOT NULL,
                    resource           TEXT NOT NULL,
                    refresh_hash       TEXT UNIQUE,
                    expires_at         TEXT NOT NULL,
                    created_by         TEXT NOT NULL,
                    created_at         TEXT NOT NULL,
                    revoked_at         TEXT
                ) STRICT""",
                """CREATE TABLE oauth_code (
                    hash         TEXT PRIMARY KEY,
                    grant_id     TEXT NOT NULL REFERENCES oauth_grant(id),
                    client       TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    challenge    TEXT NOT NULL,
                    expires_at   TEXT NOT NULL,
                    used_at      TEXT
                ) STRICT""",
                """CREATE TABLE oauth_old_refresh (
                    hash     TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL REFERENCES oauth_grant(id)
                ) STRICT""",
                """CREATE TABLE oauth_access (
                    hash       TEXT PRIMARY KEY,
                    grant_id   TEXT NOT NULL REFERENCES oauth_grant(id),
                    expires_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX oauth_access_grant ON oauth_access (grant_id)",
            ),
        ),
    ),
)


class OAuthError(Exception):
    """An OAuth request is refused. ``error`` is the RFC 6749 error code."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


class RequestError(Exception):
    """An authorization request that must not be sent back to the client: an unknown
    client or a redirect address it did not register. Shown to the person instead."""


@dataclass(frozen=True)
class Client:
    id: str
    kind: str
    name: str
    redirect_uris: tuple[str, ...]

    @property
    def host(self) -> str:
        """Where the client comes from, for the consent screen: the host of a metadata
        document, otherwise of its first redirect address."""
        source = self.id if self.kind == "metadata" else self.redirect_uris[0]
        host = urlsplit(source).hostname or ""
        return "" if host in LOOPBACK_HOSTS else host


@dataclass(frozen=True)
class PendingRequest:
    id: str
    client: Client
    redirect_uri: str
    challenge: str
    state: str | None
    resource: str
    issuer: str


@dataclass(frozen=True)
class Connection:
    """A client a person connected with their own sign-in: which entity it acts as."""

    id: str
    principal: str
    assignment: str
    client: str
    host: str
    created_by: str
    created_at: str
    expires_at: str | None
    # The client fetched its first tokens (a consent it never came back for stays False).
    used: bool
    # It works now: not past its end, the entity active and its assignment still giving the role.
    live: bool
    # Its end passed; it works again when that is moved (:meth:`OAuth.set_end`).
    ended: bool = False


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int = ACCESS_SECONDS

    def to_json(self) -> dict[str, object]:
        return {
            # Always said (RFC 6749 section 5.1): what a client asked for beside it, such as
            # ``openid``, it did not get.
            "scope": " ".join(SCOPES),
            "access_token": self.access_token,
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "refresh_token": self.refresh_token,
        }


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _later(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="microseconds")


# In a column that is never empty: a sign-in without an end.
NO_END = "9999-12-31T23:59:59.000000+00:00"


def _grant_end(days: int | End) -> str:
    try:
        moment = key_end(days, "bearer")
    except IdentityError as exc:
        raise OAuthError("invalid_request", str(exc), 400) from None
    return NO_END if moment is None else moment.astimezone(UTC).isoformat(timespec="microseconds")


def _past(value: object) -> bool:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return True
    return when.tzinfo is None or when <= datetime.now(UTC)


def pkce_matches(verifier: str, challenge: str) -> bool:
    """RFC 7636 S256: the challenge is the unpadded base64url SHA-256 of the verifier."""
    if not VERIFIER.fullmatch(verifier):
        return False
    made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return hmac.compare_digest(made.rstrip(b"=").decode("ascii"), challenge)


def _plain(uri: str) -> bool:
    """No character that browsers and parsers read differently: backslash, whitespace,
    control characters, user info."""
    return not any(c == "\\" or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in uri)


def valid_redirect_uri(uri: str) -> bool:
    """https anywhere, http only on this computer (RFC 8252), or an app's own
    reverse-domain scheme; never a fragment, user info or a wildcard."""
    if not _plain(uri) or len(uri) > 2000:
        return False
    try:
        parts = urlsplit(uri)
        _ = parts.port
    except ValueError:
        return False
    if parts.fragment or "@" in parts.netloc or "*" in uri:
        return False
    if parts.scheme == "https":
        return bool(parts.hostname)
    if parts.scheme == "http":
        return parts.hostname in LOOPBACK_HOSTS
    return bool(CUSTOM_SCHEME.fullmatch(parts.scheme))


def match_redirect(registered: Sequence[str], given: str) -> str | None:
    """The redirect address to use: ``given`` when it is registered exactly. For a
    loopback address the port may differ (RFC 8252 section 7.3: native apps pick a free
    port at run time); the address is then rebuilt from the registered one and the port,
    so nothing else of ``given`` ever reaches the browser."""
    if given in registered:
        return given
    if not valid_redirect_uri(given):
        return None
    try:
        asked = urlsplit(given)
        port = asked.port
        if asked.scheme != "http" or asked.hostname not in LOOPBACK_HOSTS or port is None:
            return None
        for uri in registered:
            known = urlsplit(uri)
            if (
                known.scheme == "http"
                and known.hostname == asked.hostname
                and known.path == asked.path
                and known.query == asked.query
            ):
                host = f"[{known.hostname}]" if ":" in str(known.hostname) else known.hostname
                query = f"?{known.query}" if known.query else ""
                return f"http://{host}:{port}{known.path}{query}"
    except ValueError:
        return None
    return None


def redirect_matches(registered: Sequence[str], given: str) -> bool:
    return match_redirect(registered, given) is not None


def with_query(uri: str, params: dict[str, str]) -> str:
    """``uri`` with ``params`` added to its query, keeping what it already has."""
    joiner = "&" if urlsplit(uri).query else "?"
    return uri + joiner + urlencode(params)


def canonical_resource(issuer: str) -> str:
    return issuer + MCP_RESOURCE_PATH


def resource_matches(issuer: str, resource: str) -> bool:
    """The MCP server's canonical address, or the bare address, where it answers too; scheme and
    host compare without case, the default port may be written out, and a trailing slash is
    accepted, as the MCP specification asks."""
    try:
        want, got = urlsplit(canonical_resource(issuer)), urlsplit(resource)
    except ValueError:
        return False
    return (
        not got.query
        and not got.fragment
        and got.scheme.lower() == want.scheme
        and https_host(got.netloc) == want.netloc
        and got.path.rstrip("/") in ("", want.path)
    )


Fetcher = Callable[[str], bytes]


NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        # Addresses that lead to IPv4 inside them are judged by that IPv4 address,
        # or refused when they cannot be.
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped.is_global
        if ip.sixtofour is not None or ip.teredo is not None:
            return False
        if ip in NAT64 or ip in NAT64_LOCAL:
            return False
    return ip.is_global


def public_address(host: str) -> str | None:
    """One address of ``host`` when every address it resolves to is public; None otherwise
    (no SSRF into this network). The fetch then connects to exactly this address."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = sorted({str(info[4][0]) for info in infos})
    except (OSError, ValueError):
        return None
    if not addresses or not all(_public(a) for a in addresses):
        return None
    return addresses[0]


def fetch_metadata(url: str) -> bytes:
    """GET a client ID metadata document: https on port 443 to a public address only, the
    connection pinned to the address that was checked (no DNS rebinding), no redirects, no
    proxy from the environment, one deadline for the whole fetch and a size cap."""
    import httpx

    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme != "https" or not host or parts.port not in (None, 443) or parts.username:
        raise OAuthError("invalid_client", "the client id is not a usable https address")
    address = public_address(host)
    if address is None:
        raise OAuthError("invalid_client", "the client id does not point to a public address")
    pinned = f"[{address}]" if ":" in address else address
    target = parts._replace(netloc=pinned).geturl()
    deadline = time.monotonic() + FETCH_TIMEOUT
    with (
        httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=False, trust_env=False) as http,
        http.stream(
            "GET",
            target,
            headers={"Accept": "application/json", "Host": host},
            extensions={"sni_hostname": host},
        ) as answer,
    ):
        if answer.status_code != 200:
            raise OAuthError("invalid_client", "the client metadata document is not available")
        body = b""
        for chunk in answer.iter_bytes():
            body += chunk
            if len(body) > MAX_METADATA_BYTES:
                raise OAuthError("invalid_client", "the client metadata document is too large")
            if time.monotonic() > deadline:
                raise OAuthError("invalid_client", "the client metadata document is too slow")
        return body


def metadata_client_id(client_id: str) -> bool:
    """A client id that is an https address with a path names a metadata document."""
    try:
        parts = urlsplit(client_id)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.path not in ("", "/")
        and not parts.fragment
        and "@" not in parts.netloc
        and len(client_id) <= 2000
    )


def _client_fields(document: object, *, client_id: str | None) -> tuple[str, tuple[str, ...]]:
    """``(name, redirect_uris)`` from client metadata, checked."""
    if not isinstance(document, dict):
        raise OAuthError("invalid_client_metadata", "the client metadata is not a JSON object")
    if client_id is not None and document.get("client_id") != client_id:
        raise OAuthError("invalid_client", "the metadata document names another client id")
    uris = document.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not uris
        or len(uris) > MAX_REDIRECT_URIS
        or not all(isinstance(u, str) and valid_redirect_uri(u) for u in uris)
    ):
        raise OAuthError("invalid_redirect_uri", "the client's redirect addresses are not usable")
    method = document.get("token_endpoint_auth_method", "none")
    # A metadata document serves many servers: it names the method it likes best, and may list
    # the others it can do. MVD offers only "none", so that is the one such a client uses here.
    others = document.get("token_endpoint_auth_methods_supported")
    listed = client_id is not None and isinstance(others, list) and "none" in others
    if method != "none" and not listed:
        raise OAuthError("invalid_client_metadata", "only public clients (no secret) are served")
    grants = document.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or "authorization_code" not in grants:
        raise OAuthError("invalid_client_metadata", "the client must use the authorization code")
    if not set(document.get("response_types", ["code"])) <= {"code"}:
        raise OAuthError("invalid_client_metadata", "only the code response type is served")
    name = document.get("client_name")
    text = name.strip()[:100] if isinstance(name, str) and name.strip() else ""
    return text or "MCP client", tuple(uris)


class OAuth:
    """Clients, pending requests, codes, grants and access tokens in one store."""

    def __init__(
        self, store: Store, identities: Identities, fetch: Fetcher = fetch_metadata
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the oauth schema")
        self._store = store
        self._identities = identities
        self._fetch = fetch
        # Metadata addresses that failed lately, so the endpoint cannot be used to send
        # GET after GET to any address: url -> monotonic time until which it is refused.
        self._failed: dict[str, float] = {}

    # -- clients ------------------------------------------------------------------

    def register(self, document: object) -> Client:
        """Dynamic client registration (RFC 7591), for clients without a metadata document."""
        name, uris = _client_fields(document, client_id=None)
        client = Client("mvdcl_" + secrets.token_urlsafe(16), "registered", name, uris)
        with self._store.transaction() as conn:
            self._evict_unused(conn)
            conn.execute(
                "INSERT INTO oauth_client (id, kind, name, redirect_uris, created_at)"
                " VALUES (?, 'registered', ?, ?, ?)",
                (client.id, name, json.dumps(list(uris)), utc_now()),
            )
        return client

    def client(self, client_id: str) -> Client | None:
        """A registered client, or the client a metadata document describes (fetched at
        most every few minutes). None for an unknown or unusable client."""
        if not client_id or len(client_id) > 2000:
            return None
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, kind, name, redirect_uris, fetched_at FROM oauth_client WHERE id = ?",
                (client_id,),
            ).fetchone()
        fresh = row is not None and (
            row[1] == "registered"
            or (
                row[4] is not None
                and datetime.fromisoformat(str(row[4]))
                > datetime.now(UTC) - timedelta(seconds=CLIENT_CACHE_SECONDS)
            )
        )
        if row is not None and fresh:
            return Client(str(row[0]), str(row[1]), str(row[2]), tuple(json.loads(str(row[3]))))
        if not metadata_client_id(client_id):
            return None
        now = time.monotonic()
        if self._failed.get(client_id, 0.0) > now:
            return None
        try:
            document = json.loads(self._fetch(client_id))
            name, uris = _client_fields(document, client_id=client_id)
        except Exception as exc:  # noqa: BLE001 (a bad document or any transport failure)
            # The reason is for who runs MVD: outside it stays "unknown client".
            reason = exc.description if isinstance(exc, OAuthError) else type(exc).__name__
            log.warning("OAuth client %r is not used: %s", client_id[:200], reason)
            if len(self._failed) >= MAX_FAILED_FETCHES:
                self._failed = {k: v for k, v in self._failed.items() if v > now}
            if len(self._failed) < MAX_FAILED_FETCHES:
                self._failed[client_id] = now + FAILED_FETCH_SECONDS
            return None
        with self._store.transaction() as conn:
            self._evict_unused(conn)
            conn.execute(
                "INSERT INTO oauth_client (id, kind, name, redirect_uris, created_at, fetched_at)"
                " VALUES (?, 'metadata', ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET"
                " name = excluded.name, redirect_uris = excluded.redirect_uris,"
                " fetched_at = excluded.fetched_at",
                (client_id, name, json.dumps(list(uris)), utc_now(), utc_now()),
            )
        return Client(client_id, "metadata", name, uris)

    @staticmethod
    def _evict_unused(conn: sqlite3.Connection) -> None:
        """Keep at most MAX_UNUSED_CLIENTS clients that never got a grant, oldest go first,
        so registering cannot fill the store."""
        conn.execute(
            "DELETE FROM oauth_client WHERE id IN (SELECT id FROM oauth_client"
            " WHERE used_at IS NULL AND id NOT IN (SELECT client FROM oauth_request"
            " WHERE expires_at > ?) ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
            (utc_now(), MAX_UNUSED_CLIENTS - 1),
        )

    # -- the authorization request -------------------------------------------------

    def start(
        self,
        *,
        issuer: str,
        response_type: str | None,
        client_id: str | None,
        redirect_uri: str | None,
        code_challenge: str | None,
        code_challenge_method: str | None,
        state: str | None,
        resource: str | None,
        scope: str | None = None,
    ) -> PendingRequest:
        """Check an authorization request and keep it for the person's decision.

        ``scope`` never decides anything: the person picks what the connection may do.
        What is asked and not given is logged, because a client can stop over it.

        Raises :class:`RequestError` when the client or redirect address is not
        trustworthy (shown to the person, never redirected), and :class:`OAuthError`
        for every other problem (sent back to the client's redirect address).
        """
        client = self.client(client_id or "")
        if client is None:
            raise RequestError("unknown client")
        if redirect_uri is None and len(client.redirect_uris) == 1:
            redirect_uri = client.redirect_uris[0]
        matched = (
            None if redirect_uri is None else match_redirect(client.redirect_uris, redirect_uri)
        )
        if matched is None:
            raise RequestError("the redirect address is not one the client registered")
        redirect_uri = matched
        if state is not None and len(state) > MAX_STATE_LENGTH:
            raise OAuthError("invalid_request", "the state is too long")
        if response_type != "code":
            raise OAuthError("unsupported_response_type", "only the code response type is served")
        if code_challenge_method != "S256" or not CHALLENGE.fullmatch(code_challenge or ""):
            raise OAuthError("invalid_request", "PKCE with S256 is required")
        if resource is not None and not resource_matches(issuer, resource):
            raise OAuthError("invalid_target", "tokens are only issued for this MCP server")
        pending = PendingRequest(
            "oar_" + secrets.token_hex(12),
            client,
            redirect_uri,
            str(code_challenge),
            state,
            canonical_resource(issuer),
            issuer,
        )
        asked = [s for s in (scope or "").split() if s not in SCOPES]
        if asked:
            shown = " ".join(s if SCOPE_TEXT.fullmatch(s) else "?" for s in asked[:10])
            log.warning("OAuth client %r asks for scopes it does not get: %s", client.host, shown)
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM oauth_request WHERE expires_at <= ?", (utc_now(),))
            conn.execute(
                "DELETE FROM oauth_request WHERE id IN (SELECT id FROM oauth_request"
                " WHERE client = ? ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (client.id, MAX_PENDING_PER_CLIENT - 1),
            )
            conn.execute(
                "DELETE FROM oauth_request WHERE id IN (SELECT id FROM oauth_request"
                " ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (MAX_PENDING_REQUESTS - 1,),
            )
            conn.execute(
                "INSERT INTO oauth_request (id, client, redirect_uri, challenge, state,"
                " resource, issuer, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pending.id,
                    client.id,
                    redirect_uri,
                    pending.challenge,
                    state,
                    pending.resource,
                    issuer,
                    utc_now(),
                    _later(REQUEST_SECONDS),
                ),
            )
        return pending

    def pending(self, request_id: str) -> PendingRequest | None:
        """A request that still waits for a decision."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT r.id, r.redirect_uri, r.challenge, r.state, r.resource, r.issuer,"
                " r.expires_at, c.id, c.kind, c.name, c.redirect_uris FROM oauth_request r"
                " JOIN oauth_client c ON c.id = r.client WHERE r.id = ?",
                (request_id,),
            ).fetchone()
        if row is None or _past(row[6]):
            return None
        client = Client(str(row[7]), str(row[8]), str(row[9]), tuple(json.loads(str(row[10]))))
        state = str(row[3]) if row[3] is not None else None
        return PendingRequest(
            str(row[0]), client, str(row[1]), str(row[2]), state, str(row[4]), str(row[5])
        )

    def _take(self, conn: sqlite3.Connection, request_id: str) -> PendingRequest:
        found = self.pending(request_id)
        if found is None:
            raise OAuthError("invalid_request", "the request is unknown or has expired", 404)
        conn.execute("DELETE FROM oauth_request WHERE id = ?", (request_id,))
        return found

    def deny(self, request_id: str) -> str:
        """The person said no: the address to send the browser back to."""
        with self._store.unit() as conn:
            found = self._take(conn, request_id)
        params = {"error": "access_denied", "iss": found.issuer}
        if found.state is not None:
            params["state"] = found.state
        return with_query(found.redirect_uri, params)

    def approve(
        self,
        request_id: str,
        *,
        entity: Principal,
        assignment: str,
        days: int | End,
        by: Principal,
        replace: bool = False,
    ) -> str:
        """Record the grant for a connected entity and give the client a one-time code. With
        ``replace`` every sign-in of an app this entity had stops now (ADR 0028 decision 8).

        Runs in the caller's store unit, together with making the entity and its
        assignment; an empty ``assignment`` is one without a role. Returns the
        address to send the browser back to.
        """
        code = CODE_PREFIX + secrets.token_urlsafe(32)
        grant_id = GRANT_PREFIX + secrets.token_hex(12)
        with self._store.unit() as conn:
            found = self._take(conn, request_id)
            before = None
            if replace:
                for (old,) in conn.execute(
                    "SELECT id FROM oauth_grant WHERE principal = ? AND revoked_at IS NULL"
                    " ORDER BY created_at DESC, id",
                    (entity.id,),
                ).fetchall():
                    before = before or str(old)
                    self._revoke_grant(conn, str(old))
                if before is None:
                    # The last one ended already: what it saw still holds for the next.
                    last = conn.execute(
                        "SELECT id FROM oauth_grant WHERE principal = ?"
                        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                        (entity.id,),
                    ).fetchone()
                    before = str(last[0]) if last is not None else None
            conn.execute(
                "INSERT INTO oauth_grant (id, client, principal, assignment, resource,"
                " expires_at, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant_id,
                    found.client.id,
                    entity.id,
                    assignment,
                    found.resource,
                    _grant_end(days),
                    by.actor,
                    utc_now(),
                ),
            )
            if before is not None:
                # It takes the place of that one, so it sees what that one saw.
                choices.hand_on(conn, before, grant_id)
            if isinstance(days, End) and days.unused_days is not None:
                self._stops_unused(conn, grant_id, entity.id, _grant_end(days), days.unused_days)
            conn.execute(
                "INSERT INTO oauth_code (hash, grant_id, client, redirect_uri, challenge,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    digest(code),
                    grant_id,
                    found.client.id,
                    found.redirect_uri,
                    found.challenge,
                    _later(CODE_SECONDS),
                ),
            )
            conn.execute(
                "UPDATE oauth_client SET used_at = ? WHERE id = ?", (utc_now(), found.client.id)
            )
        params = {"code": code, "iss": found.issuer}
        if found.state is not None:
            params["state"] = found.state
        return with_query(found.redirect_uri, params)

    # -- the token endpoint --------------------------------------------------------

    def exchange_code(
        self,
        *,
        client_id: str,
        code: str,
        redirect_uri: str | None,
        verifier: str,
        resource: str | None,
        issuer: str,
    ) -> Tokens:
        if len(code) > MAX_TOKEN_LENGTH or not code.startswith(CODE_PREFIX):
            raise OAuthError("invalid_grant", "the code is not valid")
        if resource is not None and not resource_matches(issuer, resource):
            raise OAuthError("invalid_target", "tokens are only issued for this MCP server")
        failure = OAuthError("invalid_grant", "the code is not valid")
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT grant_id, client, redirect_uri, challenge, expires_at, used_at"
                " FROM oauth_code WHERE hash = ?",
                (digest(code),),
            ).fetchone()
            if row is None:
                raise OAuthError("invalid_grant", "the code is not valid")
            grant_id = str(row[0])
            if row[5] is not None:
                # A code used twice was stolen or replayed: end what it gave (OAuth 2.1 4.1.3).
                # Committed before the refusal, so the revocation stays.
                self._revoke_grant(conn, grant_id)
                failure = OAuthError("invalid_grant", "the code was already used")
            else:
                # Spent now, whatever follows: a code is tried once.
                conn.execute(
                    "UPDATE oauth_code SET used_at = ? WHERE hash = ?", (utc_now(), digest(code))
                )
                if (
                    _past(row[4])
                    or not hmac.compare_digest(str(row[1]), client_id)
                    or (redirect_uri is not None and redirect_uri != str(row[2]))
                    or not pkce_matches(verifier, str(row[3]))
                ):
                    pass
                elif self._live_grant(conn, grant_id, canonical_resource(issuer)) is None:
                    failure = OAuthError("invalid_grant", "the connection has ended")
                else:
                    return self._issue(conn, grant_id)
        raise failure

    def refresh(
        self, *, client_id: str, refresh_token: str, resource: str | None, issuer: str
    ) -> Tokens:
        if len(refresh_token) > MAX_TOKEN_LENGTH or not refresh_token.startswith(REFRESH_PREFIX):
            raise OAuthError("invalid_grant", "the refresh token is not valid")
        if resource is not None and not resource_matches(issuer, resource):
            raise OAuthError("invalid_target", "tokens are only issued for this MCP server")
        hashed = digest(refresh_token)
        failure = OAuthError("invalid_grant", "the refresh token is not valid")
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT id, client FROM oauth_grant WHERE refresh_hash = ?", (hashed,)
            ).fetchone()
            if row is None:
                old = conn.execute(
                    "SELECT grant_id FROM oauth_old_refresh WHERE hash = ?", (hashed,)
                ).fetchone()
                if old is not None:
                    # A rotated refresh token came back: someone else holds a copy. The
                    # revocation commits before the refusal.
                    self._revoke_grant(conn, str(old[0]))
            elif not hmac.compare_digest(str(row[1]), client_id):
                pass
            elif self._live_grant(conn, str(row[0]), canonical_resource(issuer)) is None:
                failure = OAuthError("invalid_grant", "the connection has ended")
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO oauth_old_refresh (hash, grant_id) VALUES (?, ?)",
                    (hashed, str(row[0])),
                )
                return self._issue(conn, str(row[0]))
        raise failure

    def _issue(self, conn: sqlite3.Connection, grant_id: str) -> Tokens:
        access = ACCESS_PREFIX + secrets.token_urlsafe(32)
        refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
        conn.execute("DELETE FROM oauth_access WHERE expires_at <= ?", (utc_now(),))
        conn.execute(
            "DELETE FROM oauth_code WHERE expires_at <= ?",
            ((datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="microseconds"),),
        )
        conn.execute(
            "INSERT INTO oauth_access (hash, grant_id, expires_at) VALUES (?, ?, ?)",
            (digest(access), grant_id, _later(ACCESS_SECONDS)),
        )
        conn.execute(
            "UPDATE oauth_grant SET refresh_hash = ? WHERE id = ?", (digest(refresh), grant_id)
        )
        return Tokens(access, refresh)

    @staticmethod
    def _revoke_grant(conn: sqlite3.Connection, grant_id: str) -> None:
        conn.execute(
            "UPDATE oauth_grant SET revoked_at = COALESCE(revoked_at, ?), refresh_hash = NULL"
            " WHERE id = ?",
            (utc_now(), grant_id),
        )
        conn.execute("DELETE FROM oauth_access WHERE grant_id = ?", (grant_id,))
        conn.execute("DELETE FROM oauth_old_refresh WHERE grant_id = ?", (grant_id,))
        # The role and the rights belong to who used it, not to the way in (ADR 0028 decision 8):
        # they stay, and do nothing without a way in.

    def set_end(self, connection_id: str, end: End) -> str | None:
        """Let a connection end at another moment, also one that ended. Never one that was
        disconnected."""
        until = _grant_end(end)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT principal FROM oauth_grant WHERE id = ? AND revoked_at IS NULL",
                (connection_id,),
            ).fetchone()
            if row is None:
                raise OAuthError("invalid_request", "no open connection", 404)
            return self._stops_unused(conn, connection_id, str(row[0]), until, end.unused_days)

    @staticmethod
    def _stops_unused(
        conn: sqlite3.Connection, grant_id: str, who: str, last: str, days: int | None
    ) -> str | None:
        """Store how long a connection lasts and whether it stops without use; the end it has
        now."""
        if days is not None and idle.stays(conn, who):
            raise OAuthError("invalid_request", idle.STAYS)
        until = idle.keep(conn, "app", grant_id, who, None if last == NO_END else last, days)
        conn.execute(
            "UPDATE oauth_grant SET expires_at = ? WHERE id = ?", (until or NO_END, grant_id)
        )
        return until

    def connections(
        self, principal_id: str | None = None, *, ended: bool = False
    ) -> list[Connection]:
        """The connections that were not disconnected, newest first; ``ended``: also those past
        their end. Never a token or its digest."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT g.id, g.principal, g.assignment, g.client, g.created_by, g.created_at,"
                " g.expires_at, g.refresh_hash IS NOT NULL, p.active, c.kind, c.name,"
                " c.redirect_uris FROM oauth_grant g JOIN principal p ON p.id = g.principal"
                " LEFT JOIN oauth_client c ON c.id = g.client"
                " WHERE g.revoked_at IS NULL AND (? OR g.expires_at > ?)"
                " AND (? IS NULL OR g.principal = ?) ORDER BY g.created_at DESC, g.id",
                (ended, utc_now(), principal_id, principal_id),
            ).fetchall()
            found = []
            for r in rows:
                client = None
                if r[9] is not None:
                    uris = tuple(str(u) for u in json.loads(str(r[11])))
                    client = Client(str(r[3]), str(r[9]), str(r[10]), uris)
                past = _past(r[6])
                live = (bool(r[8]) and not past) and (
                    not r[2] or live_assignment(conn, str(r[2]), str(r[1])) is not None
                )
                found.append(
                    Connection(
                        id=str(r[0]),
                        principal=str(r[1]),
                        assignment=str(r[2]),
                        client=client.name if client else "",
                        host=client.host if client else "",
                        created_by=str(r[4]),
                        created_at=str(r[5]),
                        expires_at=None if str(r[6]) == NO_END else str(r[6]),
                        used=bool(r[7]),
                        live=live,
                        ended=past,
                    )
                )
        return found

    def connection_owner(self, connection_id: str) -> str | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT principal FROM oauth_grant WHERE id = ?", (connection_id,)
            ).fetchone()
        return str(row[0]) if row else None

    def end_connection(self, connection_id: str) -> bool:
        """End a connection now: its access and refresh tokens and a code not used yet (as when
        the client ends it itself). Its role stays with who used it."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT 1 FROM oauth_grant WHERE id = ? AND revoked_at IS NULL", (connection_id,)
            ).fetchone()
            if row is None:
                return False
            self._revoke_grant(conn, connection_id)
        return True

    def principals_of(self, client_id: str) -> set[str]:
        """Everyone this app ever signed in as."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT DISTINCT principal FROM oauth_grant WHERE client = ?", (client_id,)
            ).fetchall()
        return {str(r[0]) for r in rows}

    def working_grants(self) -> list[tuple[str, Principal]]:
        """``(id, principal)`` of every connection of an app that stands now."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, resource FROM oauth_grant WHERE revoked_at IS NULL"
                " ORDER BY created_at, id"
            ).fetchall()
            return [
                (str(row[0]), who)
                for row in rows
                if (who := self._live_grant(conn, str(row[0]), str(row[1]))) is not None
            ]

    def _live_grant(
        self, conn: sqlite3.Connection, grant_id: str, resource: str
    ) -> Principal | None:
        """The entity acting as its role through a grant, unless the grant is revoked or
        past its end, the entity is blocked, the assignment no longer gives the role, or the
        grant was made for another MCP server address (its audience, RFC 8707)."""
        row = conn.execute(
            "SELECT g.principal, g.assignment, g.expires_at, g.revoked_at, g.resource"
            " FROM oauth_grant g WHERE g.id = ?",
            (grant_id,),
        ).fetchone()
        if row is None or row[3] is not None or _past(row[2]):
            return None
        if not hmac.compare_digest(str(row[4]), resource):
            return None
        found = conn.execute(
            "SELECT id, name, kind, active FROM principal WHERE id = ?", (str(row[0]),)
        ).fetchone()
        if found is None or not found[3]:
            return None
        principal = Principal(
            str(found[0]),
            str(found[1]),
            Kind(str(found[2])),
            True,
            token=grant_id,
            chosen=choices.narrowed(conn, grant_id),
        )
        if not row[1]:  # connected without a role: it acts as itself
            return principal
        role = live_assignment(conn, str(row[1]), principal.id)
        if role is None:
            return None
        return replace(
            principal,
            assignment=str(row[1]),
            role=role[1],
            roles=acting_roles(conn, principal, role[1]),
            adds=True,
        )

    def grant_revoked(self, grant_id: str) -> bool:
        """Whether a connection was ended (or is gone). One that only ran out was not."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT revoked_at FROM oauth_grant WHERE id = ?", (grant_id,)
            ).fetchone()
        return row is None or row[0] is not None

    def revoke(self, token: str) -> None:
        """RFC 7009: a refresh token ends its grant, an access token only itself. An
        unknown token is not an error."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return
        hashed = digest(token)
        with self._store.unit() as conn:
            if token.startswith(REFRESH_PREFIX):
                row = conn.execute(
                    "SELECT id FROM oauth_grant WHERE refresh_hash = ?", (hashed,)
                ).fetchone()
                if row is not None:
                    self._revoke_grant(conn, str(row[0]))
            else:
                conn.execute("DELETE FROM oauth_access WHERE hash = ?", (hashed,))

    # -- the resource server -------------------------------------------------------

    @staticmethod
    def is_access_token(token: str) -> bool:
        return token.startswith(ACCESS_PREFIX)

    def authenticate(self, token: str, *, issuer: str | None) -> Principal | None:
        """The entity, acting as its role, for a live access token presented at the MCP
        server of ``issuer``; None otherwise, and always None without an issuer."""
        found = self.lookup(token, issuer=issuer)
        return found[1] if found else None

    def lookup(self, token: str, *, issuer: str | None) -> tuple[str, Principal] | None:
        """``(access_hash, principal)`` for a live access token at the MCP server of
        ``issuer``, or None. The hash names this one access token for a later recheck."""
        if issuer is None:
            return None
        if not self.is_access_token(token) or len(token) > MAX_TOKEN_LENGTH:
            return None
        hashed = digest(token)
        found = self.access_principal(hashed, issuer=issuer)
        return (hashed, found) if found is not None else None

    def access_principal(self, hashed: str, *, issuer: str) -> Principal | None:
        """The entity acting as its role through the access token with this hash, while that
        token is unexpired and unrevoked and its grant still stands; None otherwise."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT grant_id, expires_at, hash FROM oauth_access WHERE hash = ?",
                (hashed,),
            ).fetchone()
            if row is None or not hmac.compare_digest(str(row[2]), hashed) or _past(row[1]):
                return None
            return self._live_grant(conn, str(row[0]), canonical_resource(issuer))
