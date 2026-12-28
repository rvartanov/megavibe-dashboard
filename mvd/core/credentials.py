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
- A confirmed mail address (migration 2) is a second step too: a code by mail
  (``MAIL_CODE_MINUTES``, ``MAIL_CODE_TRIES``), and the address for recovery: a one-time
  sign-in link, the same as ``mvd link``. At most ``MAIL_PER_HOUR`` mails per person per hour.
  This module only makes the codes and links; the caller sends them.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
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
from mvd.core.last_method import WorkingMethods
from mvd.core.mail import Sender
from mvd.core.sessions import REMEMBER_DAYS, SessionError, Sessions, digest, iso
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
MAIL_CODE_MINUTES = 10
MAIL_CODE_TRIES = 5
MAIL_PER_HOUR = 3
ADDRESS_MAX = 254
TOTP, MAIL = "totp", "mail"
_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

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
        Migration(
            2,
            "mail address, mail codes and recovery",
            (
                """CREATE TABLE person_email (
                    principal       TEXT PRIMARY KEY REFERENCES principal(id),
                    address         TEXT,
                    confirmed_at    TEXT,
                    -- a new address waits for its code
                    pending         TEXT,
                    pending_code    TEXT,
                    pending_expires TEXT,
                    pending_tries   INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                """CREATE TABLE mail_code (
                    ticket     TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    code       TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    tries      INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                """CREATE TABLE mail_sent (
                    principal TEXT NOT NULL REFERENCES principal(id),
                    at        TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX mail_sent_principal ON mail_sent (principal, at)",
            ),
        ),
        Migration(
            3,
            "which second step a password sign-in used",
            # Empty for sign-ins from before this step: MVD cannot know which one it was.
            (
                "ALTER TABLE password_token ADD COLUMN second_step TEXT"
                " CHECK (second_step IN ('totp', 'mail'))",
            ),
        ),
    ),
)


class CredentialError(Exception):
    """A request about one's own sign-in methods that cannot be done; the text says why."""


class LastMethodError(CredentialError):
    """Removing this would leave the person without a way to sign in."""


class LastSecondStepError(CredentialError):
    """Removing this would leave the password without a second step."""


class SignInFailed(Exception):
    """A password or second step that did not work. ``principal`` is for the audit only."""

    def __init__(self, principal: Principal | None = None, locked: bool = False) -> None:
        super().__init__("sign-in failed")
        self.principal = principal
        # This failure locked the person out (for the lockout notice, ADR 0013 A.4).
        self.locked = locked


@dataclass(frozen=True)
class Status:
    password: bool
    totp: bool
    totp_setup: bool
    email: str | None = None
    email_pending: str | None = None
    password_last: bool = False  # no working passkey: the password may not be removed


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


def _totp_text(who: Principal, secret: bytes) -> tuple[str, str]:
    """The key as a person sees it: in base32, and as the URI an authenticator app reads."""
    text = _b32(secret)
    label = quote(f"{ISSUER}:{who.name}", safe=":")
    return text, (
        f"otpauth://totp/{label}?secret={text}&issuer={ISSUER}"
        f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}"
    )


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
        working: WorkingMethods,
        clock: Callable[[], float] = time.time,
        sender: Sender | None = None,
        mail_source: Callable[[], Sender | None] | None = None,
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the credentials schema")
        self._store = store
        self._identities = identities
        self._sessions = sessions
        self._derive = derive
        self._clock = clock
        # How MVD sends mail (codes, recovery, notices); None when the server sends none.
        # ``mail_source`` gives the sender of the settings in force at each use (Settings >
        # Mail can change them while the server runs); a fixed ``sender`` wins (tests).
        self._sender = sender
        self._mail_source = mail_source
        self._working = working
        self._hasher = PasswordHasher()
        # Checked when the name is unknown, so both cases take as long.
        self._dummy = self._hasher.hash(secrets.token_urlsafe(16))

    @property
    def sender(self) -> Sender | None:
        if self._sender is not None or self._mail_source is None:
            return self._sender
        return self._mail_source()

    @sender.setter
    def sender(self, value: Sender | None) -> None:
        self._sender = value
        self._mail_source = None

    @property
    def mail(self) -> bool:
        """Whether this server sends mail now."""
        return self.sender is not None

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
            email = conn.execute(
                "SELECT address, confirmed_at, pending, pending_expires FROM person_email"
                " WHERE principal = ?",
                (who.id,),
            ).fetchone()
            password_last = password is not None and not self._working.passkeys(conn, who.id)
        confirmed = str(email[0]) if email and email[1] else None
        pending = str(email[2]) if email and email[2] and str(email[3]) > now else None
        return Status(
            password is not None,
            totp is not None,
            setup is not None,
            confirmed,
            pending,
            password_last,
        )

    def methods(self, principal_id: str) -> dict[str, int | bool]:
        """How a person can sign in, for whoever manages people: how many passkeys work, and
        whether there is a password, an authenticator and a confirmed mail address. Never a
        name of a passkey, an address or a secret."""

        def there(sql: str) -> bool:
            return conn.execute(sql, (principal_id,)).fetchone() is not None

        with self._store.reading() as conn:
            return {
                "passkeys": len(self._working.passkeys(conn, principal_id)),
                "password": there("SELECT 1 FROM person_password WHERE principal = ?"),
                "totp": there("SELECT 1 FROM person_totp WHERE principal = ?"),
                "email_confirmed": _confirmed_address(conn, principal_id) is not None,
            }

    def has_own(self, principal_id: str) -> bool:
        """Whether a person set up a way in of their own: a passkey (also one that does not
        work now: its token revoked by someone else, or made for an old address), a password,
        an authenticator or a confirmed mail address (which gets sign-in links)."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM passkey WHERE principal = ?)"
                " OR EXISTS (SELECT 1 FROM person_password WHERE principal = ?)"
                " OR EXISTS (SELECT 1 FROM person_totp WHERE principal = ?)"
                " OR EXISTS (SELECT 1 FROM person_email WHERE principal = ?"
                "  AND confirmed_at IS NOT NULL)",
                (principal_id,) * 4,
            ).fetchone()
        return bool(row[0])

    def has_method(self, who: Principal) -> bool:
        """Whether the person has a passkey or password, working or not."""
        with self._store.reading() as conn:
            return self._working.has_any(conn, who.id)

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
        return _totp_text(who, secret)

    @staticmethod
    def totp_fresh(who: Principal) -> tuple[bytes, str, str]:
        """A new key that is stored nowhere: ``(key, key in base32, otpauth URI)``. For
        ``totp_set``, where nobody signed in as this person may read it before its first code."""
        _person(who)
        secret = secrets.token_bytes(20)
        return secret, *_totp_text(who, secret)

    def totp_set(self, who: Principal, secret: bytes, code: str) -> bool:
        """Take a key of ``totp_fresh`` into use with its first code; also ends an open setup.
        Returns whether it replaced an authenticator."""
        _person(who)
        with self._store.transaction() as conn:
            return self._take_totp(conn, who, secret, code, None)

    def totp_confirm(self, who: Principal, code: str, keep_sid: str | None = None) -> bool:
        """Confirm the setup with its first code. It replaces an earlier authenticator, which
        keeps working until then; returns whether there was one."""
        _person(who)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT secret FROM totp_setup WHERE principal = ? AND expires_at > ?",
                (who.id, utc_now()),
            ).fetchone()
            if row is None:
                raise CredentialError("no authenticator setup in progress")
            return self._take_totp(conn, who, self._open(who.id, str(row[0])), code, keep_sid)

    def _take_totp(
        self, conn: sqlite3.Connection, who: Principal, secret: bytes, code: str, keep: str | None
    ) -> bool:
        step = self._matching_step(secret, _clean_code(code), last_step=0)
        if step is None:
            raise CredentialError("the code does not match")
        replaced = conn.execute(
            "SELECT 1 FROM person_totp WHERE principal = ?", (who.id,)
        ).fetchone()
        conn.execute(
            "INSERT INTO person_totp (principal, secret, confirmed_at, last_step)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (principal) DO UPDATE SET"
            " secret = excluded.secret, confirmed_at = excluded.confirmed_at,"
            " last_step = excluded.last_step",
            (who.id, self._seal(who.id, secret), utc_now(), step),
        )
        conn.execute("DELETE FROM totp_setup WHERE principal = ?", (who.id,))
        self._end_password_sessions(conn, who.id, keep)
        return replaced is not None

    def totp_remove(self, who: Principal, keep_sid: str | None = None) -> None:
        """Remove the authenticator; refused while it is the password's last second step."""
        _person(who)
        mail = self.mail  # read before the transaction: it reads the settings
        with self._store.transaction() as conn:
            if TOTP not in _methods(conn, who.id):
                raise CredentialError("no authenticator is set up")
            if conn.execute(
                "SELECT 1 FROM person_password WHERE principal = ?", (who.id,)
            ).fetchone() and MAIL not in self._usable(conn, who.id, mail):
                raise LastSecondStepError("remove the password first: it needs a second step")
            conn.execute("DELETE FROM person_totp WHERE principal = ?", (who.id,))
            conn.execute("DELETE FROM totp_setup WHERE principal = ?", (who.id,))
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
        mail = self.mail  # read before the transaction: it reads the settings
        with self._store.transaction() as conn:
            if not self._usable(conn, who.id, mail):
                raise CredentialError(
                    "set up an authenticator or a mail address first: a password needs one"
                )
            if not self._working.has_any(conn, who.id):
                self._working.drop_pending(conn, who.id)
            conn.execute(
                "INSERT INTO person_password (principal, hash, set_at) VALUES (?, ?, ?)"
                " ON CONFLICT (principal) DO UPDATE SET hash = excluded.hash,"
                " set_at = excluded.set_at",
                (who.id, hashed, utc_now()),
            )
            self._end_password_sessions(conn, who.id, keep_sid)

    def remove_password(self, who: Principal, keep_sid: str | None = None) -> None:
        """Remove the password; refused while it is the person's last way to sign in (no
        working passkey), so nobody locks themselves out (issue 5, interface rule 47)."""
        _person(who)
        with self._store.transaction() as conn:
            has_password = conn.execute(
                "SELECT 1 FROM person_password WHERE principal = ?", (who.id,)
            ).fetchone()
            if has_password and not self._working.passkeys(conn, who.id):
                raise LastMethodError(
                    "this is your last way to sign in: add a passkey before removing the password"
                )
            removed = conn.execute(
                "DELETE FROM person_password WHERE principal = ?", (who.id,)
            ).rowcount
            if not removed:
                raise CredentialError("no password is set")
            self._end_password_sessions(conn, who.id, keep_sid)

    # -- signing in -------------------------------------------------------

    def check_password(self, name: str, password: str) -> tuple[str, Principal, list[str]]:
        """A correct password of an active person with a second step:
        ``(ticket, person, second steps)``; the authenticator first when there is one.

        The ticket is the secret for the second step (shown once, kept as a digest).
        """
        person = self._identities.by_name(name.strip()) if len(name) <= 200 else None
        stored = None
        methods: list[str] = []
        if person is not None and person.kind is Kind.PERSON and person.active:
            mail = self.mail  # read before the transaction: it reads the settings
            with self._store.reading() as conn:
                row = conn.execute(
                    "SELECT hash FROM person_password WHERE principal = ?", (person.id,)
                ).fetchone()
                methods = self._usable(conn, person.id, mail)
            stored = str(row[0]) if row and methods else None
        ok = self._verify(stored or self._dummy, password[:PASSWORD_MAX])
        if person is None or stored is None:
            raise SignInFailed(person)
        if self._locked(person.id):
            raise SignInFailed(person)
        if not ok:
            raise SignInFailed(person, self._failed(person.id))
        ticket = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            # Checking takes a moment; a password that was changed meanwhile no longer counts.
            row = conn.execute(
                "SELECT hash FROM person_password WHERE principal = ?", (person.id,)
            ).fetchone()
            if row is None or str(row[0]) != stored:
                raise SignInFailed(person)
            conn.execute("DELETE FROM password_ticket WHERE expires_at < ?", (iso(now),))
            conn.execute(
                "INSERT INTO password_ticket (hash, principal, expires_at) VALUES (?, ?, ?)",
                (digest(ticket), person.id, iso(now + timedelta(minutes=TICKET_MINUTES))),
            )
        return ticket, person, methods

    def second_step(
        self,
        ticket: str | None,
        code: str,
        method: str = TOTP,
        *,
        remember: bool = False,
        device: str = "",
        replaces: str | None = None,
    ) -> tuple[str, Principal, datetime]:
        """Finish a password sign-in with an authenticator or mail code: a strong session."""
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
        if method == MAIL:
            if not self._mail_code_matches(key, principal_id, clean):
                raise SignInFailed(person, self._failed(principal_id))
            return self._start(key, person, MAIL, remember, device, replaces)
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
            raise SignInFailed(person, self._failed(principal_id))
        return self._start(key, person, TOTP, remember, device, replaces)

    def _start(
        self,
        ticket: str,
        person: Principal,
        second_step: str,
        remember: bool,
        device: str,
        replaces: str | None,
    ) -> tuple[str, Principal, datetime]:
        """The session for a ticket, in one transaction: a new password or authenticator set
        meanwhile either took the ticket away, or finds the token and ends it."""
        days = REMEMBER_DAYS if remember else TOKEN_DAYS
        try:
            with self._store.unit() as conn:
                if not self._drop_ticket(ticket):
                    raise SignInFailed(person)  # another request used it first, or it was ended
                token_id, _ = self._identities.issue_token(person.id, "password sign-in", days)
                conn.execute(
                    "INSERT INTO password_token (token, principal, second_step) VALUES (?, ?, ?)",
                    (token_id, person.id, second_step),
                )
                return self._sessions.start(
                    token_id, remember=remember, device=device, replaces=replaces
                )
        except (ValueError, SessionError):
            self._drop_ticket(ticket)  # undone with the rest; its code was right once
            raise SignInFailed(person) from None

    def _drop_ticket(self, key: str) -> bool:
        """Use up a ticket and its mail code; True only for the one call that removed it, so
        two overlapping requests with the same code never both get a session."""
        with self._store.transaction() as conn:
            dropped = conn.execute("DELETE FROM password_ticket WHERE hash = ?", (key,)).rowcount
            conn.execute("DELETE FROM mail_code WHERE ticket = ?", (key,))
        return bool(dropped)

    @staticmethod
    def _usable(conn: sqlite3.Connection, principal_id: str, mail: bool) -> list[str]:
        """The person's second steps that work now (mail only when the server sends mail).
        ``mail`` is :attr:`mail`, read by the caller before its transaction: the mail
        settings are read from the store, and transactions do not nest."""
        return [m for m in _methods(conn, principal_id) if m != MAIL or mail]

    # -- mail -------------------------------------------------------------

    def _code_digest(self, principal_id: str, code: str) -> str:
        key = self._derive(b"credentials mail code")
        return hmac.new(key, f"{principal_id}:{code}".encode(), hashlib.sha256).hexdigest()

    def _new_code(self) -> str:
        return str(secrets.randbelow(10**TOTP_DIGITS)).zfill(TOTP_DIGITS)

    def _take_mail_slot(self, conn: sqlite3.Connection, principal_id: str) -> bool:
        """Count a mail against the person's hourly allowance; False when it is used up."""
        now = datetime.now(UTC)
        hour_ago = iso(now - timedelta(hours=1))
        conn.execute("DELETE FROM mail_sent WHERE at < ?", (hour_ago,))
        (sent,) = conn.execute(
            "SELECT COUNT(*) FROM mail_sent WHERE principal = ? AND at > ?",
            (principal_id, hour_ago),
        ).fetchone()
        if int(sent) >= MAIL_PER_HOUR:
            return False
        conn.execute(
            "INSERT INTO mail_sent (principal, at) VALUES (?, ?)", (principal_id, iso(now))
        )
        return True

    def ticket_mail_code(self, ticket: str | None) -> tuple[str, str] | None:
        """A sign-in code by mail for a password ticket: ``(address, code)`` to send, or None
        (no valid ticket, no confirmed address, mail off, or the hourly allowance is used)."""
        if not self.mail or not ticket or len(ticket) > 200:
            return None
        key = digest(ticket)
        code = self._new_code()
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT principal FROM password_ticket WHERE hash = ? AND expires_at > ?",
                (key, utc_now()),
            ).fetchone()
            if row is None:
                return None
            principal_id = str(row[0])
            address = _confirmed_address(conn, principal_id)
            if address is None or not self._take_mail_slot(conn, principal_id):
                return None
            expires = iso(datetime.now(UTC) + timedelta(minutes=MAIL_CODE_MINUTES))
            conn.execute(
                "INSERT INTO mail_code (ticket, principal, code, expires_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (ticket) DO UPDATE SET code = excluded.code,"
                " expires_at = excluded.expires_at, tries = 0",
                (key, principal_id, self._code_digest(principal_id, code), expires),
            )
            # The ticket lives as long as the code the mail promises (the browser's ticket
            # cookie is renewed for the same time).
            conn.execute("UPDATE password_ticket SET expires_at = ? WHERE hash = ?", (expires, key))
        return address, code

    def _mail_code_matches(self, key: str, principal_id: str, code: str | None) -> bool:
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT code, tries FROM mail_code WHERE ticket = ? AND principal = ?"
                " AND expires_at > ?",
                (key, principal_id, utc_now()),
            ).fetchone()
            if row is None or int(row[1]) >= MAIL_CODE_TRIES:
                return False
            conn.execute("UPDATE mail_code SET tries = tries + 1 WHERE ticket = ?", (key,))
        return code is not None and hmac.compare_digest(
            str(row[0]), self._code_digest(principal_id, code)
        )

    def email_begin(self, who: Principal, address: str) -> tuple[str, str]:
        """Start adding (or changing) the mail address: ``(address, code)`` to send to it."""
        _person(who)
        if not self.mail:
            raise CredentialError("this server does not send mail")
        clean = address.strip()
        if len(clean) > ADDRESS_MAX or not _ADDRESS.fullmatch(clean):
            raise CredentialError("that is not a mail address")
        code = self._new_code()
        with self._store.transaction() as conn:
            if not self._take_mail_slot(conn, who.id):
                raise CredentialError("too many mails this hour; try again later")
            conn.execute(
                "INSERT INTO person_email (principal, pending, pending_code, pending_expires)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (principal) DO UPDATE SET"
                " pending = excluded.pending, pending_code = excluded.pending_code,"
                " pending_expires = excluded.pending_expires, pending_tries = 0",
                (
                    who.id,
                    clean,
                    self._code_digest(who.id, code),
                    iso(datetime.now(UTC) + timedelta(minutes=MAIL_CODE_MINUTES)),
                ),
            )
        return clean, code

    def email_confirm(self, who: Principal, code: str, keep_sid: str | None = None) -> str:
        """Confirm the new address with its code; returns the earlier confirmed one (or "")."""
        _person(who)
        clean = _clean_code(code)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT pending, pending_code, pending_tries, address, confirmed_at"
                " FROM person_email WHERE principal = ? AND pending IS NOT NULL"
                " AND pending_expires > ?",
                (who.id, utc_now()),
            ).fetchone()
            if row is None or int(row[2]) >= MAIL_CODE_TRIES:
                raise CredentialError("no mail address waits for a code")
            conn.execute(
                "UPDATE person_email SET pending_tries = pending_tries + 1 WHERE principal = ?",
                (who.id,),
            )
        if clean is None or not hmac.compare_digest(str(row[1]), self._code_digest(who.id, clean)):
            raise CredentialError("the code does not match")
        with self._store.transaction() as conn:
            # Only the address whose code was checked: a change started in between wins.
            confirmed = conn.execute(
                "UPDATE person_email SET address = pending, confirmed_at = ?, pending = NULL,"
                " pending_code = NULL, pending_expires = NULL, pending_tries = 0"
                " WHERE principal = ? AND pending = ? AND pending_code = ?",
                (utc_now(), who.id, str(row[0]), str(row[1])),
            ).rowcount
            if not confirmed:
                raise CredentialError("no mail address waits for a code")
            self._end_password_sessions(conn, who.id, keep_sid)
        return str(row[3]) if row[3] and row[4] else ""

    def email_remove(self, who: Principal, keep_sid: str | None = None) -> str:
        """Remove the mail address; returns it (for the security notice)."""
        _person(who)
        with self._store.transaction() as conn:
            address = _confirmed_address(conn, who.id)
            has_password = conn.execute(
                "SELECT 1 FROM person_password WHERE principal = ?", (who.id,)
            ).fetchone()
            has_totp = conn.execute(
                "SELECT 1 FROM person_totp WHERE principal = ?", (who.id,)
            ).fetchone()
            if has_password and not has_totp:
                raise LastSecondStepError("remove the password first: it needs a second step")
            removed = conn.execute(
                "DELETE FROM person_email WHERE principal = ?", (who.id,)
            ).rowcount
            if not removed:
                raise CredentialError("no mail address is set")
            self._end_password_sessions(conn, who.id, keep_sid)
        return address or ""

    def notice_address(self, who: Principal) -> str | None:
        """Where security notices for this person go: the confirmed address, if mail works."""
        if not self.mail:
            return None
        with self._store.reading() as conn:
            return _confirmed_address(conn, who.id)

    def confirmed_address(self, principal_id: str) -> str | None:
        """The person's confirmed mail address, for mail MVD sends them (notices)."""
        with self._store.reading() as conn:
            return _confirmed_address(conn, principal_id)

    def with_confirmed_address(self) -> set[str]:
        """The ids of the people with a confirmed mail address (never the addresses)."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT principal FROM person_email WHERE confirmed_at IS NOT NULL"
                " AND address IS NOT NULL AND address <> ''"
            ).fetchall()
        return {str(r[0]) for r in rows}

    def recovery(self, name: str) -> tuple[str, str] | None:
        """Recovery by mail: ``(address, sign-in link secret)`` for an active person with a
        confirmed address, within the hourly allowance; otherwise None."""
        if not self.mail or len(name) > 200:
            return None
        person = self._identities.by_name(name.strip())
        if person is None or person.kind is not Kind.PERSON or not person.active:
            return None
        with self._store.transaction() as conn:
            address = _confirmed_address(conn, person.id)
            if address is None or not self._take_mail_slot(conn, person.id):
                return None
        try:
            return address, self._sessions.new_link(person.id)
        except SessionError:
            return None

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

    def forget_failures(self, who: Principal) -> None:
        """End the wait after too many wrong passwords: the person has a new one."""
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM signin_failure WHERE principal = ?", (who.id,))

    def _failed(self, principal_id: str) -> bool:
        """Count a failure; True when this one locks the person out."""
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
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM signin_failure WHERE principal = ?", (principal_id,)
            ).fetchone()
        return int(count) == LOCK_FAILURES

    def _end_password_sessions(
        self, conn: sqlite3.Connection, principal_id: str, keep_sid: str | None
    ) -> None:
        """Revoke the person's password tokens (their sessions end), except the caller's,
        and drop tickets still waiting for a second step: they rest on the old methods."""
        conn.execute("DELETE FROM password_ticket WHERE principal = ?", (principal_id,))
        conn.execute("DELETE FROM mail_code WHERE principal = ?", (principal_id,))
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


def _confirmed_address(conn: sqlite3.Connection, principal_id: str) -> str | None:
    row = conn.execute(
        "SELECT address FROM person_email WHERE principal = ? AND confirmed_at IS NOT NULL",
        (principal_id,),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def _methods(conn: sqlite3.Connection, principal_id: str) -> list[str]:
    """The person's second steps, the authenticator first."""
    found = []
    if conn.execute("SELECT 1 FROM person_totp WHERE principal = ?", (principal_id,)).fetchone():
        found.append(TOTP)
    if _confirmed_address(conn, principal_id):
        found.append(MAIL)
    return found


def _person(who: Principal) -> None:
    if who.kind is not Kind.PERSON:
        raise CredentialError("sign-in methods are for people")
