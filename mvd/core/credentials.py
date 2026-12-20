"""Sign-in with a password and a second step (ADR 0010).

- A person may set a password; only its Argon2id hash is stored. A password never signs in
  alone: after a correct one the person gets a short ticket (an ``HttpOnly`` cookie, five
  minutes, five tries) and finishes with a second step. This module offers the authenticator
  code (TOTP, RFC 6238: SHA-1, 6 digits, 30 seconds, one step either side, each step once).
- A password can only be set while the person has a confirmed authenticator, and the
  authenticator cannot be removed while a password is set.
- The authenticator secret is stored encrypted (AES-GCM, a key derived from the server's
  wrapping key, the person's id as associated data). A setup in progress is kept on the
  server until its first code is confirmed and lapses after ``SETUP_MINUTES``.
- A finished sign-in gets its own token row (secret never shown), listed in
  ``password_token``: a session on it counts as a strong sign-in, like a passkey. Changing or
  removing the password or the authenticator revokes those tokens (other than the caller's
  own), so the other password sessions end.
- Failures count per person: after ``LOCK_FAILURES`` in ``LOCK_MINUTES`` that person's
  password sign-in waits. A wrong password, an unknown name and a locked person look alike.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mvd.core.identity import Identities, Kind, Principal
from mvd.core.sessions import SessionError, Sessions, digest, iso
from mvd.core.storage import Migration, Schema, Store, utc_now

PASSWORD_MIN = 10
PASSWORD_MAX = 200
TICKET_MINUTES = 5
TICKET_TRIES = 5
SETUP_MINUTES = 15
LOCK_FAILURES = 5
LOCK_MINUTES = 15
TOTP_STEP = 30
TOTP_DIGITS = 6
TOKEN_DAYS = 1  # the session never outlives its token; a new sign-in makes a new one
ISSUER = "MVD"
TICKET_COOKIE = "__Host-mvd_second_step"

SCHEMA = Schema(
    "credentials",
    (
        Migration(
            1,
            "passwords and authenticator codes",
            (
                """CREATE TABLE person_password (
                    principal TEXT PRIMARY KEY REFERENCES principal(id),
                    hash      TEXT NOT NULL,
                    set_at    TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE person_totp (
                    principal    TEXT PRIMARY KEY REFERENCES principal(id),
                    secret       TEXT NOT NULL,
                    confirmed_at TEXT NOT NULL,
                    -- the last time step used: a code works once
                    last_step    INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                """CREATE TABLE totp_setup (
                    principal  TEXT PRIMARY KEY REFERENCES principal(id),
                    secret     TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE password_ticket (
                    hash       TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    expires_at TEXT NOT NULL,
                    tries      INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                """CREATE TABLE password_token (
                    token     TEXT PRIMARY KEY REFERENCES token(id),
                    principal TEXT NOT NULL REFERENCES principal(id)
                ) STRICT""",
                """CREATE TABLE signin_failure (
                    principal TEXT NOT NULL REFERENCES principal(id),
                    at        TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX signin_failure_principal ON signin_failure (principal, at)",
            ),
        ),
    ),
)


class CredentialError(Exception):
    """A request about one's own sign-in methods that cannot be done; the text says why."""


class SignInFailed(Exception):
    """A password or second step that did not work. ``principal`` is for the audit only."""

    def __init__(self, principal: Principal | None = None) -> None:
        super().__init__("sign-in failed")
        self.principal = principal


@dataclass(frozen=True)
class Status:
    password: bool
    totp: bool
    totp_setup: bool


def _b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=")


def _unb32(text: str) -> bytes:
    return base64.b32decode(text + "=" * (-len(text) % 8))


def totp_code(secret: bytes, step: int) -> str:
    """The RFC 6238 code (HOTP, SHA-1) for one time step."""
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**TOTP_DIGITS).zfill(TOTP_DIGITS)


def _clean_code(code: str) -> str | None:
    text = "".join(code.split())
    if len(text) != TOTP_DIGITS or not (text.isascii() and text.isdigit()):
        return None
    return text


class Credentials:
    """Passwords, authenticators and the second step, in one store."""

    def __init__(
        self,
        store: Store,
        identities: Identities,
        sessions: Sessions,
        derive: Callable[[bytes], bytes],
        clock: Callable[[], float] = time.time,
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the credentials schema")
        self._store = store
        self._identities = identities
        self._sessions = sessions
        self._derive = derive
        self._clock = clock
        self._hasher = PasswordHasher()
        # Checked when the name is unknown, so both cases take as long.
        self._dummy = self._hasher.hash(secrets.token_urlsafe(16))

    # -- secrets at rest --------------------------------------------------

    def _seal(self, principal_id: str, secret: bytes) -> str:
        nonce = secrets.token_bytes(12)
        sealed = AESGCM(self._derive(b"credentials totp")).encrypt(
            nonce, secret, principal_id.encode()
        )
        return base64.b64encode(nonce + sealed).decode()

    def _open(self, principal_id: str, stored: str) -> bytes:
        raw = base64.b64decode(stored)
        return AESGCM(self._derive(b"credentials totp")).decrypt(
            raw[:12], raw[12:], principal_id.encode()
        )

    # -- status -----------------------------------------------------------

    def status(self, who: Principal) -> Status:
        _person(who)
        now = utc_now()
        with self._store.reading() as conn:
            password = conn.execute(
                "SELECT 1 FROM person_password WHERE principal = ?", (who.id,)
            ).fetchone()
            totp = conn.execute(
                "SELECT 1 FROM person_totp WHERE principal = ?", (who.id,)
            ).fetchone()
            setup = conn.execute(
                "SELECT 1 FROM totp_setup WHERE principal = ? AND expires_at > ?", (who.id, now)
            ).fetchone()
        return Status(password is not None, totp is not None, setup is not None)

    # -- the authenticator ------------------------------------------------

    def totp_begin(self, who: Principal) -> tuple[str, str]:
        """Start (or resume) an authenticator setup: ``(secret in base32, otpauth URI)``."""
        _person(who)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT secret FROM totp_setup WHERE principal = ? AND expires_at > ?",
                (who.id, iso(now)),
            ).fetchone()
            if row is not None:
                secret = self._open(who.id, str(row[0]))
            else:
                secret = secrets.token_bytes(20)
                conn.execute(
                    "INSERT INTO totp_setup (principal, secret, expires_at) VALUES (?, ?, ?)"
                    " ON CONFLICT (principal) DO UPDATE SET secret = excluded.secret,"
                    " expires_at = excluded.expires_at",
                    (
                        who.id,
                        self._seal(who.id, secret),
                        iso(now + timedelta(minutes=SETUP_MINUTES)),
                    ),
                )
        text = _b32(secret)
        label = quote(f"{ISSUER}:{who.name}", safe=":")
        uri = (
            f"otpauth://totp/{label}?secret={text}&issuer={ISSUER}"
            f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}"
        )
        return text, uri

    def totp_confirm(self, who: Principal, code: str, keep_sid: str | None = None) -> None:
        """Confirm the setup with its first code; it replaces an earlier authenticator."""
        _person(who)
        clean = _clean_code(code)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT secret FROM totp_setup WHERE principal = ? AND expires_at > ?",
                (who.id, utc_now()),
            ).fetchone()
            if row is None:
                raise CredentialError("no authenticator setup in progress")
            secret = self._open(who.id, str(row[0]))
            step = self._matching_step(secret, clean, last_step=0)
            if step is None:
                raise CredentialError("the code does not match")
            conn.execute(
                "INSERT INTO person_totp (principal, secret, confirmed_at, last_step)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (principal) DO UPDATE SET"
                " secret = excluded.secret, confirmed_at = excluded.confirmed_at,"
                " last_step = excluded.last_step",
                (who.id, str(row[0]), utc_now(), step),
            )
            conn.execute("DELETE FROM totp_setup WHERE principal = ?", (who.id,))
            self._end_password_sessions(conn, who.id, keep_sid)

    def totp_remove(self, who: Principal, keep_sid: str | None = None) -> None:
        _person(who)
        with self._store.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM person_password WHERE principal = ?", (who.id,)
            ).fetchone():
                raise CredentialError("remove the password first: it needs a second step")
            removed = conn.execute(
                "DELETE FROM person_totp WHERE principal = ?", (who.id,)
            ).rowcount
            conn.execute("DELETE FROM totp_setup WHERE principal = ?", (who.id,))
            if not removed:
                raise CredentialError("no authenticator is set up")
            self._end_password_sessions(conn, who.id, keep_sid)

    def _matching_step(self, secret: bytes, code: str | None, last_step: int) -> int | None:
        if code is None:
            return None
        now = int(self._clock()) // TOTP_STEP
        for step in (now - 1, now, now + 1):
            if step > last_step and hmac.compare_digest(totp_code(secret, step), code):
                return step
        return None

    # -- the password -----------------------------------------------------

    def set_password(self, who: Principal, password: str, keep_sid: str | None = None) -> None:
        _person(who)
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            raise CredentialError(f"a password has {PASSWORD_MIN} to {PASSWORD_MAX} characters")
        hashed = self._hasher.hash(password)
        with self._store.transaction() as conn:
            if not conn.execute(
                "SELECT 1 FROM person_totp WHERE principal = ?", (who.id,)
            ).fetchone():
                raise CredentialError("set up an authenticator first: a password needs it")
            conn.execute(
                "INSERT INTO person_password (principal, hash, set_at) VALUES (?, ?, ?)"
                " ON CONFLICT (principal) DO UPDATE SET hash = excluded.hash,"
                " set_at = excluded.set_at",
                (who.id, hashed, utc_now()),
            )
            self._end_password_sessions(conn, who.id, keep_sid)

    def remove_password(self, who: Principal, keep_sid: str | None = None) -> None:
        _person(who)
        with self._store.transaction() as conn:
            removed = conn.execute(
                "DELETE FROM person_password WHERE principal = ?", (who.id,)
            ).rowcount
            if not removed:
                raise CredentialError("no password is set")
            self._end_password_sessions(conn, who.id, keep_sid)

    # -- signing in -------------------------------------------------------

    def check_password(self, name: str, password: str) -> tuple[str, Principal]:
        """A correct password of an active person with a second step: ``(ticket, person)``.

        The ticket is the secret for the second step (shown once, kept as a digest).
        """
        person = self._identities.by_name(name.strip()) if len(name) <= 200 else None
        stored = None
        if person is not None and person.kind is Kind.PERSON and person.active:
            with self._store.reading() as conn:
                row = conn.execute(
                    "SELECT p.hash FROM person_password p JOIN person_totp t"
                    " ON t.principal = p.principal WHERE p.principal = ?",
                    (person.id,),
                ).fetchone()
            stored = str(row[0]) if row else None
        ok = self._verify(stored or self._dummy, password[:PASSWORD_MAX])
        if person is None or stored is None:
            raise SignInFailed(person)
        if self._locked(person.id):
            raise SignInFailed(person)
        if not ok:
            self._failed(person.id)
            raise SignInFailed(person)
        ticket = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM password_ticket WHERE expires_at < ?", (iso(now),))
            conn.execute(
                "INSERT INTO password_ticket (hash, principal, expires_at) VALUES (?, ?, ?)",
                (digest(ticket), person.id, iso(now + timedelta(minutes=TICKET_MINUTES))),
            )
        return ticket, person

    def second_step(self, ticket: str | None, code: str) -> tuple[str, Principal, datetime]:
        """Finish a password sign-in with an authenticator code: a strong session."""
        if not ticket or len(ticket) > 200:
            raise SignInFailed()
        key = digest(ticket)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT principal, tries FROM password_ticket WHERE hash = ? AND expires_at > ?",
                (key, utc_now()),
            ).fetchone()
            if row is None:
                raise SignInFailed()
            conn.execute("UPDATE password_ticket SET tries = tries + 1 WHERE hash = ?", (key,))
        principal_id, tries = str(row[0]), int(row[1])
        person = self._identities.get(principal_id)
        if person is None or not person.active or tries >= TICKET_TRIES:
            self._drop_ticket(key)
            raise SignInFailed(person)
        if self._locked(principal_id):
            raise SignInFailed(person)
        clean = _clean_code(code)
        with self._store.transaction() as conn:
            totp = conn.execute(
                "SELECT secret, last_step FROM person_totp WHERE principal = ?", (principal_id,)
            ).fetchone()
            step = (
                self._matching_step(self._open(principal_id, str(totp[0])), clean, int(totp[1]))
                if totp
                else None
            )
            if step is not None:
                # The step moves forward only once: a code used twice fails the second time.
                moved = conn.execute(
                    "UPDATE person_totp SET last_step = ? WHERE principal = ? AND last_step < ?",
                    (step, principal_id, step),
                ).rowcount
                if not moved:
                    step = None
        if step is None:
            self._failed(principal_id)
            raise SignInFailed(person)
        self._drop_ticket(key)
        return self._start(person)

    def _start(self, person: Principal) -> tuple[str, Principal, datetime]:
        try:
            token_id, _ = self._identities.issue_token(person.id, "password sign-in", TOKEN_DAYS)
        except ValueError:
            raise SignInFailed(person) from None
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO password_token (token, principal) VALUES (?, ?)",
                (token_id, person.id),
            )
        try:
            return self._sessions.start(token_id)
        except SessionError:
            raise SignInFailed(person) from None

    def _drop_ticket(self, key: str) -> None:
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM password_ticket WHERE hash = ?", (key,))

    def _verify(self, stored: str, password: str) -> bool:
        try:
            return self._hasher.verify(stored, password)
        except (VerificationError, InvalidHashError):
            return False

    def _locked(self, principal_id: str) -> bool:
        since = iso(datetime.now(UTC) - timedelta(minutes=LOCK_MINUTES))
        with self._store.reading() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM signin_failure WHERE principal = ? AND at > ?",
                (principal_id, since),
            ).fetchone()
        return int(count) >= LOCK_FAILURES

    def _failed(self, principal_id: str) -> None:
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            conn.execute(
                "DELETE FROM signin_failure WHERE at < ?",
                (iso(now - timedelta(minutes=LOCK_MINUTES)),),
            )
            conn.execute(
                "INSERT INTO signin_failure (principal, at) VALUES (?, ?)",
                (principal_id, iso(now)),
            )

    def _end_password_sessions(
        self, conn: sqlite3.Connection, principal_id: str, keep_sid: str | None
    ) -> None:
        """Revoke the person's password tokens (their sessions end), except the caller's,
        and drop tickets still waiting for a second step: they rest on the old methods."""
        conn.execute("DELETE FROM password_ticket WHERE principal = ?", (principal_id,))
        keep = (
            conn.execute(
                "SELECT token FROM web_session WHERE hash = ?", (digest(keep_sid),)
            ).fetchone()
            if keep_sid
            else None
        )
        keep_token = str(keep[0]) if keep else ""
        now = utc_now()
        tokens = [
            str(r[0])
            for r in conn.execute(
                "SELECT token FROM password_token WHERE principal = ? AND token != ?",
                (principal_id, keep_token),
            ).fetchall()
        ]
        for token_id in tokens:
            conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (now, token_id),
            )
            conn.execute(
                "UPDATE web_session SET ended_at = ? WHERE token = ? AND ended_at IS NULL",
                (now, token_id),
            )


def _person(who: Principal) -> None:
    if who.kind is not Kind.PERSON:
        raise CredentialError("sign-in methods are for people")
