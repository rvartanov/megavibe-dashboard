"""Browser sessions for people, and one-time sign-in links.

A session is a random id kept in an ``HttpOnly`` cookie; the store keeps only
its SHA-256 digest. Every session is bound to a token row: it ends when that
token is revoked or expires, when the person is blocked, and never lasts
longer than the token. It also ends after ``IDLE_MINUTES`` without a request (the
last-seen time is written at most once a minute). A session started from a
restricted token carries that restriction. A passkey owns such a token row (see ``passkeys``), so
removing the passkey ends the sessions it started.

A person can have a device remembered when they sign in with a passkey, or a password and a
second step. That session lasts ``REMEMBER_DAYS`` and survives ``REMEMBER_IDLE_DAYS`` without
a visit, but it only keeps the person signed in: from the moment an ordinary session would have
ended (idle, or ``SESSION_HOURS`` old) it has *lapsed* and no longer counts as a strong
sign-in. What asks for one then asks for the passkey again.

Only people get sessions. Agents and MCP clients use bearer tokens.

A sign-in link is the recovery path when every passkey is lost: the operator
makes one on the machine (``mvd link``); it is short-lived and works once.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mvd.core.identity import Identities, Kind, Principal
from mvd.core.storage import Migration, Schema, Store, utc_now

COOKIE = "__Host-mvd_session"
SESSION_HOURS = 12
IDLE_MINUTES = 30
REMEMBER_DAYS = 90
REMEMBER_IDLE_DAYS = 30
TOUCH_SECONDS = 60
FRESH_MINUTES = 15  # how young a session must be to manage credentials
LINK_MINUTES = 15
LINK_TOKEN_DAYS = 1
MAX_SECRET_LENGTH = 200
MAX_DEVICE_LENGTH = 60
KEEP_ENDED_DAYS = 1

SCHEMA = Schema(
    "sessions",
    (
        Migration(
            1,
            "browser sessions and sign-in links",
            (
                """CREATE TABLE web_session (
                    hash       TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    token      TEXT NOT NULL REFERENCES token(id),
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    ended_at   TEXT
                ) STRICT""",
                "CREATE INDEX web_session_token ON web_session (token)",
                """CREATE TABLE signin_link (
                    hash       TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at    TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            2,
            "how a session was started: with a one-time link or not",
            ("ALTER TABLE web_session ADD COLUMN by_link INTEGER NOT NULL DEFAULT 0",),
        ),
        Migration(
            3,
            "remembered devices",
            (
                "ALTER TABLE web_session ADD COLUMN remembered INTEGER NOT NULL DEFAULT 0",
                # When a remembered session stopped counting as a strong sign-in.
                "ALTER TABLE web_session ADD COLUMN lapsed_at TEXT",
                # The browser and system it was started in, such as "Safari / iPhone".
                "ALTER TABLE web_session ADD COLUMN device TEXT NOT NULL DEFAULT ''",
                # What the person's own list calls it; the digest never leaves the store.
                "ALTER TABLE web_session ADD COLUMN ref TEXT",
                "UPDATE web_session SET ref = lower(hex(randomblob(12)))",
                "CREATE UNIQUE INDEX web_session_ref ON web_session (ref)",
            ),
        ),
    ),
)


class Method(StrEnum):
    """How the person really signed in, as far as MVD knows."""

    PASSKEY = "passkey"
    PASSWORD_TOTP = "password+totp"  # noqa: S105 (a method, not a secret)
    PASSWORD_MAIL = "password+mail"  # noqa: S105 (a method, not a secret)
    # A sign-in from before MVD recorded which second step was used.
    PASSWORD_STEP = "password+step"  # noqa: S105 (a method, not a secret)
    SECRET = "secret"  # noqa: S105 (a pasted token or a one-time sign-in link)


_SECOND_STEPS = {"totp": Method.PASSWORD_TOTP, "mail": Method.PASSWORD_MAIL}


@dataclass(frozen=True)
class LiveSession:
    """A live session: the person (with the restriction of its token, if any), when the
    session was started and how the person signed in. ``by_link``: started with a one-time
    link (recovery), which is not strong but may manage the person's sign-in methods.
    ``remembered``: the person asked to stay signed in on this device. ``lapsed``: only
    that keeps the session alive; it is no longer a strong sign-in."""

    principal: Principal
    started_at: datetime
    method: Method = Method.SECRET
    by_link: bool = False
    remembered: bool = False
    lapsed: bool = False
    token_id: str = ""  # the token behind it

    @property
    def strong(self) -> bool:
        """A passkey, or a password with a second step (ADR 0010 decision 5); not a pasted
        token or a sign-in link, and not a remembered device after it lapsed. What a strong
        sign-in may do is the same for each; which one it was is ``method``."""
        return self.method is not Method.SECRET and not self.lapsed

    def fresh(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(UTC)) - self.started_at <= timedelta(minutes=FRESH_MINUTES)


@dataclass(frozen=True)
class Device:
    """One place where a person is signed in now, for their own list."""

    ref: str
    name: str
    started_at: str
    last_seen_at: str
    expires_at: str
    remembered: bool
    current: bool


class SessionError(Exception):
    """A session or link could not be started. Nothing more is said to the caller."""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def iso(moment: datetime) -> str:
    """The stored time format; strings of this shape compare like the times they hold."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _idle_limit(remembered: bool) -> timedelta:
    return timedelta(days=REMEMBER_IDLE_DAYS) if remembered else timedelta(minutes=IDLE_MINUTES)


def _outlived(created: str, last_seen: str, now: datetime) -> bool:
    """Whether an ordinary session with these times would have ended."""
    return created <= iso(now - timedelta(hours=SESSION_HOURS)) or last_seen <= iso(
        now - timedelta(minutes=IDLE_MINUTES)
    )


def end_token_sessions(conn: sqlite3.Connection, token_id: str) -> None:
    """End every live session bound to a token, inside the caller's transaction."""
    conn.execute(
        "UPDATE web_session SET ended_at = ? WHERE token = ? AND ended_at IS NULL",
        (utc_now(), token_id),
    )


class Sessions:
    """Sessions and sign-in links in one store."""

    def __init__(self, store: Store, identities: Identities) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the sessions schema")
        self._store = store
        self._identities = identities

    # -- sessions ---------------------------------------------------------

    def start(
        self,
        token_id: str,
        *,
        by_link: bool = False,
        remember: bool = False,
        device: str = "",
        replaces: str | None = None,
    ) -> tuple[str, Principal, datetime]:
        """A session for a person, bound to a token row: ``(session id, person, expires)``.

        The session id is returned once; only its digest is stored. ``remember`` counts
        only for a passkey or a password with a second step, never for a pasted token or a link.

        ``replaces`` is the session id this browser had. When that is a remembered session of
        the same person and this is a strong sign-in, it goes on under the new id, so confirming
        does not sign the person out of the services they use through it. Whether it stays
        remembered is this sign-in's choice.
        """
        found = self._identities.token_principal(token_id)
        if found is None:
            raise SessionError("unknown, expired or revoked token")
        person, token_expires = found
        if person.kind is not Kind.PERSON:
            raise SessionError("browser sessions are for people; agents use tokens")
        if person.chosen is not None:
            raise SessionError("this key works only over MCP")
        now = datetime.now(UTC)
        strong = not by_link and self._method(token_id) is not Method.SECRET
        remember = remember and strong
        expires = now + (
            timedelta(days=REMEMBER_DAYS) if remember else timedelta(hours=SESSION_HOURS)
        )
        if token_expires is not None:
            expires = min(expires, token_expires)
        sid = secrets.token_urlsafe(32)
        cutoff = iso(now - timedelta(days=KEEP_ENDED_DAYS))
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM web_session WHERE expires_at < ?", (cutoff,))
            conn.execute(
                "DELETE FROM web_session WHERE remembered = 1 AND last_seen_at < ?",
                (iso(now - _idle_limit(True) - timedelta(days=KEEP_ENDED_DAYS)),),
            )
            conn.execute("DELETE FROM signin_link WHERE expires_at < ?", (cutoff,))
            if (
                strong
                and replaces
                and self._carry_on(conn, digest(replaces), digest(sid), person.id, now)
            ):
                conn.execute(
                    "UPDATE web_session SET token = ?, created_at = ?, last_seen_at = ?,"
                    " expires_at = ?, lapsed_at = NULL, remembered = ?, device = ? WHERE hash = ?",
                    (
                        token_id,
                        iso(now),
                        iso(now),
                        iso(expires),
                        int(remember),
                        device[:MAX_DEVICE_LENGTH],
                        digest(sid),
                    ),
                )
                return sid, person, expires
            conn.execute(
                "INSERT INTO web_session (hash, principal, token, created_at, last_seen_at,"
                " expires_at, by_link, remembered, device, ref)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(sid),
                    person.id,
                    token_id,
                    iso(now),
                    iso(now),
                    iso(expires),
                    int(by_link),
                    int(remember),
                    device[:MAX_DEVICE_LENGTH],
                    secrets.token_hex(12),
                ),
            )
        return sid, person, expires

    def _carry_on(
        self, conn: sqlite3.Connection, old: str, new: str, person: str, now: datetime
    ) -> bool:
        """Give a live remembered session of this person its new digest, and its sign-ins at
        services with it. False when there is no such session."""
        row = conn.execute(
            "SELECT w.token FROM web_session w JOIN token t ON t.id = w.token"
            " WHERE w.hash = ? AND w.principal = ? AND w.remembered = 1 AND w.ended_at IS NULL"
            " AND w.expires_at > ? AND w.last_seen_at > ? AND t.revoked_at IS NULL",
            (old, person, iso(now), iso(now - _idle_limit(True))),
        ).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE web_session SET hash = ? WHERE hash = ?", (new, old))
        if "oidc" in {s.name for s in self._store.schemas}:
            conn.execute(
                "UPDATE oidc_grant SET session_hash = ? WHERE session_hash = ?", (new, old)
            )
        self._drop_password_token(conn, str(row[0]))
        return True

    def _drop_password_token(self, conn: sqlite3.Connection, token_id: str) -> None:
        """A password sign-in made its token for one session only: it goes with it."""
        if "credentials" in {s.name for s in self._store.schemas}:
            conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL"
                " AND id IN (SELECT token FROM password_token)",
                (utc_now(), token_id),
            )

    def start_with_token(self, token: str) -> tuple[str, Principal, datetime]:
        """Exchange a bearer token for a session."""
        found = self._identities.lookup(token)
        if found is None:
            raise SessionError("unknown, expired or revoked token")
        return self.start(found[0])

    def lookup(self, sid: str) -> LiveSession | None:
        """The live session a session id names, or None. Ends by expiry, idleness, a
        revoked token or a blocked person. Counts as a visit (written once a minute)."""
        return self.live(sid, touch=True)

    def live(self, sid: str, *, touch: bool) -> LiveSession | None:
        """:meth:`lookup`, where ``touch`` says whether it counts as a visit."""
        if not sid or len(sid) > MAX_SECRET_LENGTH:
            return None
        return self._live(digest(sid), touch=touch)

    def live_by_digest(self, key: str) -> LiveSession | None:
        """The live session with this stored digest, or None, by the same rules as
        :meth:`lookup` but without counting as a visit: a service that renews its own
        sign-in in the background does not keep the person's MVD session awake."""
        return self._live(key, touch=False)

    def ran_out(self, key: str) -> bool:
        """Whether the session with this stored digest is over only because time passed: idle,
        past its end, or its token past its end. False while it lives and when something ended
        it (a sign-out, a revoked token, a blocked person). A session that is no longer stored
        ran out: rows are removed a day after their end."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT w.ended_at, w.expires_at, w.last_seen_at, t.revoked_at, t.expires_at,"
                " p.active, w.remembered FROM web_session w JOIN token t ON t.id = w.token"
                " JOIN principal p ON p.id = w.principal WHERE w.hash = ?",
                (key,),
            ).fetchone()
        if row is None:
            return True
        if row[0] is not None or row[3] is not None or not row[5]:
            return False
        now = datetime.now(UTC)
        return (
            str(row[1]) <= iso(now)
            or str(row[2]) <= iso(now - _idle_limit(bool(row[6])))
            or (row[4] is not None and str(row[4]) <= iso(now))
        )

    def _live(self, key: str, *, touch: bool) -> LiveSession | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT principal, token, expires_at, ended_at, created_at, last_seen_at,"
                " by_link, remembered, lapsed_at FROM web_session WHERE hash = ?",
                (key,),
            ).fetchone()
        now = datetime.now(UTC)
        if row is None or row[3] is not None or str(row[2]) <= iso(now):
            return None
        remembered = bool(row[7])
        if str(row[5]) <= iso(now - _idle_limit(remembered)):
            return None
        lapsed = remembered and (row[8] is not None or _outlived(str(row[4]), str(row[5]), now))
        found = self._identities.token_principal(str(row[1]))
        if found is None or found[0].id != str(row[0]) or found[0].kind is not Kind.PERSON:
            return None
        if found[0].chosen is not None:
            return None
        if touch and str(row[5]) <= iso(now - timedelta(seconds=TOUCH_SECONDS)):
            with self._store.quiet() as conn:
                conn.execute(
                    # The visit and the lapse go together: a visit after a pause must not
                    # make the session look as if it had been in use all along.
                    "UPDATE web_session SET last_seen_at = ?,"
                    " lapsed_at = COALESCE(lapsed_at, ?) WHERE hash = ? AND ended_at IS NULL",
                    (iso(now), iso(now) if lapsed else None, key),
                )
        return LiveSession(
            replace(found[0], lapsed=lapsed),
            datetime.fromisoformat(str(row[4])),
            self._method(str(row[1])),
            bool(row[6]),
            remembered,
            lapsed,
            str(row[1]),
        )

    def _method(self, token_id: str) -> Method:
        """How a session on this token row was signed in: a passkey owns the token, or a
        password sign-in with a second step made it. The secret of either token is never
        shown, so only that sign-in starts a session on it."""
        schemas = {s.name for s in self._store.schemas}
        with self._store.reading() as conn:
            if (
                "passkeys" in schemas
                and conn.execute("SELECT 1 FROM passkey WHERE token = ?", (token_id,)).fetchone()
            ):
                return Method.PASSKEY
            if "credentials" in schemas:
                row = conn.execute(
                    "SELECT second_step FROM password_token WHERE token = ?", (token_id,)
                ).fetchone()
                if row is not None:
                    return _SECOND_STEPS.get(str(row[0]), Method.PASSWORD_STEP)
        return Method.SECRET

    def principal(self, sid: str) -> Principal | None:
        """The person a session id belongs to, if the session is still live."""
        live = self.lookup(sid)
        return live.principal if live else None

    def end(self, sid: str) -> bool:
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE web_session SET ended_at = ? WHERE hash = ? AND ended_at IS NULL",
                (utc_now(), digest(sid)),
            ).rowcount
        return changed > 0

    def is_remembered(self, sid: str) -> bool:
        """Whether this is the id of a remembered session, live or not."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM web_session WHERE hash = ? AND remembered = 1", (digest(sid),)
            ).fetchone()
        return row is not None

    # -- the person's own list ---------------------------------------------

    def devices(self, who: Principal, sid: str = "") -> list[Device]:
        """Where a person is signed in now, latest visit first. ``sid`` marks the current one."""
        now = datetime.now(UTC)
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT w.ref, w.device, w.created_at, w.last_seen_at, w.expires_at, w.remembered,"
                " w.hash FROM web_session w JOIN token t ON t.id = w.token"
                " WHERE w.principal = ? AND w.ended_at IS NULL AND w.expires_at > ?"
                " AND t.revoked_at IS NULL AND (t.expires_at IS NULL OR t.expires_at > ?)"
                " ORDER BY w.last_seen_at DESC",
                (who.id, iso(now), iso(now)),
            ).fetchall()
        current = digest(sid) if sid else ""
        return [
            Device(
                ref=str(r[0]),
                name=str(r[1]),
                started_at=str(r[2]),
                last_seen_at=str(r[3]),
                expires_at=str(r[4]),
                remembered=bool(r[5]),
                current=str(r[6]) == current,
            )
            for r in rows
            if str(r[3]) > iso(now - _idle_limit(bool(r[5])))
        ]

    def end_device(self, who: Principal, ref: str) -> bool:
        """End one of the person's own sessions by its name in :meth:`devices`."""
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE web_session SET ended_at = ? WHERE principal = ? AND ref = ?"
                " AND ended_at IS NULL",
                (utc_now(), who.id, ref),
            ).rowcount
        return changed > 0

    def end_others(self, who: Principal, sid: str) -> int:
        """End every session of the person except the one ``sid`` names."""
        with self._store.transaction() as conn:
            return conn.execute(
                "UPDATE web_session SET ended_at = ? WHERE principal = ? AND hash != ?"
                " AND ended_at IS NULL",
                (utc_now(), who.id, digest(sid)),
            ).rowcount

    def end_for_token(self, token_id: str) -> None:
        with self._store.transaction() as conn:
            end_token_sessions(conn, token_id)

    # -- sign-in links ----------------------------------------------------

    def new_link(self, principal_id: str, *, only: bool = False) -> str:
        """A secret for a one-time sign-in link of an active person (shown once). With
        ``only`` it is the one way in: earlier unused links and open sessions of the person
        end, so whoever made or opened an earlier link does not stay signed in as them."""
        person = self._identities.get(principal_id)
        if person is None or not person.active or person.kind is not Kind.PERSON:
            raise SessionError("a sign-in link is for an active person")
        secret = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            if only:
                conn.execute(
                    "UPDATE signin_link SET used_at = ? WHERE principal = ? AND used_at IS NULL",
                    (iso(now), person.id),
                )
                conn.execute(
                    "UPDATE web_session SET ended_at = ? WHERE principal = ? AND ended_at IS NULL",
                    (iso(now), person.id),
                )
            conn.execute(
                "INSERT INTO signin_link (hash, principal, created_at, expires_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    digest(secret),
                    person.id,
                    iso(now),
                    iso(now + timedelta(minutes=LINK_MINUTES)),
                ),
            )
        return secret

    def redeem_link(self, secret: str) -> tuple[str, Principal, datetime]:
        """Use a link once: it is spent even when the session then cannot start."""
        if not secret or len(secret) > MAX_SECRET_LENGTH:
            raise SessionError("unknown or used link")
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT principal FROM signin_link WHERE hash = ? AND used_at IS NULL"
                " AND expires_at > ?",
                (digest(secret), utc_now()),
            ).fetchone()
            if row is None:
                raise SessionError("unknown or used link")
            conn.execute(
                "UPDATE signin_link SET used_at = ? WHERE hash = ?", (utc_now(), digest(secret))
            )
        # The session needs a token row; this one lives a day and its secret is dropped.
        try:
            token_id, _ = self._identities.issue_token(str(row[0]), "sign-in link", LINK_TOKEN_DAYS)
        except ValueError:
            raise SessionError("the person cannot sign in") from None
        return self.start(token_id, by_link=True)
