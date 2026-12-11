"""Who is acting: principals (people and agents) and their bearer tokens.

A principal is a person or an agent. People sign in with passkeys (added in
its own change); agents, scripts and MCP clients use bearer tokens.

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
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mvd.core.storage import Migration, Schema, Store, utc_now

TOKEN_PREFIX = "mvd_"  # noqa: S105 (a prefix, not a secret)
MAX_TOKEN_LENGTH = 200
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
                    revoked_at  TEXT
                ) STRICT""",
            ),
        ),
    ),
)


class Kind(StrEnum):
    PERSON = "person"
    AGENT = "agent"


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    kind: Kind
    active: bool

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

    def issue_token(self, principal_id: str, label: str, days: int | None = None) -> str:
        """A new token for a principal. The token is returned once and never stored."""
        token = new_token()
        self.import_token_hash(principal_id, token_hash(token), label, days)
        return token

    def import_token_hash(
        self, principal_id: str, digest: str, label: str, days: int | None = None
    ) -> str:
        """Store an existing token by its SHA-256 digest (migration from the hub)."""
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise IdentityError("a token digest is 64 lowercase hex characters")
        if not label or len(label) > 100:
            raise IdentityError("a token needs a label of at most 100 characters")
        if days is not None and not 1 <= days <= 3650:
            raise IdentityError("a token lasts between 1 and 3650 days")
        now = datetime.now(UTC)
        expires = (now + timedelta(days=days)).isoformat(timespec="seconds") if days else None
        token_id = "t_" + secrets.token_hex(8)
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO token (id, principal, hash, label, created_at, expires_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (token_id, principal_id, digest, label, utc_now(), expires),
                )
        except sqlite3.IntegrityError:
            raise IdentityError("unknown principal or duplicate token") from None
        return token_id

    def revoke_token(self, token_id: str) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (utc_now(), token_id),
            )

    def authenticate(self, token: str) -> Principal | None:
        """The active principal a token belongs to, or None."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        digest = token_hash(token)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at"
                " FROM token t JOIN principal p ON p.id = t.principal WHERE t.hash = ?",
                (digest,),
            ).fetchone()
        if row is None or not hmac.compare_digest(str(row[4]), digest):
            return None
        expires, revoked = row[5], row[6]
        if revoked is not None:
            return None
        if expires is not None and datetime.fromisoformat(str(expires)) <= datetime.now(UTC):
            return None
        principal = _row(row)
        return principal if principal.active else None
