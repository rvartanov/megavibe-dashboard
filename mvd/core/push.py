"""Push messages to people (ADR 0014): MVD as an installed app on a phone or computer, and a
short ping from an agent or a person that arrives there.

- A **device** is a browser's push subscription for one signed-in person: the push
  service's address, the browser's key and secret, a name and when it was last reached. Only
  the big platform push services are accepted as addresses, so MVD never posts to an address
  of someone's choosing. A device the push service reports gone is removed.
- A **message** has a title, a short text and a link into MVD; details stay behind sign-in.
  ``core.push.send`` puts it in the queue; the server's loop (:meth:`Push.deliver_due`) sends
  what is due, encrypted to every device of the person (:mod:`mvd.core.webpush`).
- **Quiet hours** per person (default 23:00 to 08:00 in their time zone): a message waits
  until they end, unless it is urgent (``core.push.urgent``).
- **Limits**: at most :data:`PER_HOUR` messages per sender per person per hour; past that one
  "more waiting" message per hour, the rest is dropped.
- **Mail is the fallback**: with no device, or when every device failed
  :data:`MAX_TRIES` times, the message goes by mail when the person has a confirmed address.
  A mail that fails is tried again, up to :data:`MAIL_TRIES` times.
- An **event** (:meth:`Push.event`) is a message MVD sends itself when something happens for
  a person: a mention, a task, a case, a monitoring problem. It has a fixed title, a name and
  a link, never the text someone wrote. Events within :data:`BUNDLE`, or in the same quiet
  hours, become one message; past :data:`PER_HOUR` messages they wait together, so none is
  lost. An urgent event goes at once, on its own.
- A **choice** per person and kind of event (:data:`EVENTS`): push, mail, both or none.
  Security notices (:meth:`Push.from_system`) follow no choice.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mvd.core import i18n, webpush
from mvd.core.identity import Identities, Kind, Principal
from mvd.core.posting import post_status
from mvd.core.storage import Migration, Schema, Store

log = logging.getLogger(__name__)

SEND = "core.push.send"
URGENT = "core.push.urgent"

PER_HOUR = 10
MAX_DEVICES = 10
MAX_TRIES = 3
MAIL_TRIES = 5
MAX_PAUSE = timedelta(hours=1)
LEASE = timedelta(minutes=5)  # longer than ten slow devices and a mail take
TIMEOUT = 10.0  # seconds for one send, from the name lookup to the status
TTL_SECONDS = 24 * 3600
MAX_TITLE, MAX_TEXT, MAX_LINK, MAX_NAME = 100, 500, 300, 60
MAX_SUBJECT = 200
DEFAULT_QUIET = ("23:00", "08:00")
DEFAULT_ZONE = "UTC"
# The push services of the platforms (Apple, Google, Mozilla, Microsoft): a device address
# must be one of these hosts or below them.
PUSH_HOSTS = (
    "push.apple.com",
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "notify.windows.com",
)
# How long an event waits for others to share its message.
BUNDLE = timedelta(seconds=30)
# How long MVD remembers that a person was told about an event (``ref``).
KEEP_TOLD = timedelta(days=180)
# The kinds of event a person chooses a way for, with the way while nothing is chosen:
# ``both`` where MVD already sent a mail of its own before there was push.
WAYS = ("push", "mail", "both", "none")
EVENTS = {
    "approval": "both",
    "mention": "push",
    "task": "push",
    "case": "push",
    "monitoring": "both",
    "message": "push",  # from an agent or a person through ``core.push.send``
}
_CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_LINK = re.compile(r"(#/|/)[A-Za-z0-9._~!$&'()*+,;=:@/?#%-]*")

SCHEMA = Schema(
    "push",
    (
        Migration(
            1,
            "push devices, quiet hours and the message queue",
            (
                """CREATE TABLE push_device (
                    id          TEXT PRIMARY KEY,
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    endpoint    TEXT NOT NULL UNIQUE,
                    p256dh      TEXT NOT NULL,
                    auth        TEXT NOT NULL,
                    name        TEXT NOT NULL,
                    created_at  TEXT NOT NULL,
                    last_ok_at  TEXT,
                    failures    INTEGER NOT NULL DEFAULT 0
                ) STRICT""",
                "CREATE INDEX push_device_principal ON push_device (principal)",
                """CREATE TABLE push_quiet (
                    principal   TEXT PRIMARY KEY REFERENCES principal(id),
                    quiet_from  TEXT,
                    quiet_to    TEXT,
                    time_zone   TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE push_message (
                    id            TEXT PRIMARY KEY,
                    principal     TEXT NOT NULL REFERENCES principal(id),
                    sender        TEXT NOT NULL,
                    kind          TEXT NOT NULL CHECK (kind IN ('message', 'more')),
                    title         TEXT NOT NULL,
                    body          TEXT NOT NULL,
                    link          TEXT NOT NULL,
                    urgent        INTEGER NOT NULL CHECK (urgent IN (0, 1)),
                    created_at    TEXT NOT NULL,
                    due_at        TEXT NOT NULL,
                    state         TEXT NOT NULL
                                  CHECK (state IN ('waiting', 'sent', 'mailed', 'dropped')),
                    tries         INTEGER NOT NULL DEFAULT 0,
                    claimed_until TEXT,
                    done_at       TEXT
                ) STRICT""",
                "CREATE INDEX push_message_due ON push_message (state, due_at)",
                "CREATE INDEX push_message_sender ON push_message (principal, sender, created_at)",
            ),
        ),
        Migration(
            2,
            "a choice per kind of event, and events in one message",
            (
                """CREATE TABLE push_choice (
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    event       TEXT NOT NULL,
                    way         TEXT NOT NULL CHECK (way IN ('push', 'mail', 'both', 'none')),
                    PRIMARY KEY (principal, event)
                ) STRICT""",
                # The events a person was already told about, so a retry never tells twice.
                """CREATE TABLE push_told (
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    ref         TEXT NOT NULL,
                    at          TEXT NOT NULL,
                    PRIMARY KEY (principal, ref)
                ) STRICT""",
                # push: to the devices, by mail when none takes it; push_only: a mail goes
                # anyway, so no fallback; mail: by mail only.
                "ALTER TABLE push_message ADD COLUMN way TEXT NOT NULL DEFAULT 'push'"
                " CHECK (way IN ('push', 'push_only', 'mail'))",
                # The events in this message as JSON; NULL for a message with its own text.
                "ALTER TABLE push_message ADD COLUMN bundle TEXT",
            ),
        ),
    ),
)

# Posts one encrypted message: (url, headers, body) -> HTTP status code.
Poster = Callable[[str, Mapping[str, str], bytes], int]
# Mails a message to a person: (principal id, title, text, absolute link) -> True when
# sent, None when there is no way to mail them (no address, no mail set up), False when
# the attempt failed and a later one may work.
Mailer = Callable[[str, str, str, str], bool | None]


def http_post(url: str, headers: Mapping[str, str], body: bytes) -> int:
    return post_status(url, seconds=TIMEOUT, headers=headers, content=body)


# MVD itself as the sender of its own messages (approvals, problems).
SYSTEM_SENDER = Principal(id="system:mvd", name="MVD", kind=Kind.AGENT, active=True)
# Events have a sender of their own, so they never use up the limit of the security notices.
EVENT_SENDER = "system:mvd/event"


class PushError(ValueError):
    """A device, setting or message that cannot be accepted as asked."""


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


def both(key: str, **values: object) -> str:
    """A text MVD writes itself, Dutch then English: a push message has no language of its
    own, like MVD's mails."""
    return f"{i18n.translate(key, 'nl', **values)} / {i18n.translate(key, 'en', **values)}"


def _bundle_texts(bundle: Mapping[str, Any]) -> tuple[str, str]:
    """Title and text of a message for one or more events: the one event's own words, or
    how many there are of each kind."""
    counts: dict[str, int] = bundle["counts"]
    total = sum(counts.values())
    if bundle["key"]:
        subject = str(bundle["subject"]) or both("push.event.open")
        return both(str(bundle["key"])), subject if total == 1 else f"{subject} ({total}x)"

    def kinds(language: str) -> str:
        return ", ".join(
            f"{i18n.translate('push.kind.' + e, language)}: {counts[e]}"
            for e in EVENTS
            if e in counts
        )

    return both("push.event.several", count=total), f"{kinds('nl')} / {kinds('en')}"


def check_endpoint(endpoint: str) -> str:
    """The device address, when it is an https address of a known push service."""
    try:
        parts = urlsplit(endpoint)
        _ = parts.port
    except ValueError:  # such as a bracket that is never closed, or a port that is no number
        parts = urlsplit("")
    host = (parts.hostname or "").lower()
    if (
        len(endpoint) > 1000
        or parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)
    ):
        raise PushError("the device address is not one of a known push service")
    return endpoint


def check_link(link: str) -> str:
    """A link inside MVD: ``#/...`` or ``/...``, never another site."""
    if not link:
        return "#/"
    if len(link) > MAX_LINK or not _LINK.fullmatch(link) or link.startswith("//"):
        raise PushError("the link must point inside MVD (#/... or /...)")
    return link


def check_zone(zone: str) -> str:
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise PushError("unknown time zone") from exc
    return zone


def _clean(text: str, limit: int, what: str) -> str:
    cleaned = " ".join(str(text).split())
    if not cleaned:
        raise PushError(f"the {what} is empty")
    return cleaned[:limit]


def quiet_end(
    moment: datetime, quiet_from: str | None, quiet_to: str | None, zone: str
) -> datetime | None:
    """When the quiet hours around ``moment`` end, always later than ``moment``; None when
    ``moment`` is not in them."""
    if not quiet_from or not quiet_to or quiet_from == quiet_to:
        return None
    local = moment.astimezone(ZoneInfo(zone))
    start, end = time.fromisoformat(quiet_from), time.fromisoformat(quiet_to)
    now = local.time()
    inside = start <= now or now < end if start > end else start <= now < end
    if not inside:
        return None
    day = local.date() if now < end else local.date() + timedelta(days=1)
    ends = [
        # The hour the clock repeats in autumn has every time twice: take the first to come.
        datetime.combine(day, end.replace(fold=fold), tzinfo=local.tzinfo).astimezone(UTC)
        for fold in (0, 1)
    ]
    return min((e for e in ends if e > moment), default=None)


def quiet_until(conn: sqlite3.Connection, principal: str, moment: datetime) -> datetime | None:
    """When the person's quiet hours around ``moment`` end, or None outside them."""
    quiet = conn.execute(
        "SELECT quiet_from, quiet_to, time_zone FROM push_quiet WHERE principal = ?",
        (principal,),
    ).fetchone()
    start, end, zone = quiet or (*DEFAULT_QUIET, DEFAULT_ZONE)
    return quiet_end(moment, start, end, zone)


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    created_at: str
    last_ok_at: str | None
    failures: int

    def json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "last_ok_at": self.last_ok_at,
            "failures": self.failures,
        }


class Push:
    """Devices, quiet hours and the queue. ``seed`` is a 32-byte secret the server key is
    derived from; ``base`` is MVD's own https origin, for links and the VAPID contact."""

    def __init__(self, store: Store, identities: Identities, seed: bytes, base: str | None) -> None:
        self._store = store
        self._identities = identities
        self._base = (base or "").rstrip("/")
        self._vapid = webpush.Vapid(webpush.server_key(seed), self._base or "https://localhost")
        self.poster: Poster = http_post  # how messages go out; tests replace it

    @property
    def enabled(self) -> bool:
        """Push needs an https origin: a browser subscribes only on a secure page."""
        return self._base.startswith("https://")

    @property
    def public_key(self) -> str:
        return self._vapid.public_key

    # Devices --------------------------------------------------------------------------

    def add_device(
        self,
        who: Principal,
        endpoint: str,
        p256dh: str,
        auth: str,
        name: str,
        time_zone: str | None = None,
    ) -> Device:
        """Add (or renew) this browser as a device of ``who``. The browser's time zone sets
        the person's quiet hours zone the first time."""
        if who.kind is not Kind.PERSON:
            raise PushError("only people have devices")
        check_endpoint(endpoint)
        try:
            webpush.load_public(webpush.unb64url(p256dh))
            if len(webpush.unb64url(auth)) != 16:
                raise PushError("the browser auth secret must be 16 bytes")
        except webpush.WebPushError as exc:
            raise PushError(str(exc)) from None
        label = _clean(name or "device", MAX_NAME, "name")
        zone = check_zone(time_zone) if time_zone else None
        now = _iso(datetime.now(UTC))
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT id, principal FROM push_device WHERE endpoint = ?", (endpoint,)
            ).fetchone()
            if row is not None and row[1] != who.id:
                # The same browser signed in as someone else: it is theirs now.
                conn.execute("DELETE FROM push_device WHERE id = ?", (row[0],))
                row = None
            if row is None:
                (count,) = conn.execute(
                    "SELECT COUNT(*) FROM push_device WHERE principal = ?", (who.id,)
                ).fetchone()
                if count >= MAX_DEVICES:
                    raise PushError(f"at most {MAX_DEVICES} devices per person")
                device_id = "pd_" + secrets.token_hex(8)
                conn.execute(
                    "INSERT INTO push_device (id, principal, endpoint, p256dh, auth, name,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (device_id, who.id, endpoint, p256dh, auth, label, now),
                )
            else:
                device_id = str(row[0])
                conn.execute(
                    "UPDATE push_device SET p256dh = ?, auth = ?, name = ?, failures = 0"
                    " WHERE id = ?",
                    (p256dh, auth, label, device_id),
                )
            if zone:
                conn.execute(
                    "INSERT INTO push_quiet (principal, quiet_from, quiet_to, time_zone)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (principal) DO NOTHING",
                    (who.id, *DEFAULT_QUIET, zone),
                )
        found = self._device(who.id, device_id)
        if found is None:  # removed by another request in between
            raise PushError("the device could not be kept")
        return found

    def devices(self, who: Principal) -> list[Device]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, name, created_at, last_ok_at, failures FROM push_device"
                " WHERE principal = ? ORDER BY created_at",
                (who.id,),
            ).fetchall()
        return [Device(r[0], r[1], r[2], r[3], int(r[4])) for r in rows]

    def _device(self, principal_id: str, device_id: str) -> Device | None:
        with self._store.reading() as conn:
            r = conn.execute(
                "SELECT id, name, created_at, last_ok_at, failures FROM push_device"
                " WHERE principal = ? AND id = ?",
                (principal_id, device_id),
            ).fetchone()
        return Device(r[0], r[1], r[2], r[3], int(r[4])) if r else None

    def remove_device(self, who: Principal, device_id: str) -> bool:
        with self._store.transaction() as conn:
            gone = conn.execute(
                "DELETE FROM push_device WHERE principal = ? AND id = ?", (who.id, device_id)
            ).rowcount
        return bool(gone)

    def test(self, who: Principal, device_id: str, poster: Poster | None = None) -> bool:
        """Send a test message to one own device now; whether the push service took it."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, endpoint, p256dh, auth FROM push_device WHERE principal = ? AND id = ?",
                (who.id, device_id),
            ).fetchone()
        if row is None:
            raise PushError("no such device")
        title, text = "MVD", both("push.message.test")
        return self._post(row, title, text, "#/push", urgent=True, poster=poster or self.poster)

    # Quiet hours ----------------------------------------------------------------------

    def quiet(self, who: Principal) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT quiet_from, quiet_to, time_zone FROM push_quiet WHERE principal = ?",
                (who.id,),
            ).fetchone()
        if row is None:
            return {"from": DEFAULT_QUIET[0], "to": DEFAULT_QUIET[1], "time_zone": DEFAULT_ZONE}
        return {"from": row[0], "to": row[1], "time_zone": row[2]}

    def set_quiet(
        self, who: Principal, quiet_from: str | None, quiet_to: str | None, time_zone: str
    ) -> dict[str, Any]:
        """Set the quiet hours (both None: none)."""
        if (quiet_from is None) != (quiet_to is None):
            raise PushError("give both the start and the end of the quiet hours, or neither")
        for clock in (quiet_from, quiet_to):
            if clock is not None and not _CLOCK.fullmatch(clock):
                raise PushError("a time is HH:MM")
        check_zone(time_zone)
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO push_quiet (principal, quiet_from, quiet_to, time_zone)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (principal) DO UPDATE SET"
                " quiet_from = excluded.quiet_from, quiet_to = excluded.quiet_to,"
                " time_zone = excluded.time_zone",
                (who.id, quiet_from, quiet_to, time_zone),
            )
        return self.quiet(who)

    # Choices --------------------------------------------------------------------------

    def _choice(self, conn: sqlite3.Connection, principal_id: str, event: str) -> str:
        row = conn.execute(
            "SELECT way FROM push_choice WHERE principal = ? AND event = ?", (principal_id, event)
        ).fetchone()
        return str(row[0]) if row else EVENTS[event]

    def choices(self, who: Principal) -> list[dict[str, str]]:
        """Per kind of event how ``who`` is told, in a fixed order."""
        with self._store.reading() as conn:
            return [{"event": e, "way": self._choice(conn, who.id, e)} for e in EVENTS]

    def set_choice(self, who: Principal, event: str, way: str) -> None:
        if event not in EVENTS:
            raise PushError("unknown kind of event")
        if way not in WAYS:
            raise PushError("a way is push, mail, both or none")
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO push_choice (principal, event, way) VALUES (?, ?, ?)"
                " ON CONFLICT (principal, event) DO UPDATE SET way = excluded.way",
                (who.id, event, way),
            )

    def ways(self, principal_id: str, event: str, *, always: bool = False) -> tuple[bool, bool]:
        """Whether an event of this kind goes to the person by push and by mail. Without a
        device what would be pushed is mailed. ``always``: too urgent for one way only or
        for none, so a mail goes along with the push."""
        with self._store.reading() as conn:
            way = self._choice(conn, principal_id, event)
        if always and way != "mail":
            way = "both"
        push = way in ("push", "both") and self.has_devices(principal_id)
        return push, way in ("mail", "both") or (way == "push" and not push)

    def told(self, ref: str, principal_id: str | None = None) -> bool:
        """Whether this person, or anyone, was told of ``ref``."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM push_told WHERE ref = ? AND (? IS NULL OR principal = ?) LIMIT 1",
                (ref, principal_id, principal_id),
            ).fetchone()
        return row is not None

    def last_told(self, principal_id: str, prefix: str) -> str | None:
        """The newest ``ref`` with this beginning that this person was told of."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT ref FROM push_told WHERE principal = ? AND substr(ref, 1, ?) = ?"
                " ORDER BY at DESC, rowid DESC LIMIT 1",
                (principal_id, len(prefix), prefix),
            ).fetchone()
        return None if row is None else str(row[0])

    def mark_told(self, principal_id: str, ref: str, now: datetime | None = None) -> None:
        """For a caller that told the person itself, such as with a mail of its own."""
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO push_told (principal, ref, at) VALUES (?, ?, ?)"
                " ON CONFLICT DO NOTHING",
                (principal_id, ref, _iso(now or datetime.now(UTC))),
            )

    def quiet_now(self, principal_id: str, now: datetime) -> bool:
        with self._store.reading() as conn:
            return quiet_until(conn, principal_id, now) is not None

    # Sending --------------------------------------------------------------------------

    def recipient(self, name_or_id: str) -> Principal:
        """The active person a message goes to, by name or id."""
        person = self._identities.get(name_or_id) or self._identities.by_name(name_or_id)
        if person is None or person.kind is not Kind.PERSON or not person.active:
            raise PushError("messages go to an active person only")
        return person

    def has_devices(self, principal_id: str) -> bool:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM push_device WHERE principal = ? LIMIT 1", (principal_id,)
            ).fetchone()
        return row is not None

    def from_system(
        self,
        to: Principal,
        title: str,
        text: str,
        link: str = "",
        urgent: bool = False,
        *,
        mailed: bool = False,
    ) -> dict[str, str]:
        """A message MVD itself sends (an approval that waits, a security notice): no grant,
        the same limits, as sender ``system:mvd``, and no choice of the person. ``mailed``:
        the caller sends a mail of its own, so this one never falls back to mail."""
        return self.send(SYSTEM_SENDER, to, title, text, link, urgent, mailed=mailed)

    def event(
        self,
        to: Principal,
        event: str,
        key: str,
        link: str,
        subject: str = "",
        *,
        ref: str = "",
        urgent: bool = False,
        always: bool = False,
        mailed: bool = False,
        now: datetime | None = None,
    ) -> str:
        """Tell a person that something happened for them, the way they chose for this kind
        (:data:`EVENTS`). ``key`` is the catalogue text of the title; ``subject`` a name (who
        or what), never text someone wrote. With ``ref`` the person hears about it once.
        ``always``: too urgent to leave out (:meth:`ways`). ``mailed``: the caller sends its
        own mail when :meth:`ways` says so. Joins the transaction around it. Returns
        ``queued``, ``off`` (nothing to send), ``told`` (this ``ref`` before) or
        ``skipped`` (not an active person)."""
        if event not in EVENTS:
            raise PushError("unknown kind of event")
        clean_link = check_link(link)
        name = " ".join(subject.split())[:MAX_SUBJECT]
        both(key)  # a missing text fails here, not in the queue
        if to.kind is not Kind.PERSON or not to.active:
            return "skipped"
        moment = now or datetime.now(UTC)
        with self._store.unit() as conn:
            push, mail = self.ways(to.id, event, always=always)
            rows = [w for w, on in (("push_only" if mail else "push", push), ("mail", mail)) if on]
            if mailed and mail:
                rows.remove("mail")
            if not rows:
                return "off"
            if ref:
                new = conn.execute(
                    "INSERT INTO push_told (principal, ref, at) VALUES (?, ?, ?)"
                    " ON CONFLICT DO NOTHING",
                    (to.id, ref, _iso(moment)),
                ).rowcount
                if not new:
                    return "told"
                conn.execute("DELETE FROM push_told WHERE at < ?", (_iso(moment - KEEP_TOLD),))
            for way in rows:
                self._bundle(conn, to.id, way, event, key, name, clean_link, urgent, moment)
        return "queued"

    def _bundle(
        self,
        conn: sqlite3.Connection,
        principal_id: str,
        way: str,
        event: str,
        key: str,
        subject: str,
        link: str,
        urgent: bool,
        moment: datetime,
    ) -> None:
        """Add an event to the message that still waits for this person, or start one."""
        waiting = None
        if not urgent:
            waiting = conn.execute(
                "SELECT id, bundle, link FROM push_message WHERE principal = ? AND sender = ?"
                " AND (way = 'mail') = ? AND state = 'waiting' AND urgent = 0 AND tries = 0"
                " AND claimed_until IS NULL AND bundle IS NOT NULL ORDER BY created_at LIMIT 1",
                (principal_id, EVENT_SENDER, way == "mail"),
            ).fetchone()
        if waiting is not None:
            bundle = json.loads(waiting[1])
            bundle["counts"][event] = bundle["counts"].get(event, 0) + 1
            if (bundle["key"], bundle["subject"]) != (key, subject) or waiting[2] != link:
                bundle["key"] = bundle["subject"] = ""
            title, text = _bundle_texts(bundle)
            conn.execute(
                "UPDATE push_message SET bundle = ?, title = ?, body = ?, link = ?,"
                # One event without a mail of its own: the whole message may fall back to mail.
                " way = CASE WHEN way = 'push_only' THEN ? ELSE way END WHERE id = ?",
                (
                    json.dumps(bundle),
                    title,
                    text,
                    link if waiting[2] == link else "#/",
                    way,
                    waiting[0],
                ),
            )
            return
        bundle = {"key": key, "subject": subject, "counts": {event: 1}}
        title, text = _bundle_texts(bundle)
        due = moment
        if not urgent:
            due += BUNDLE
            # At the limit the next message waits until the oldest of this hour is an hour old.
            recent = conn.execute(
                "SELECT created_at FROM push_message WHERE principal = ? AND sender = ?"
                " AND (way = 'mail') = ? AND urgent = 0 AND created_at > ? ORDER BY created_at DESC"
                " LIMIT 1 OFFSET ?",
                (
                    principal_id,
                    EVENT_SENDER,
                    way == "mail",
                    _iso(moment - timedelta(hours=1)),
                    PER_HOUR - 1,
                ),
            ).fetchone()
            if recent is not None:
                due = max(due, _parse(recent[0]) + timedelta(hours=1))
            due = quiet_until(conn, principal_id, due) or due
        self._insert(
            conn,
            principal_id,
            EVENT_SENDER,
            "message",
            title,
            text,
            link,
            urgent,
            moment,
            due,
            way,
            json.dumps(bundle),
        )

    @staticmethod
    def _insert(
        conn: sqlite3.Connection,
        principal_id: str,
        sender: str,
        kind: str,
        title: str,
        text: str,
        link: str,
        urgent: bool,
        moment: datetime,
        due: datetime,
        way: str,
        bundle: str | None = None,
    ) -> str:
        message_id = "pm_" + secrets.token_hex(10)
        conn.execute(
            "INSERT INTO push_message (id, principal, sender, kind, title, body, link, urgent,"
            " created_at, due_at, state, way, bundle)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?)",
            (
                message_id,
                principal_id,
                sender,
                kind,
                title,
                text,
                link,
                int(urgent),
                _iso(moment),
                _iso(due),
                way,
                bundle,
            ),
        )
        return message_id

    def sent_by_system(self, principal_id: str, link: str) -> bool:
        """Whether MVD itself already queued a message with this link for this person."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM push_message WHERE principal = ? AND sender = ? AND link = ?"
                " LIMIT 1",
                (principal_id, SYSTEM_SENDER.id, link),
            ).fetchone()
        return row is not None

    def send(
        self,
        sender: Principal,
        to: Principal,
        title: str,
        text: str,
        link: str = "",
        urgent: bool = False,
        now: datetime | None = None,
        *,
        mailed: bool = False,
    ) -> dict[str, str]:
        """Put a message in the queue (the caller checked ``core.push.send``, and
        ``core.push.urgent`` when urgent). Returns its id and ``queued``, ``limited`` (the
        one "more waiting" message of this hour went instead), ``dropped``, or ``off`` when
        the person chose to get no messages from agents and people."""
        if to.kind is not Kind.PERSON or not to.active:
            raise PushError("messages go to an active person only")
        clean_title = _clean(title, MAX_TITLE, "title")
        clean_text = _clean(text, MAX_TEXT, "text")
        clean_link = check_link(link)
        moment = now or datetime.now(UTC)
        hour_ago = _iso(moment - timedelta(hours=1))
        with self._store.unit() as conn:
            ways = ["push_only" if mailed else "push"]
            if sender.id != SYSTEM_SENDER.id:
                push, mail = self.ways(to.id, "message")
                ways = [
                    w for w, on in (("push_only" if mail else "push", push), ("mail", mail)) if on
                ]
                if not ways:
                    return {"id": "", "outcome": "off"}
            # A message by push and by mail is two rows, and counts once.
            (count,) = conn.execute(
                "SELECT MAX(COUNT(*) FILTER (WHERE way = 'mail'),"
                " COUNT(*) FILTER (WHERE way <> 'mail')) FROM push_message"
                " WHERE principal = ? AND sender = ? AND kind = 'message' AND created_at > ?",
                (to.id, sender.id, hour_ago),
            ).fetchone()
            kind, outcome = "message", "queued"
            if count >= PER_HOUR:
                (more,) = conn.execute(
                    "SELECT COUNT(*) FROM push_message WHERE principal = ? AND sender = ?"
                    " AND kind = 'more' AND created_at > ?",
                    (to.id, sender.id, hour_ago),
                ).fetchone()
                if more:
                    return {"id": "", "outcome": "dropped"}
                kind, outcome = "more", "limited"
                clean_title = sender.name[:MAX_TITLE]
                clean_text = both("push.message.more")
                clean_link = "#/"
            due = moment if urgent else (quiet_until(conn, to.id, moment) or moment)
            ids = [
                self._insert(
                    conn,
                    to.id,
                    sender.id,
                    kind,
                    clean_title,
                    clean_text,
                    clean_link,
                    urgent,
                    moment,
                    due,
                    way,
                )
                for way in ways
            ]
        return {"id": ids[0], "outcome": outcome}

    def _url(self, link: str) -> str:
        """The absolute address of a link inside MVD."""
        return f"{self._base}/{link}" if link.startswith("#") else self._base + link

    def _payload(self, title: str, text: str, link: str) -> bytes:
        """Declarative Web Push (shown by the system even without the service worker),
        which the service worker also reads."""
        body = {
            "web_push": 8030,
            "notification": {"title": title, "body": text, "navigate": self._url(link)},
        }
        return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()

    def _post(
        self,
        row: sqlite3.Row | tuple[Any, ...],
        title: str,
        text: str,
        link: str,
        *,
        urgent: bool,
        poster: Poster,
    ) -> bool:
        device_id, endpoint, p256dh, auth = row[0], row[1], row[2], row[3]
        try:
            body = webpush.encrypt(
                self._payload(title, text, link),
                webpush.unb64url(p256dh),
                webpush.unb64url(auth),
            )
            status = poster(
                endpoint,
                {
                    "authorization": self._vapid.header(endpoint),
                    "content-encoding": "aes128gcm",
                    "content-type": "application/octet-stream",
                    "ttl": str(TTL_SECONDS),
                    "urgency": "high" if urgent else "normal",
                },
                body,
            )
        except Exception:  # noqa: BLE001 (a network or key failure counts as a failed try)
            status = 0
        with self._store.transaction() as conn:
            if status in (404, 410):
                conn.execute("DELETE FROM push_device WHERE id = ?", (device_id,))
            elif 200 <= status < 300:
                conn.execute(
                    "UPDATE push_device SET last_ok_at = ?, failures = 0 WHERE id = ?",
                    (_iso(datetime.now(UTC)), device_id),
                )
            else:
                conn.execute(
                    "UPDATE push_device SET failures = failures + 1 WHERE id = ?", (device_id,)
                )
        return 200 <= status < 300

    def _claim(self, moment: datetime) -> tuple[Any, ...] | None:
        stamp = _iso(moment)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT id, principal, title, body, link, urgent, tries, way FROM push_message"
                " WHERE state = 'waiting' AND due_at <= ?"
                " AND (claimed_until IS NULL OR claimed_until < ?) ORDER BY due_at LIMIT 1",
                (stamp, stamp),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE push_message SET claimed_until = ? WHERE id = ?",
                (_iso(moment + LEASE), row[0]),
            )
        return tuple(row)

    def _finish(self, message_id: str, state: str) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE push_message SET state = ?, done_at = ?, claimed_until = NULL WHERE id = ?",
                (state, _iso(datetime.now(UTC)), message_id),
            )

    def deliver_due(
        self,
        poster: Poster | None = None,
        mailer: Mailer | None = None,
        now: datetime | None = None,
        limit: int = 100,
    ) -> int:
        """Send what is due; returns how many messages reached a device or went by mail."""
        poster = poster or self.poster
        done = 0
        for _ in range(limit):
            moment = now or datetime.now(UTC)
            claim = self._claim(moment)
            if claim is None:
                break
            message_id, principal, title, text, link, urgent, tries, way = claim
            if not urgent:
                # Quiet hours may have started since the message was queued (a retry, or a
                # server that was down): wait for them to end.
                with self._store.transaction() as conn:
                    later = quiet_until(conn, principal, moment)
                    if later is not None:
                        conn.execute(
                            "UPDATE push_message SET due_at = ?, claimed_until = NULL WHERE id = ?",
                            (_iso(later), message_id),
                        )
                if later is not None:
                    continue
            with self._store.reading() as conn:
                devices = conn.execute(
                    "SELECT id, endpoint, p256dh, auth FROM push_device WHERE principal = ?",
                    (principal,),
                ).fetchall()
            if way == "mail":
                devices = []
            reached = [
                self._post(d, title, text, link, urgent=bool(urgent), poster=poster)
                for d in devices
            ]
            if any(reached):
                self._finish(message_id, "sent")
                done += 1
                continue
            if devices and tries + 1 < MAX_TRIES:
                self._again(message_id, moment, tries)
                continue
            mailed: bool | None = None
            if mailer is not None and way != "push_only":
                try:
                    mailed = mailer(principal, title, text, self._url(link))
                except Exception:  # noqa: BLE001 (a mail failure must not stop the queue)
                    mailed = False
            if mailed is False and tries + 1 < MAX_TRIES + MAIL_TRIES:
                self._again(message_id, moment, tries)
                continue
            if not mailed and way != "push_only":
                log.warning("push message %s reached no device and no mail address", message_id)
            self._finish(message_id, "mailed" if mailed else "dropped")
            done += int(bool(mailed))
        return done

    def _again(self, message_id: str, moment: datetime, tries: int) -> None:
        """Try this message again later, waiting longer each time (at most an hour)."""
        pause = min(timedelta(minutes=2 ** (tries + 1)), MAX_PAUSE)
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE push_message SET tries = tries + 1, due_at = ?,"
                " claimed_until = NULL WHERE id = ?",
                (_iso(moment + pause), message_id),
            )
