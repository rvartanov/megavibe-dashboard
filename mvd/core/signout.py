"""Back-channel sign-out (ADR 0005 decision 5; OpenID Connect Back-Channel Logout 1.0): when a
sign-in to a service ends in MVD, the service gets a signed logout token at the address it
was registered with (``logout_uri``).

:meth:`SignOuts.run` is one round of the server's loop:

- **Watch.** Every sign-in a service holds is compared with what it rests on. It has ended
  when the MVD session was ended (signed out, replaced by a new sign-in in that browser, or
  ended by a changed password or a removed passkey), its token was revoked, the person was
  disabled, the person lost ``core.service.use`` on the service, the service was disabled, or
  MVD ended the sign-in itself (a code or refresh token used twice). Looking at the outcome,
  not at each place that can cause it, means that no path is forgotten and that signing out
  never waits for a service. A session that only goes idle or runs out is not a sign-out:
  the service's own session ends at its next renewal, within the hour. Such a session is
  still watched for about a day.
- **Queue.** What ended goes into ``oidc_logout`` in the same transaction that ends the
  sign-in here: one message per service, person and MVD session.
- **Deliver.** One message at a time is claimed with a lease (as in :mod:`mvd.core.wake`),
  posted outside any transaction with a token signed for this try, and closed. A passing
  problem (no connection, 429, 5xx) is tried again after 1, 2, 4, 8 and 16 minutes; any other
  answer is final, as the specification asks. A service that fails gets nothing more in that
  round, so one dead service cannot hold up the others.

Where MVD posts: only to the https address that someone with ``core.service.manage``
registered; no redirects, a short timeout, and the answer's body is never read. Services of
the estate may live on private addresses, so an address is not refused for being private.
The certificate is always checked. The audit log gets one line per message, when it arrived or
when MVD gave up, never with a token, a session id or the address.
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from mvd.core.audit import AuditChain
from mvd.core.identity import Identities
from mvd.core.oidc import OIDC, USE_ACTION, service_scope
from mvd.core.permissions import Permissions
from mvd.core.storage import Store

ACTION = "core.service.sign_out"
ACTOR = "system:oidc"
SCHEME = "https://"
TIMEOUT = 5.0
LEASE = timedelta(minutes=2)
MAX_TRIES = 6
FIRST_PAUSE = timedelta(minutes=1)
KEEP_DAYS = 7
BATCH = 100
RETRY_STATUS = frozenset({408, 425, 429})


class Refused(Exception):
    """The service did not take the message; ``retry`` when trying again may help. The text
    is safe for the audit log."""

    def __init__(self, reason: str, *, retry: bool) -> None:
        super().__init__(reason)
        self.retry = retry


# Sends one logout token: (address, token) -> None, or raises.
Sender = Callable[[str, str], None]


def http_send(url: str, token: str) -> None:
    """POST the token as a form; the specification names 200 (and 204) as success."""
    if not url.startswith(SCHEME):
        raise Refused("not an https address", retry=False)
    with httpx.stream(
        "POST", url, data={"logout_token": token}, timeout=TIMEOUT, follow_redirects=False
    ) as response:
        status = response.status_code
    if not 200 <= status < 300:
        raise Refused(f"HTTP {status}", retry=status >= 500 or status in RETRY_STATUS)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


class SignOuts:
    """The watch on service sign-ins and the queue of logout messages."""

    def __init__(
        self,
        store: Store,
        identities: Identities,
        permissions: Permissions,
        oidc: OIDC,
        audit: AuditChain,
        send: Sender = http_send,
    ) -> None:
        self._store = store
        self._identities = identities
        self._permissions = permissions
        self._oidc = oidc
        self._audit = audit
        self.send = send

    def run(self, now: datetime | None = None) -> int:
        """One round: queue what ended, send what is due; returns how many arrived."""
        self._queue_ended(now or datetime.now(UTC))
        return self._deliver(now)

    # -- watch and queue ------------------------------------------------------------

    def _queue_ended(self, now: datetime) -> None:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT g.id, g.client_id, g.principal, g.issuer, g.sid, g.revoked_at, s.name,"
                " s.disabled_at, w.token, w.expires_at, w.ended_at, t.revoked_at"
                " FROM web_session w JOIN oidc_grant g ON g.session_hash = w.hash"
                " JOIN oidc_service s ON s.client_id = g.client_id"
                " JOIN token t ON t.id = w.token"
                " WHERE g.logout_at IS NULL AND s.logout_uri IS NOT NULL"
                # A code the service never exchanged gave it no sign-in to end.
                " AND EXISTS (SELECT 1 FROM oidc_code c"
                " WHERE c.grant_id = g.id AND c.used_at IS NOT NULL)"
            ).fetchall()
        ended = [(row, reason) for row in rows if (reason := self._ended(row, now)) is not None]
        if not ended:
            return
        stamp = _iso(now)
        with self._store.unit() as conn:
            conn.execute(
                "DELETE FROM oidc_logout WHERE done_at < ?",
                (_iso(now - timedelta(days=KEEP_DAYS)),),
            )
            queued: set[tuple[str, ...]] = set()
            for row, reason in ended:
                grant_id, client_id, principal, issuer = (str(v) for v in row[:4])
                sid = str(row[4]) if row[4] is not None else None
                if not conn.execute(
                    "UPDATE oidc_grant SET logout_at = ? WHERE id = ? AND logout_at IS NULL",
                    (stamp, grant_id),
                ).rowcount:
                    continue  # another process was first
                self._oidc.end_grant(conn, grant_id)
                key = (client_id, principal, issuer, sid or "")
                if key in queued:
                    continue
                queued.add(key)
                conn.execute(
                    "INSERT INTO oidc_logout (id, client_id, principal, issuer, sid, reason,"
                    " created_at, due_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "olo_" + secrets.token_hex(12),
                        client_id,
                        principal,
                        issuer,
                        sid,
                        reason,
                        stamp,
                        stamp,
                    ),
                )

    def _ended(self, row: sqlite3.Row | tuple[object, ...], now: datetime) -> str | None:
        """Why this sign-in has ended, or None while it stands (or its session ran out)."""
        principal_id, revoked, service, off = str(row[2]), row[5], str(row[6]), row[7]
        token_id, expires, ended, token_revoked = str(row[8]), str(row[9]), row[10], row[11]
        if off is not None:
            return "service"
        if ended is not None or token_revoked is not None:
            return "session"
        person = self._identities.get(principal_id)
        if person is None or not person.active:
            return "person"
        found = self._identities.token_principal(token_id)
        if found is not None:
            person = found[0]  # with the restriction of the session's token, if any
        elif expires > _iso(now):
            return "session"  # the token stopped before its time (its role ended)
        if not self._permissions.allowed(person, USE_ACTION, service_scope(service)):
            return "right"
        return "sign-in" if revoked is not None else None

    # -- deliver --------------------------------------------------------------------

    def _claim(self, now: datetime, skip: set[str]) -> tuple[str, ...] | None:
        """Take one due message: ``(id, client_id, principal, issuer, sid, reason, tries,
        claim)``. The try is counted here, so a process that keeps stopping halfway does not
        try for ever."""
        stamp, claim = _iso(now), _iso(now + LEASE)
        with self._store.unit() as conn:
            rows = conn.execute(
                "SELECT id, client_id, principal, issuer, COALESCE(sid, ''), reason, tries"
                " FROM oidc_logout WHERE done_at IS NULL AND due_at <= ?"
                " AND (claimed_until IS NULL OR claimed_until <= ?) ORDER BY due_at, id",
                (stamp, stamp),
            ).fetchall()
            for row in rows:
                if str(row[1]) in skip:
                    continue
                conn.execute(
                    "UPDATE oidc_logout SET claimed_until = ?, tries = tries + 1 WHERE id = ?",
                    (claim, row[0]),
                )
                return (*(str(v) for v in row[:6]), str(int(row[6]) + 1), claim)
        return None

    def _deliver(self, now: datetime | None) -> int:
        arrived = 0
        failed: set[str] = set()
        for _ in range(BATCH):
            moment = now or datetime.now(UTC)
            claimed = self._claim(moment, failed)
            if claimed is None:
                break
            message_id, client_id, principal, issuer, sid, reason, count, claim = claimed
            tries = int(count)
            service = self._oidc.by_client(client_id)
            error, retry = "", False
            if tries > MAX_TRIES:
                tries, error = MAX_TRIES, "stopped halfway"  # the last try never reported back
            elif service is None or service.logout_uri is None:
                error = "no address"
            else:
                token = self._oidc.logout_token(client_id, principal, issuer, sid or None)
                try:
                    self.send(service.logout_uri, token)
                except Refused as exc:
                    error, retry = str(exc), exc.retry
                except Exception as exc:  # noqa: BLE001 (recorded by kind only: its text may name the address)
                    error, retry = type(exc).__name__, True
            if error:
                failed.add(client_id)
            again = retry and tries < MAX_TRIES
            pause = FIRST_PAUSE * (2 ** (tries - 1))
            with self._store.unit() as conn:
                # Only while the claim is still ours: after a lapsed lease another round has it.
                mine = conn.execute(
                    "UPDATE oidc_logout SET claimed_until = NULL, last_error = ?, due_at = ?,"
                    " done_at = ? WHERE id = ? AND claimed_until = ? AND done_at IS NULL",
                    (
                        error or None,
                        _iso(moment + pause),
                        None if again else _iso(moment),
                        message_id,
                        claim,
                    ),
                ).rowcount
                if mine and not again:
                    name = service_scope(service.name) if service else "service"
                    self._audit.append(
                        ACTOR,
                        ACTION,
                        f"{name} client={client_id} principal:{principal} reason={reason}"
                        f" tries={tries}" + (f" error={error}" if error else ""),
                        "failed" if error else "ok",
                    )
            arrived += int(not error)
        return arrived
