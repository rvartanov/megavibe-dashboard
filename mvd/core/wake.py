"""Waking an agent (ADR 0004 decision 7, ADR 0009 decision 5): MVD does not keep a model
running; when something waits for an agent entity, MVD tells it through the wake option a
person set for that entity.

- ``webhook``: an HTTPS address. MVD posts a small signed JSON body that says only that
  something waits (``{"type": "mvd.wake", ...}``), never what. The signature follows the
  Standard Webhooks scheme (``webhook-id``, ``webhook-timestamp``, ``webhook-signature:
  v1,<base64 HMAC-SHA256>``). The secret is not stored: it is derived from MVD's private
  wrapping key and a per-option salt, shown once when the option is set, and a new salt
  (setting the option again) replaces it.
- ``claude``: the call address of a Claude Code scheduled task (an API trigger) with the
  task's own key as bearer. The key is kept in the vault folder ``mvd/``, never in this table;
  the address is only ever Anthropic's, so the key goes nowhere else (stored as a webhook with
  that address, which is what tells them apart). The call says only of which kind and how many
  things wait ("MVD: answer 1, case 2"), in fixed words, and always starts a
  new session. At most one call per five minutes per entity, retries and tests included; two
  minutes when a person's answer waits (:meth:`Wakes.hurry`): a task takes 30 calls an hour.
- ``schedule``: the entity looks by itself every so many minutes; MVD sends nothing and only
  shows the round.
- no option: the entity looks when it is opened.

A domain can say what a wake is about (a kind and an id) and register a check for that kind
(:meth:`Wakes.check`). Right before a delivery, a reminder too, MVD asks whether any of it still
waits; when none does, nobody is called.

One wake per change and at most one a minute per entity: :meth:`Wakes.wake` only marks that
something waits; :meth:`Wakes.deliver_due` sends what is due. A delivery is claimed with a
lease, so two processes never send it at once, and it is only marked done after the send
succeeded: a process that stops in between leaves a claim that expires and is taken again.
When the entity has not been seen (an authenticated call to MVD) an hour after a wake, it is
reminded once. A failed delivery, wake or reminder, is tried again as the same kind with a
growing pause, at most an hour. A paused agent is not called: what waits for it goes as one
wake when it is on again, if any of it still waits then, and so does a reminder.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from mvd.core.identity import Kind, Principal
from mvd.core.posting import post_status
from mvd.core.settings import SecretStore
from mvd.core.storage import Migration, Schema, Store, utc_now

log = logging.getLogger(__name__)

MANAGE = "core.wake.manage"
READ = "core.wake.read"

WEBHOOK = "webhook"
SCHEDULE = "schedule"
CLAUDE = "claude"
KINDS = (WEBHOOK, CLAUDE, SCHEDULE)

MAX_URL = 500
MIN_EVERY, MAX_EVERY = 5, 1440
SPACING = timedelta(minutes=1)
REMIND_AFTER = timedelta(hours=1)
MAX_BACKOFF = timedelta(hours=1)
TIMEOUT = 5.0  # seconds for one send, from the name lookup to the status
CLAUDE_SPACING = timedelta(minutes=5)
CLAUDE_SOON = timedelta(minutes=2)  # what a task can take all day long
CLAUDE_TIMEOUT = 15.0  # it answers after the session is found or made
OTHER = "other"
# Whether something (its id) waits for a principal at a moment: yes, no, or not yet (None: look
# again soon).
Check = Callable[[str, str, datetime], bool | None]
CLAUDE_VERSION = "2023-06-01"
_CLAUDE_URL = re.compile(
    r"https://api\.anthropic\.com/v1/claude_code/routines/[A-Za-z0-9_-]{1,100}/fire", re.ASCII
)
_CLAUDE_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{16,500}", re.ASCII)
# A claimed delivery that was neither done nor failed after this long (the process stopped)
# may be claimed again.
LEASE = timedelta(minutes=2)
MAX_ERROR = 200
# Seconds between two tries of the same webhook by hand (per process).
TEST_SPACING = 10.0

SCHEMA = Schema(
    "wake",
    (
        Migration(
            1,
            "wake options per agent entity",
            (
                """CREATE TABLE wake_option (
                    principal     TEXT PRIMARY KEY REFERENCES principal(id),
                    kind          TEXT NOT NULL CHECK (kind IN ('webhook', 'schedule')),
                    url           TEXT,
                    -- webhook: with the wrapping key, gives the signing secret (never stored)
                    salt          TEXT,
                    every_minutes INTEGER,
                    set_by        TEXT NOT NULL,
                    set_at        TEXT NOT NULL,
                    -- something waits since (cleared when a wake is delivered)
                    pending_since TEXT,
                    -- raised by every wake; a delivery clears only what it was claimed for
                    pending_seq   INTEGER NOT NULL DEFAULT 0,
                    claimed_seq   INTEGER,
                    -- the last delivery that succeeded
                    sent_at       TEXT,
                    -- whether the reminder after the last wake was delivered
                    reminded      INTEGER NOT NULL DEFAULT 0 CHECK (reminded IN (0, 1)),
                    seen_at       TEXT,
                    -- the delivery being tried ('wake' or 'reminder'), kept across failures
                    due_kind      TEXT CHECK (due_kind IN ('wake', 'reminder')),
                    -- set while one process delivers it; stale after LEASE
                    claimed_at    TEXT,
                    tried_at      TEXT,
                    failures      INTEGER NOT NULL DEFAULT 0,
                    last_error    TEXT,
                    CHECK ((kind = 'webhook' AND url IS NOT NULL AND salt IS NOT NULL
                            AND every_minutes IS NULL)
                        OR (kind = 'schedule' AND url IS NULL AND salt IS NULL
                            AND every_minutes IS NOT NULL))
                ) STRICT""",
            ),
        ),
        Migration(
            2,
            "a person's answer goes sooner",
            (
                "ALTER TABLE wake_option ADD COLUMN soon INTEGER NOT NULL DEFAULT 0"
                " CHECK (soon IN (0, 1))",
            ),
        ),
        Migration(
            3,
            "what a wake is about",
            (
                """CREATE TABLE wake_reason (
                    principal TEXT NOT NULL REFERENCES principal(id),
                    kind      TEXT NOT NULL,
                    ref       TEXT NOT NULL,
                    -- 0: for the next wake; 1: went with the last one (for its reminder)
                    sent      INTEGER NOT NULL DEFAULT 0 CHECK (sent IN (0, 1)),
                    PRIMARY KEY (principal, kind, ref)
                ) STRICT""",
            ),
        ),
    ),
)


# Who fills a role (parameters: role name and now, three times): the assignee, the members
# of an assigned group, and the members of the groups in an assigned umbrella group.
_ROLE_HOLDERS = """
    SELECT a.principal FROM assignment a JOIN role r ON r.id = a.role
     WHERE r.name = ? AND r.active = 1 AND a.ended_at IS NULL
       AND (a.ends_at IS NULL OR a.ends_at > ?) AND a.principal IS NOT NULL
    UNION
    SELECT m.principal FROM assignment a JOIN role r ON r.id = a.role
      JOIN group_member m ON m.grp = a.grp
     WHERE r.name = ? AND r.active = 1 AND a.ended_at IS NULL
       AND (a.ends_at IS NULL OR a.ends_at > ?)
    UNION
    SELECT m.principal FROM assignment a JOIN role r ON r.id = a.role
      JOIN umbrella_member u ON u.umbrella = a.grp JOIN group_member m ON m.grp = u.grp
     WHERE r.name = ? AND r.active = 1 AND a.ended_at IS NULL
       AND (a.ends_at IS NULL OR a.ends_at > ?)
"""


class WakeError(ValueError):
    """A wake option that cannot be set as asked."""


class WakeNoVault(WakeError):
    """A key cannot be kept or removed: the vault is not available."""


class WakeTooSoon(WakeError):
    """The same webhook was tried a moment ago."""


@dataclass(frozen=True)
class Hook:
    """Where and with which salt an entity's webhook is called."""

    principal: str
    url: str
    salt: str = field(repr=False)
    # What waits, in fixed words ("answer 1, case 2"); empty when nobody said.
    about: str = ""

    @property
    def claude(self) -> bool:
        return is_claude(self.url)


@dataclass(frozen=True)
class WakeOption:
    principal: str
    kind: str
    url: str | None
    every_minutes: int | None
    set_by: str
    set_at: str
    pending_since: str | None
    sent_at: str | None
    seen_at: str | None
    failures: int
    last_error: str | None

    def to_json(self) -> dict[str, object]:
        return {
            "principal": self.principal,
            "kind": self.kind,
            "url": self.url,
            "every_minutes": self.every_minutes,
            "set_by": self.set_by,
            "set_at": self.set_at,
            "waiting": self.pending_since is not None,
            "sent_at": self.sent_at,
            "seen_at": self.seen_at,
            "failures": self.failures,
            "last_error": self.last_error,
        }


_COLUMNS = (
    "principal, kind, url, every_minutes, set_by, set_at, pending_since, sent_at, seen_at,"
    " failures, last_error"
)


def _option(row: sqlite3.Row | tuple[object, ...]) -> WakeOption:
    def text(value: object) -> str | None:
        return None if value is None else str(value)

    return WakeOption(
        str(row[0]),
        CLAUDE if is_claude(row[2]) else str(row[1]),
        text(row[2]),
        None if row[3] is None else int(str(row[3])),
        str(row[4]),
        str(row[5]),
        text(row[6]),
        text(row[7]),
        text(row[8]),
        int(str(row[9])),
        text(row[10]),
    )


def is_claude(url: object) -> bool:
    """Whether this is the call address of a Claude Code scheduled task."""
    return isinstance(url, str) and _CLAUDE_URL.fullmatch(url) is not None


def check_url(url: object) -> str:
    """An absolute https address with a host, no user or password, at most 500 characters."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL:
        raise WakeError(f"a webhook address is 1 to {MAX_URL} characters")
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:  # such as a bracket that is never closed, or a port that is no number
        parts = urlsplit("")
    if parts.scheme != "https" or not parts.hostname:
        raise WakeError("a webhook address starts with https:// and names a host")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise WakeError("a webhook address carries no user, password or fragment")
    if any(c.isspace() or ord(c) < 0x21 or c == "\x7f" for c in url):
        raise WakeError("a webhook address has no spaces or control characters")
    if is_claude(url):
        raise WakeError("this is a scheduled task at Claude: choose that option and give its key")
    return url


def check_claude(url: object, key: object) -> tuple[str, str]:
    """The call address of a Claude Code scheduled task and its key. The refusal never
    repeats the key."""
    if not isinstance(url, str) or not is_claude(url):
        raise WakeError(
            "the address is https://api.anthropic.com/v1/claude_code/routines/<task>/fire"
        )
    if not isinstance(key, str) or not _CLAUDE_KEY.fullmatch(key):
        raise WakeError("the key is the one Claude shows for the task (sk-ant-...)")
    return url, key


def key_name(principal_id: str) -> str:
    """The item in the vault folder ``mvd/`` with the key of an entity's Claude task."""
    return f"wake-{principal_id}"


def signature(secret: bytes, message_id: str, timestamp: int, body: bytes) -> str:
    """The Standard Webhooks ``webhook-signature`` value for one delivery."""
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = hmac.new(secret, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


# Sends one wake: (url, headers, body) -> None, or raises with a short reason.
Sender = Callable[[str, Mapping[str, str], bytes], None]


def http_send(url: str, headers: Mapping[str, str], body: bytes) -> None:
    """POST without following redirects; anything but 2xx is a failure."""
    seconds = CLAUDE_TIMEOUT if is_claude(url) else TIMEOUT
    status = post_status(url, seconds=seconds, headers=headers, content=body)
    if not 200 <= status < 300:
        raise WakeError(f"HTTP {status}")


def _reason(exc: Exception) -> str:
    return (str(exc) or type(exc).__name__)[:MAX_ERROR]


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds")


class Wakes:
    """Wake options in one store; ``derive`` turns a label into a 32-byte key (the wrapping
    key's HMAC), so a webhook secret is never stored."""

    def __init__(self, store: Store, derive: Callable[[bytes], bytes]) -> None:
        self._store = store
        self._derive = derive
        self._lock = threading.Lock()
        self._tried: dict[str, float] = {}
        self._checks: dict[str, Check] = {}
        # The vault, for the keys of Claude tasks; ``mvd.app`` wires it.
        self.secrets: SecretStore | None = None

    def _vault(self) -> SecretStore:
        if self.secrets is None or not self.secrets.available():
            raise WakeNoVault("the vault is not available")
        return self.secrets

    def key_names(self) -> set[str]:
        """The vault items in ``mvd/`` that belong to wake options."""
        return {key_name(o.principal) for o in self.all() if o.kind == CLAUDE}

    def _keep_key(self, principal_id: str, value: str) -> None:
        try:
            self._vault().write(key_name(principal_id), value)
        except WakeNoVault:
            raise
        except Exception:  # noqa: BLE001 (the store's own errors are not known here)
            raise WakeNoVault("the vault did not take the key") from None

    def _drop_key(self, conn: sqlite3.Connection, principal_id: str) -> None:
        """Before an option is replaced or removed: its key leaves the vault. Refused when
        that does not work, or the key would stay behind."""
        row = conn.execute(
            "SELECT url FROM wake_option WHERE principal = ?", (principal_id,)
        ).fetchone()
        if row is not None and is_claude(row[0]):
            # Removing does not say whether it worked; writing over the key does.
            self._keep_key(principal_id, "removed")
            self._vault().remove(key_name(principal_id))

    def _secret(self, principal_id: str, salt: str) -> bytes:
        return self._derive(b"wake webhook " + principal_id.encode() + b" " + salt.encode())

    @staticmethod
    def _show(secret: bytes) -> str:
        return "whsec_" + base64.b64encode(secret).decode("ascii")

    def get(self, principal_id: str) -> WakeOption | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM wake_option WHERE principal = ?",  # noqa: S608 (constant)
                (principal_id,),
            ).fetchone()
        return _option(row) if row else None

    def all(self) -> list[WakeOption]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM wake_option ORDER BY principal"  # noqa: S608 (constant)
            ).fetchall()
        return [_option(r) for r in rows]

    @staticmethod
    def _agent(conn: sqlite3.Connection, principal_id: str) -> None:
        row = conn.execute(
            "SELECT kind FROM principal WHERE id = ? AND removed_at IS NULL", (principal_id,)
        ).fetchone()
        if row is None or str(row[0]) != Kind.AGENT.value:
            raise WakeError("wake options are for agent entities")

    def set_webhook(self, principal_id: str, url: str, by: Principal) -> str:
        """Set (or replace) a webhook; returns the signing secret, shown this once."""
        check_url(url)
        salt = secrets.token_hex(16)
        with self._store.unit() as conn:
            self._agent(conn, principal_id)
            self._drop_key(conn, principal_id)
            self._put_address(conn, principal_id, url, salt, by)
        return self._show(self._secret(principal_id, salt))

    def set_claude(self, principal_id: str, url: object, key: object, by: Principal) -> None:
        """Set (or replace) a Claude Code scheduled task; its key goes into the vault, with the
        salt of this option: a key never goes to the address of another one."""
        address, secret = check_claude(url, key)
        with self._store.unit() as conn:
            self._agent(conn, principal_id)
            salt = secrets.token_hex(16)
            self._put_address(conn, principal_id, address, salt, by)
            self._keep_key(principal_id, f"{salt}:{secret}")

    @staticmethod
    def _put_address(
        conn: sqlite3.Connection,
        principal_id: str,
        url: str,
        salt: str,
        by: Principal,
    ) -> None:
        conn.execute(
            "INSERT INTO wake_option (principal, kind, url, salt, every_minutes, set_by, set_at)"
            " VALUES (?, 'webhook', ?, ?, NULL, ?, ?)"
            " ON CONFLICT (principal) DO UPDATE SET kind = 'webhook', url = excluded.url,"
            " salt = excluded.salt, every_minutes = NULL,"
            " set_by = excluded.set_by, set_at = excluded.set_at, failures = 0,"
            # A delivery in flight to the old address no longer counts for this one.
            " last_error = NULL, claimed_at = NULL, soon = 0,"
            # Saving the same Claude task again does not make room for another call.
            " tried_at = CASE WHEN ? AND url = excluded.url THEN tried_at END",
            (principal_id, url, salt, by.actor, utc_now(), is_claude(url)),
        )

    def set_schedule(self, principal_id: str, every_minutes: object, by: Principal) -> None:
        if (
            not isinstance(every_minutes, int)
            or isinstance(every_minutes, bool)
            or not MIN_EVERY <= every_minutes <= MAX_EVERY
        ):
            raise WakeError(f"a round is every {MIN_EVERY} to {MAX_EVERY} minutes")
        with self._store.unit() as conn:
            self._agent(conn, principal_id)
            self._drop_key(conn, principal_id)
            conn.execute("DELETE FROM wake_reason WHERE principal = ?", (principal_id,))
            conn.execute(
                "INSERT INTO wake_option (principal, kind, url, salt, every_minutes, set_by,"
                " set_at) VALUES (?, 'schedule', NULL, NULL, ?, ?, ?)"
                " ON CONFLICT (principal) DO UPDATE SET kind = 'schedule', url = NULL,"
                " salt = NULL, every_minutes = excluded.every_minutes,"
                " set_by = excluded.set_by,"
                " set_at = excluded.set_at, pending_since = NULL, failures = 0,"
                # No webhook delivery state carries over to a later webhook.
                " last_error = NULL, sent_at = NULL, reminded = 0, seen_at = NULL,"
                " due_kind = NULL, claimed_at = NULL, tried_at = NULL, claimed_seq = NULL,"
                " soon = 0",
                (principal_id, every_minutes, by.actor, utc_now()),
            )

    def clearable(self, principal_id: str) -> bool:
        """Whether :meth:`clear` can work now: a key in the vault needs the vault."""
        option = self.get(principal_id)
        if option is None or option.kind != CLAUDE:
            return True
        return self.secrets is not None and self.secrets.available()

    def clear(self, principal_id: str) -> bool:
        with self._store.unit() as conn:
            self._drop_key(conn, principal_id)
            conn.execute("DELETE FROM wake_reason WHERE principal = ?", (principal_id,))
            return (
                conn.execute(
                    "DELETE FROM wake_option WHERE principal = ?", (principal_id,)
                ).rowcount
                > 0
            )

    def check(self, kind: str, waits: Check) -> None:
        """Register how to see whether something of ``kind`` still waits."""
        self._checks[kind] = waits

    def wake(self, principal_ids: Iterable[str], kind: str = OTHER, ref: str = "") -> None:
        """Mark that something waits for these entities; only webhooks are sent later.
        ``kind`` and ``ref`` say what, for the check right before the delivery."""
        ids = sorted(set(principal_ids))
        if not ids:
            return
        now = utc_now()
        with self._store.unit() as conn:
            conn.executemany(
                "UPDATE wake_option SET pending_since = COALESCE(pending_since, ?),"
                " pending_seq = pending_seq + 1 WHERE principal = ? AND kind = 'webhook'",
                [(now, i) for i in ids],
            )
            conn.executemany(
                "INSERT INTO wake_reason (principal, kind, ref) SELECT principal, ?, ?"
                " FROM wake_option WHERE principal = ? AND kind = 'webhook'"
                " ON CONFLICT (principal, kind, ref) DO UPDATE SET sent = 0",
                [(kind, ref, i) for i in ids],
            )

    def _waiting(
        self, conn: sqlite3.Connection, principal: str, now: datetime, *, sent: bool
    ) -> tuple[bool | None, str]:
        """Whether anything of the next wake (``sent``: of the last one) still waits, None when
        it only has to wait a little longer, and what, in fixed words. What a check cannot
        tell counts as waiting: a wake too many is better than one too few."""
        rows = conn.execute(
            "SELECT kind, ref FROM wake_reason WHERE principal = ? AND sent = ? ORDER BY kind, ref",
            (principal, int(sent)),
        ).fetchall()
        if not rows:
            return True, ""
        found: list[tuple[str, bool]] = []
        for kind, ref in rows:
            waits: bool | None = True
            if (check := self._checks.get(str(kind))) is not None:
                try:
                    waits = check(principal, str(ref), now)
                except Exception:
                    log.exception("checking what waits failed: %s", kind)
            if waits is not False:
                found.append((str(kind), waits is None))
        if found and all(later for _, later in found):
            return None, ""
        # What could wait a little longer goes along when a call is made anyway.
        counts = Counter(kind for kind, _ in found)
        about = ", ".join(f"{kind} {count}" for kind, count in counts.items())
        return bool(counts), about

    def hurry(self, principal_ids: Iterable[str]) -> None:
        """What waits for these entities is a person's answer: a Claude task is called for it
        after ``CLAUDE_SOON`` instead of ``CLAUDE_SPACING``. It wakes nobody by itself."""
        with self._store.unit() as conn:
            conn.executemany(
                "UPDATE wake_option SET soon = 1 WHERE principal = ? AND pending_since IS NOT NULL",
                [(i,) for i in sorted(set(principal_ids))],
            )

    def role_holders(self, role_name: str) -> list[str]:
        """Every principal that fills ``role_name`` through a live assignment."""
        now = utc_now()
        with self._store.reading() as conn:
            # The assignee, the members of an assigned group, and the members of the groups
            # in an assigned umbrella group (as ``identity.live_assignment`` counts them).
            rows = conn.execute(_ROLE_HOLDERS, (role_name, now) * 3).fetchall()
        return [str(r[0]) for r in rows]

    def wake_role(self, role_name: str) -> None:
        """Wake every principal that fills ``role_name`` through a live assignment."""
        self.wake(self.role_holders(role_name))

    def seen(self, principal_id: str) -> None:
        """The entity made an authenticated call: no reminder for what it was woken for.

        Recorded always, also while a wake is being sent (a delivery's ``sent_at`` is its
        claim time, so a call during the send counts as after it).
        """
        with self._store.quiet() as conn:
            conn.execute(
                "UPDATE wake_option SET seen_at = ? WHERE principal = ?",
                (utc_now(), principal_id),
            )

    @staticmethod
    def _backoff(failures: int) -> timedelta:
        if failures <= 0:
            return SPACING
        pause: timedelta = SPACING * (2 ** min(failures, 10))
        return min(pause, MAX_BACKOFF)

    def _claim(self, now: datetime, skip: Iterable[str] = ()) -> tuple[Hook, str, str] | None:
        """Claim one delivery due now: (where to, kind, claim time).

        One at a time, right before it is sent, so a long batch cannot outlast its lease.
        """
        stamp = _iso(now)
        done = set(skip)
        with self._store.unit() as conn:
            rows = conn.execute(
                "SELECT principal, url, salt, pending_since, sent_at, seen_at, reminded,"
                " due_kind, claimed_at, tried_at, failures, soon FROM wake_option"
                # What waits for a paused agent stays, and goes as usual when it is on again.
                " WHERE kind = 'webhook' AND principal IN"
                " (SELECT id FROM principal WHERE active = 1) ORDER BY principal"
            ).fetchall()
            for (
                principal,
                url,
                salt,
                pending,
                sent,
                seen,
                reminded,
                due_kind,
                claimed_at,
                tried,
                failures,
                soon,
            ) in rows:
                if principal in done:
                    continue
                if claimed_at is not None and now - datetime.fromisoformat(str(claimed_at)) < LEASE:
                    continue  # another process is delivering it
                if (
                    is_claude(url)
                    and tried is not None
                    and now - datetime.fromisoformat(str(tried))
                    < (CLAUDE_SOON if soon else CLAUDE_SPACING)
                ):
                    continue  # every call counts, also a test or one that failed
                last = datetime.fromisoformat(str(sent)) if sent is not None else None
                retry_ok = tried is None or now - datetime.fromisoformat(
                    str(tried)
                ) >= self._backoff(int(failures))
                kind = None
                answered = seen is not None and last is not None and str(seen) >= str(sent)
                if due_kind == "reminder" and answered:
                    # The agent called in during the pause: the reminder is no longer needed.
                    conn.execute(
                        "UPDATE wake_option SET due_kind = NULL, reminded = 1, failures = 0,"
                        " last_error = NULL WHERE principal = ? AND claimed_at IS ?",
                        (principal, claimed_at),
                    )
                    due_kind = None
                if due_kind == "reminder":
                    kind = "reminder" if retry_ok else None
                elif pending is not None:
                    spaced = last is None or now - last >= SPACING
                    kind = "wake" if spaced and (int(failures) == 0 or retry_ok) else None
                elif (
                    last is not None
                    and not reminded
                    and not answered
                    and now - last >= REMIND_AFTER
                ):
                    kind = "reminder"
                if kind is None:
                    continue
                waits, about = self._waiting(conn, str(principal), now, sent=kind == "reminder")
                if waits is None:
                    continue
                if not waits:
                    self._drop(conn, str(principal), kind)
                    continue
                taken = conn.execute(
                    "UPDATE wake_option SET claimed_at = ?, tried_at = ?, due_kind = ?,"
                    " claimed_seq = pending_seq"
                    " WHERE principal = ? AND claimed_at IS ? AND salt = ?",
                    (stamp, stamp, kind, principal, claimed_at, salt),
                ).rowcount
                if taken:
                    return Hook(str(principal), str(url), str(salt), about), kind, stamp
        return None

    @staticmethod
    def _drop(conn: sqlite3.Connection, principal: str, kind: str) -> None:
        """Nothing of this wake or reminder waits any more: it is not sent."""
        if kind == "reminder":
            conn.execute(
                "UPDATE wake_option SET reminded = 1, due_kind = NULL, failures = 0,"
                " last_error = NULL WHERE principal = ?",
                (principal,),
            )
            return
        conn.execute(
            "UPDATE wake_option SET pending_since = NULL, soon = 0, due_kind = NULL,"
            " failures = 0, last_error = NULL WHERE principal = ?",
            (principal,),
        )
        conn.execute("DELETE FROM wake_reason WHERE principal = ? AND sent = 0", (principal,))
        # A reminder of the last call has nothing to say either when all it was about is over.
        conn.execute(
            "UPDATE wake_option SET reminded = 1 WHERE principal = ? AND NOT EXISTS"
            " (SELECT 1 FROM wake_reason WHERE principal = ?)",
            (principal, principal),
        )

    def _message(
        self, hook: Hook, moment: datetime, *, reminder: bool, test: bool = False
    ) -> tuple[dict[str, str], bytes]:
        """The headers and body of one delivery: signed, or with the key of a Claude task."""
        if hook.claude:
            kept = self._vault().read(key_name(hook.principal)) or ""
            salt, _, key = kept.partition(":")
            if not key or salt != hook.salt:
                raise WakeError("the key is not in the vault")
            # What the task does stands in the task itself; MVD adds fixed words and numbers.
            text = f"MVD: {hook.about}" if hook.about else "MVD"
            return {
                "content-type": "application/json",
                "authorization": f"Bearer {key}",
                "anthropic-version": CLAUDE_VERSION,
            }, json.dumps({"text": text}).encode()
        principal = hook.principal
        message_id = "msg_" + secrets.token_hex(12)
        timestamp = int(moment.timestamp())
        told: dict[str, object] = {
            "type": "mvd.wake",
            "entity": principal,
            "reminder": reminder,
            "time": moment.isoformat(timespec="seconds"),
        }
        if test:
            told["test"] = True
        body = json.dumps(told, separators=(",", ":")).encode()
        headers = {
            "content-type": "application/json",
            "webhook-id": message_id,
            "webhook-timestamp": str(timestamp),
            "webhook-signature": signature(
                self._secret(principal, hook.salt), message_id, timestamp, body
            ),
        }
        return headers, body

    def hook(self, principal_id: str) -> Hook:
        """The address of an entity, for one :meth:`attempt`: at most one per
        ``TEST_SPACING`` seconds. A Claude task really starts, so there a test counts as a
        call and waits ``CLAUDE_SPACING`` after the last one."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT url, salt, tried_at FROM wake_option"
                " WHERE principal = ? AND kind = 'webhook'",
                (principal_id,),
            ).fetchone()
            if row is None:
                raise WakeError("this agent has no webhook to try")
            hook = Hook(principal_id, str(row[0]), str(row[1]))
            if hook.claude:
                moment = datetime.now(UTC)
                tried = row[2]
                if (
                    tried is not None
                    and moment - datetime.fromisoformat(str(tried)) < CLAUDE_SPACING
                ):
                    raise WakeTooSoon("this task was called less than five minutes ago")
                conn.execute(
                    "UPDATE wake_option SET tried_at = ? WHERE principal = ?",
                    (_iso(moment), principal_id),
                )
                return hook
        now = time.monotonic()
        with self._lock:
            last = self._tried.get(principal_id)
            if last is not None and now - last < TEST_SPACING:
                raise WakeTooSoon("this webhook was tried a moment ago")
            self._tried[principal_id] = now
        return hook

    def attempt(self, hook: Hook, send: Sender | None = None) -> str | None:
        """Send one wake marked as a test, now; returns why it failed, or None. It changes
        nothing about what waits, the reminder or the failures. Never call it inside a
        transaction: the other side may take seconds to answer."""
        try:
            headers, body = self._message(hook, datetime.now(UTC), reminder=False, test=True)
            (send or http_send)(hook.url, headers, body)
        except Exception as exc:  # noqa: BLE001 (whatever went wrong is the answer)
            return _reason(exc)
        return None

    def deliver_due(self, send: Sender = http_send, now: datetime | None = None) -> int:
        """Send every delivery that is due; returns how many succeeded."""
        sent = 0
        handled: set[str] = set()
        while True:
            moment = now or datetime.now(UTC)
            claim = self._claim(moment, handled)
            if claim is None:
                break
            hook, kind, stamp = claim
            principal, salt = hook.principal, hook.salt
            handled.add(principal)
            reminder = kind == "reminder"
            try:
                headers, body = self._message(hook, moment, reminder=reminder)
                send(hook.url, headers, body)
            except Exception as exc:  # noqa: BLE001 (any failure is recorded and retried)
                reason = _reason(exc)
                with self._store.unit() as conn:
                    # The same kind is tried again after a pause; the claim is let go.
                    conn.execute(
                        "UPDATE wake_option SET failures = failures + 1, last_error = ?,"
                        " claimed_at = NULL WHERE principal = ? AND claimed_at = ? AND salt = ?",
                        (reason, principal, stamp, salt),
                    )
                continue
            with self._store.unit() as conn:
                if reminder:
                    conn.execute(
                        "UPDATE wake_option SET reminded = 1, sent_at = ?, due_kind = NULL,"
                        " claimed_at = NULL, failures = 0, last_error = NULL"
                        " WHERE principal = ? AND claimed_at = ? AND salt = ?",
                        (stamp, principal, stamp, salt),
                    )
                else:
                    # What came in while sending is kept for the next wake as well.
                    same = conn.execute(
                        "SELECT pending_seq = claimed_seq FROM wake_option WHERE principal = ?"
                        " AND claimed_at = ? AND salt = ?",
                        (principal, stamp, salt),
                    ).fetchone()
                    if same is not None and same[0]:
                        conn.execute(
                            "DELETE FROM wake_reason WHERE principal = ? AND sent = 1",
                            (principal,),
                        )
                        conn.execute(
                            "UPDATE wake_reason SET sent = 1 WHERE principal = ?", (principal,)
                        )
                    conn.execute(
                        # A wake that came in while sending stays pending for the next one.
                        "UPDATE wake_option SET pending_since = CASE WHEN pending_seq ="
                        " claimed_seq THEN NULL ELSE pending_since END,"
                        " soon = CASE WHEN pending_seq = claimed_seq THEN 0 ELSE soon END,"
                        " reminded = 0, sent_at = ?,"
                        " due_kind = NULL, claimed_at = NULL, failures = 0, last_error = NULL"
                        " WHERE principal = ? AND claimed_at = ? AND salt = ?",
                        (stamp, principal, stamp, salt),
                    )
            sent += 1
        return sent
