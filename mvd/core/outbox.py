"""Mail from an agent or a person to a person, through MVD (``core.mail.send``, issue 145).

- A mail goes only to the **confirmed address** of an active person, looked up again when it
  is sent; a sender never gives or sees an address.
- It is **plain text** with a one-line subject and at most one https link. MVD opens it with
  a fixed line, Dutch then English, that says who wrote it; everything below the line is the
  sender's, so nobody passes as MVD or as someone else.
- The person's **quiet hours** (:mod:`mvd.core.push`) hold a mail until they end, unless it
  is urgent (``core.push.urgent``).
- **Limit**: :data:`PER_HOUR` mails per sender per person per hour; more are refused.
- When it is sent, the sender must still be active and still hold the right; otherwise the
  mail is dropped, so blocking an agent also stops what it left in the queue.
- The server's loop sends what is due (:meth:`Outbox.deliver_due`). A mail is claimed first
  and sent outside any store transaction; a failed one is tried again with growing pauses, up
  to :data:`MAX_TRIES` times. Once it is sent or dropped its words are blanked.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from urllib.parse import urlsplit

from mvd.core import choices, i18n
from mvd.core.audit import AuditChain
from mvd.core.credentials import Credentials
from mvd.core.identity import Identities, Kind, Principal, Restriction
from mvd.core.permissions import Permissions
from mvd.core.push import MAX_PAUSE, URGENT, quiet_until
from mvd.core.sessions import iso
from mvd.core.standing import StandingOrders
from mvd.core.storage import Migration, Schema, Store

SEND = "core.mail.send"

PER_HOUR = 10
MAX_TRIES = 8
# A round stops starting new mails after this long: the loop also sends wakes and push.
ROUND = timedelta(seconds=20)
# How long the ids of a closed mail are kept (the limit needs an hour).
KEEP = timedelta(days=7)
# Longer than one SMTP session takes with its timeouts, so no second round sends it too.
LEASE = timedelta(minutes=10)
MAX_SUBJECT, MAX_TEXT, MAX_LINK = 150, 5000, 500
_LINK = re.compile(r"https://[A-Za-z0-9.-]+(:\d+)?([/?#][A-Za-z0-9._~!$&'()*+,;=:@/?#%-]*)?")
# Characters that change the reading order: what a decider reads would not be what is sent.
_ACTOR = re.compile(r"\b(?:agent|person):([a-z0-9._-]+)")
_REORDER = re.compile("[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]")

log = logging.getLogger(__name__)

SCHEMA = Schema(
    "outbox",
    (
        Migration(
            1,
            "mail to people that waits to be sent",
            (
                """CREATE TABLE mail_message (
                    id            TEXT PRIMARY KEY,
                    principal     TEXT NOT NULL REFERENCES principal(id),
                    sender        TEXT NOT NULL,
                    sender_name   TEXT NOT NULL,
                    authority     TEXT NOT NULL,
                    subject       TEXT NOT NULL,
                    body          TEXT NOT NULL,
                    link          TEXT NOT NULL,
                    urgent        INTEGER NOT NULL CHECK (urgent IN (0, 1)),
                    created_at    TEXT NOT NULL,
                    due_at        TEXT NOT NULL,
                    state         TEXT NOT NULL CHECK (state IN ('waiting', 'sent', 'dropped')),
                    tries         INTEGER NOT NULL DEFAULT 0,
                    claimed_until TEXT,
                    done_at       TEXT
                ) STRICT""",
                "CREATE INDEX mail_message_due ON mail_message (state, due_at)",
                "CREATE INDEX mail_message_sender ON mail_message (principal, sender, created_at)",
            ),
        ),
    ),
)


class MailRefused(ValueError):
    """A mail that cannot be sent as asked. Never names an address."""


class TooManyMails(MailRefused):
    """The sender's allowance for this person is used up for now."""


def _printable(text: str, what: str) -> str:
    """``text`` with plain line ends; refused when it has other control characters, so what a
    decider reads is what is sent."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n")
    if _REORDER.search(lines) or any(
        c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in lines
    ):
        raise MailRefused(f"the {what} has characters that hide or reorder text")
    return lines


def clean(subject: str, text: str, link: str) -> tuple[str, str, str]:
    """The subject (one line), text and link as they are mailed. Nothing is cut off: what is
    too long is refused, so an approval always shows what goes out."""
    subject = " ".join(_printable(subject, "subject").split())
    text = _printable(text, "text").strip()
    for value, limit, what in ((subject, MAX_SUBJECT, "subject"), (text, MAX_TEXT, "text")):
        if not value:
            raise MailRefused(f"the {what} is empty")
        if len(value) > limit:
            raise MailRefused(f"the {what} has at most {limit} characters")
    if link:
        try:
            good = bool(_LINK.fullmatch(link)) and urlsplit(link).port != 0
        except ValueError:  # a port out of range
            good = False
        if not good or len(link) > MAX_LINK:
            raise MailRefused(f"the link is a plain https link of at most {MAX_LINK} characters")
    return subject, text, link


def _authority(sender: Principal, held: list[str]) -> str:
    """What the sender acts with, to check it again at delivery (never a credential).
    ``held``: the rights it has itself; one it lacks came from an approved proposal, a
    decision on this one mail that stays."""
    limit, standing = sender.restriction, sender.standing
    acting = _ACTOR.search(sender.via) if sender.via is not None else None
    return json.dumps(
        {
            "assignment": sender.assignment,
            "role": sender.role,
            "roles": sender.roles,
            "adds": sender.adds,
            "patterns": None if limit is None else limit.patterns,
            "scope": None if limit is None else limit.scope,
            "order": standing.order if standing else None,
            # Who acts for the sender: on an instruction, or under a standing order.
            "agent": standing.agent if standing else acting[1] if acting else None,
            "held": held,
            "token": sender.token,
            "acts_for": standing is not None or sender.via is not None,
        }
    )


@dataclass(frozen=True)
class _Claim:
    id: str
    principal: str
    sender_name: str
    subject: str
    body: str
    link: str
    tries: int  # this one included
    until: str
    sender: str
    authority: str

    def mail(self) -> tuple[str, str]:
        """The subject and text of the mail. The first word of an actor is who acts."""
        who = self.sender_name
        intro = (i18n.translate("mail.person.intro", lang, who=who) for lang in ("nl", "en"))
        parts = [*intro, "---", self.body, self.link]
        subject = f"{who.split(' ', 1)[0]} via MVD: {self.subject}"
        return subject, "\n\n".join(p for p in parts if p)


class Outbox:
    """The queue of mail to people."""

    def __init__(
        self,
        store: Store,
        identities: Identities,
        permissions: Permissions,
        standing: StandingOrders,
        credentials: Credentials,
        audit: AuditChain,
    ) -> None:
        self._store = store
        self._identities = identities
        self._permissions = permissions
        self._standing = standing
        self._credentials = credentials
        self._audit = audit

    def check(self, to: Principal, mail_works: bool) -> None:
        """Raise when this person cannot get mail. ``mail_works`` is ``credentials.mail``,
        read by the caller before its transaction: the mail settings may be in the vault."""
        if not mail_works:
            raise MailRefused("this server does not send mail")
        if to.kind is not Kind.PERSON or not to.active:
            raise MailRefused("mail goes to an active person only")
        if self._credentials.confirmed_address(to.id) is None:
            raise MailRefused("this person has no confirmed mail address")

    def send(
        self,
        sender: Principal,
        to: Principal,
        subject: str,
        text: str,
        link: str = "",
        urgent: bool = False,
        now: datetime | None = None,
    ) -> dict[str, str]:
        """Put a mail in the queue (the caller checked the rights and :meth:`check`)."""
        subject, text, link = clean(subject, text, link)
        moment = now or datetime.now(UTC)
        needed = (SEND, URGENT) if urgent else (SEND,)
        scope = f"principal:{to.id}"
        held = [a for a in needed if self._permissions.allowed(sender, a, scope)]
        message_id = "mm_" + secrets.token_hex(10)
        with self._store.transaction() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM mail_message WHERE principal = ? AND sender = ?"
                " AND created_at > ?",
                (to.id, sender.id, iso(moment - timedelta(hours=1))),
            ).fetchone()
            if count >= PER_HOUR:
                raise TooManyMails(f"at most {PER_HOUR} mails per hour to one person")
            due = moment if urgent else (quiet_until(conn, to.id, moment) or moment)
            conn.execute(
                "INSERT INTO mail_message (id, principal, sender, sender_name, authority,"
                " subject, body, link, urgent, created_at, due_at, state)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting')",
                (
                    message_id,
                    to.id,
                    sender.id,
                    sender.actor,
                    _authority(sender, held),
                    subject,
                    text,
                    link,
                    int(urgent),
                    iso(moment),
                    iso(due),
                ),
            )
        return {"id": message_id, "outcome": "queued"}

    def _claim(self, moment: datetime) -> _Claim | None:
        """Take the next mail that is due for this round. The try counts from here, so one
        that stops the server is not tried for ever either."""
        stamp, until = iso(moment), iso(moment + LEASE)
        with self._store.unit() as conn:
            while True:
                row = conn.execute(
                    "SELECT id, principal, sender_name, subject, body, link, tries, urgent,"
                    " sender, authority"
                    " FROM mail_message WHERE state = 'waiting' AND due_at <= ?"
                    " AND (claimed_until IS NULL OR claimed_until < ?) ORDER BY due_at LIMIT 1",
                    (stamp, stamp),
                ).fetchone()
                if row is None:
                    return None
                if row[6] >= MAX_TRIES:
                    self._close(conn, row[0], "dropped")
                    self._audit_drop(row[2], row[1], row[0])
                    continue
                # The quiet hours may have started since it was queued (a retry, or a server
                # that was down).
                later = None if row[7] else quiet_until(conn, row[1], moment)
                if later is None:
                    break
                conn.execute(
                    "UPDATE mail_message SET due_at = ?, claimed_until = NULL WHERE id = ?",
                    (iso(later), row[0]),
                )
            conn.execute(
                "UPDATE mail_message SET claimed_until = ?, tries = tries + 1 WHERE id = ?",
                (until, row[0]),
            )
        return _Claim(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            tries=row[6] + 1,
            until=until,
            sender=row[8],
            authority=row[9],
        )

    def _close(self, conn: sqlite3.Connection, message_id: str, state: str) -> None:
        """A mail that is sent or dropped keeps no words."""
        conn.execute(
            "UPDATE mail_message SET state = ?, done_at = ?, claimed_until = NULL,"
            " subject = '', body = '', link = '' WHERE id = ? AND state = 'waiting'",
            (state, iso(datetime.now(UTC)), message_id),
        )
        if state == "dropped":
            log.warning("mail %s dropped", message_id)

    def _audit_drop(self, actor: str, principal: str, message_id: str) -> None:
        """The sender heard "queued"; the audit says that the mail did not go out."""
        target = f"principal:{principal} message={message_id} not sent"
        self._audit.append(actor, SEND, target, "failed")

    def _finish(self, claim: _Claim, state: str) -> None:
        with self._store.unit() as conn:
            self._close(conn, claim.id, state)
            if state == "dropped":
                self._audit_drop(claim.sender_name, claim.principal, claim.id)

    def _again(self, claim: _Claim, moment: datetime) -> None:
        pause = min(timedelta(minutes=2**claim.tries), MAX_PAUSE)
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE mail_message SET due_at = ?, claimed_until = NULL"
                " WHERE id = ? AND claimed_until = ?",
                (iso(moment + pause), claim.id, claim.until),
            )

    def _still_allowed(self, claim: _Claim) -> bool:
        """Whether the sender, as it acted when it sent this, may still send it."""
        sender = self._identities.get(claim.sender)
        if sender is None or not sender.active:
            return False
        had = json.loads(claim.authority)
        if had["acts_for"]:
            name = had["agent"] or ""
            agent = self._identities.get(name) or self._identities.by_name(name)
            if agent is None or not agent.active:
                return False
        if had["order"] is not None:
            order = self._standing.get(had["order"])
            if order is None or not order.live:
                return False
        limit = None
        if had["patterns"] is not None:
            limit = Restriction(tuple(had["patterns"]), had["scope"])
        sender = replace(
            sender,
            restriction=limit,
            assignment=had["assignment"],
            role=had["role"],
            roles=tuple(had["roles"]),
            adds=bool(had.get("adds")),  # not there in a mail from before rights added up
        )
        if (came_in := had.get("token")) is not None:
            with self._store.reading() as conn:
                sender = replace(sender, chosen=choices.narrowed(conn, came_in))
        scope = f"principal:{claim.principal}"
        return all(self._permissions.allowed(sender, action, scope) for action in had["held"])

    def _forget(self, moment: datetime) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "DELETE FROM mail_message WHERE state != 'waiting' AND done_at < ?",
                (iso(moment - KEEP),),
            )

    def deliver_due(self, now: datetime | None = None, limit: int = 100) -> int:
        """Send what is due; returns how many mails went out. The first failure ends the
        round: a mail server that is down must not hold up the server's loop."""
        done = 0
        started = monotonic()
        self._forget(now or datetime.now(UTC))
        for _ in range(limit):
            if monotonic() - started > ROUND.total_seconds():
                break
            moment = now or datetime.now(UTC)
            claim = self._claim(moment)
            if claim is None:
                break
            person = self._identities.get(claim.principal)
            active = person is not None and person.active
            address = self._credentials.confirmed_address(claim.principal) if active else None
            if address is None or not self._still_allowed(claim):
                self._finish(claim, "dropped")
                continue
            try:
                sender = self._credentials.sender
                if sender is None:
                    raise MailRefused("this server does not send mail")
                sender(address, *claim.mail())
            except Exception as exc:  # noqa: BLE001 (logged; tried again)
                log.warning("mail %s not sent: %s", claim.id, type(exc).__name__)
                if claim.tries < MAX_TRIES:
                    self._again(claim, moment)
                else:
                    self._finish(claim, "dropped")
                break
            self._finish(claim, "sent")
            done += 1
        return done
