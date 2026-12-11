"""Who is acting: principals (people and agents) and their bearer tokens.

A principal is a person or an agent. People sign in with passkeys or a token and
then use a browser session (``sessions``, ``passkeys``); agents, scripts and MCP
clients use bearer tokens.

Tokens carry 256 bits of randomness, so a plain SHA-256 digest is enough to
store them: there is nothing to brute-force. The digest is the same one the
hub stores, so a hub token imported as its digest keeps working unchanged
(ADR 0001, transparent migration). New tokens get the ``mvd_`` prefix so a
leaked one is easy to find with secret scanners; verification does not
depend on the prefix.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mvd.core.storage import Migration, Schema, Store, utc_now

TOKEN_PREFIX = "mvd_"  # noqa: S105 (a prefix, not a secret)
MAX_TOKEN_LENGTH = 200
DEFAULT_TOKEN_DAYS = 90
MAX_TOKEN_DAYS = 3650
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")

SCHEMA = Schema(
    "identity",
    (
        Migration(
            1,
            "principals and tokens",
            (
                """CREATE TABLE principal (
                    id         TEXT PRIMARY KEY,
                    name       TEXT NOT NULL UNIQUE,
                    kind       TEXT NOT NULL CHECK (kind IN ('person', 'agent')),
                    active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    created_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE token (
                    id          TEXT PRIMARY KEY,
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    hash        TEXT NOT NULL UNIQUE,
                    label       TEXT NOT NULL,
                    created_at  TEXT NOT NULL,
                    expires_at  TEXT,
                    revoked_at  TEXT,
                    patterns    TEXT,
                    scope       TEXT
                ) STRICT""",
            ),
        ),
    ),
)


class Kind(StrEnum):
    PERSON = "person"
    AGENT = "agent"


@dataclass(frozen=True)
class Restriction:
    """What one token may do, within its principal's rights: action patterns
    and an optional scope. A token without a restriction acts as its principal."""

    patterns: tuple[str, ...]
    scope: str | None = None


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    kind: Kind
    active: bool
    # Set when the principal acts through a restricted token.
    restriction: Restriction | None = None

    @property
    def actor(self) -> str:
        """How the principal is named in the audit log."""
        return f"{self.kind.value}:{self.name}"


class IdentityError(ValueError):
    """A name or token request is not acceptable."""


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row(row: sqlite3.Row | tuple[object, ...]) -> Principal:
    return Principal(str(row[0]), str(row[1]), Kind(str(row[2])), bool(row[3]))


class Identities:
    """Principals and tokens in one store."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the identity schema")
        self._store = store

    def add(self, name: str, kind: Kind) -> Principal:
        if not NAME.fullmatch(name):
            raise IdentityError(f"invalid name: {name!r}")
        principal = Principal("p_" + secrets.token_hex(8), name, kind, True)
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO principal (id, name, kind, created_at) VALUES (?, ?, ?, ?)",
                    (principal.id, name, kind.value, utc_now()),
                )
        except sqlite3.IntegrityError:
            raise IdentityError(f"name already in use: {name!r}") from None
        return principal

    def get(self, principal_id: str) -> Principal | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE id = ?", (principal_id,)
            ).fetchone()
        return _row(row) if row else None

    def by_name(self, name: str) -> Principal | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE name = ?", (name,)
            ).fetchone()
        return _row(row) if row else None

    def all(self) -> list[Principal]:
        with self._store.reading() as conn:
            rows = conn.execute("SELECT id, name, kind, active FROM principal ORDER BY name")
            return [_row(r) for r in rows]

    def set_active(self, principal_id: str, active: bool) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE principal SET active = ? WHERE id = ?", (int(active), principal_id)
            )

    # -- tokens -----------------------------------------------------------

    def issue_token(
        self,
        principal_id: str,
        label: str,
        days: int = DEFAULT_TOKEN_DAYS,
        restriction: Restriction | None = None,
    ) -> tuple[str, str]:
        """A new token for an active principal: ``(token_id, token)``.

        The token is returned once and never stored. Tokens always expire.
        """
        if not 1 <= days <= MAX_TOKEN_DAYS:
            raise IdentityError(f"a token lasts between 1 and {MAX_TOKEN_DAYS} days")
        principal = self.get(principal_id)
        if principal is None or not principal.active:
            raise IdentityError("tokens are only issued to active principals")
        token = new_token()
        expires = datetime.now(UTC) + timedelta(days=days)
        token_id = self.import_token_hash(
            principal_id, token_hash(token), label, expires, restriction=restriction
        )
        return token_id, token

    def import_token_hash(
        self,
        principal_id: str,
        digest: str,
        label: str,
        expires_at: datetime | None,
        revoked_at: datetime | None = None,
        restriction: Restriction | None = None,
    ) -> str:
        """Store a token by its SHA-256 digest, keeping its expiry and revocation.

        Used by migrations (the hub stores the same digest), so an imported token
        keeps exactly the life and reach it had: its expiry, revocation and, with
        ``restriction``, the actions and scope it was limited to. Times must
        carry a time zone.
        """
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise IdentityError("a token digest is 64 lowercase hex characters")
        if not label or len(label) > 100:
            raise IdentityError("a token needs a label of at most 100 characters")
        for value in (expires_at, revoked_at):
            if value is not None and value.tzinfo is None:
                raise IdentityError("token times need a time zone")

        def iso(value: datetime | None) -> str | None:
            return value.astimezone(UTC).isoformat(timespec="seconds") if value else None

        token_id = "t_" + secrets.token_hex(8)
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO token (id, principal, hash, label, created_at, expires_at,"
                    " revoked_at, patterns, scope) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        token_id,
                        principal_id,
                        digest,
                        label,
                        utc_now(),
                        iso(expires_at),
                        iso(revoked_at),
                        json.dumps(list(restriction.patterns)) if restriction else None,
                        restriction.scope if restriction else None,
                    ),
                )
        except sqlite3.IntegrityError:
            raise IdentityError("unknown principal or duplicate token") from None
        return token_id

    def tokens(self, principal_id: str) -> list[dict[str, str | None]]:
        """The tokens of a principal, without their digests."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, label, created_at, expires_at, revoked_at FROM token"
                " WHERE principal = ? ORDER BY created_at",
                (principal_id,),
            ).fetchall()
        keys = ("id", "label", "created_at", "expires_at", "revoked_at")
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def token_owner(self, token_id: str) -> str | None:
        with self._store.reading() as conn:
            row = conn.execute("SELECT principal FROM token WHERE id = ?", (token_id,)).fetchone()
        return str(row[0]) if row else None

    def revoke_token(self, token_id: str) -> bool:
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (utc_now(), token_id),
            ).rowcount
        return changed > 0

    def authenticate(self, token: str) -> Principal | None:
        """The active principal a token belongs to, or None."""
        found = self.lookup(token)
        return found[1] if found else None

    def lookup(self, token: str) -> tuple[str, Principal] | None:
        """``(token_id, principal)`` for a valid token of an active principal, or None."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        digest = token_hash(token)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope"
                " FROM token t JOIN principal p ON p.id = t.principal WHERE t.hash = ?",
                (digest,),
            ).fetchone()
        if row is None or not hmac.compare_digest(str(row[4]), digest):
            return None
        return _live(row, str(row[7]))

    def token_principal(self, token_id: str) -> tuple[Principal, datetime | None] | None:
        """The active principal of a token that is still valid, with the token's expiry.

        Browser sessions are bound to a token row and last no longer than it.
        """
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope"
                " FROM token t JOIN principal p ON p.id = t.principal WHERE t.id = ?",
                (token_id,),
            ).fetchone()
        live = None if row is None else _live(row, token_id)
        if live is None:
            return None
        expires = datetime.fromisoformat(str(row[5])) if row[5] is not None else None
        return live[1], expires


def _live(row: sqlite3.Row | tuple[object, ...], token_id: str) -> tuple[str, Principal] | None:
    """The token and principal of a joined row, unless revoked, expired or blocked."""
    expires, revoked = row[5], row[6]
    if revoked is not None:
        return None
    if expires is not None:
        try:
            when = datetime.fromisoformat(str(expires))
        except ValueError:
            return None
        # A time without a zone cannot be compared safely: treat it as expired.
        if when.tzinfo is None or when <= datetime.now(UTC):
            return None
    principal = _row(row)
    if not principal.active:
        return None
    if row[8] is not None:
        patterns = tuple(str(p) for p in json.loads(str(row[8])))
        scope = str(row[9]) if row[9] is not None else None
        principal = replace(principal, restriction=Restriction(patterns, scope))
    return (token_id, principal)
