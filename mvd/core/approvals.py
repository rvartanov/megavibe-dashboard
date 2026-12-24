"""Approvals: one person's yes for one exact request (ADR 0003 decision 7).

When a grant's mode is ``approve``, :meth:`Core.perform` does not run the action.
Instead it files an approval request bound to the principal, its assignment (the role
it acts as), the action, the scope and a digest of the exact request, and raises
:class:`ApprovalRequired`. A person who holds the action, acts as themselves and did
not ask for it approves or rejects it. The requester then sends the same request
again with the approval's id; :meth:`Core.perform` checks that everything matches and
marks the approval used in the same transaction as the action. An approval is used
once and expires.

The request's digest and the text shown to the approver come from the transport (the
web layer hashes method, path, query and body), so the approver sees the real request,
never an agent's description of it: the whole body, with values under secret-like keys
masked (the digest still binds them). A body that cannot be shown whole (too long, not
UTF-8, or JSON with a repeated key) cannot be approved. Without a digest (the
command line, a tool call that may not wait) an action in mode ``approve`` is refused.

The decider is checked again when the approval is used: still active, still holding
the action in a mode looser than ``approve``.

One approval clears one action on one scope for the rest of its request, so a route
that records "started" and then the result runs once. A route that does one change under
several action names records it under one of them with the strictest of their modes
(``require(at_least=...)``), so one approval covers the change. The approval is used when
the route has checked the request and is about to change things; a later failure
(for example a runtime error) leaves it used, and the requester asks again.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Holder, Mode, Permissions
from mvd.core.storage import Store, utc_now

LIFETIME = timedelta(hours=24)
# A round of approval notices holds a request this long; after a mail failure or a crash,
# a later round takes it over and tells whoever was not told yet.
NOTICE_LEASE = timedelta(minutes=5)
BODY_LIMIT = 64 * 1024
PENDING_LIMIT = 20  # open requests per principal
SECRET_KEY = re.compile(r"(?i)(password|passphrase|secret|token|key|credential)")
MASK = "•••"


class ApprovalRequired(Exception):
    """The action waits for a person's approval. ``approval`` is the filed request's
    id, or None when this request cannot carry an approval (no digest)."""

    def __init__(self, action: str, scope: str | None, approval: str | None) -> None:
        super().__init__(action)
        self.action = action
        self.scope = scope
        self.approval = approval


class ApprovalError(ValueError):
    """An approval decision is not acceptable."""


@dataclass
class RequestContext:
    """What the transport knows about the request being served."""

    digest: str
    summary: str
    approval: str | None = None
    body: bytes = b""
    # A proposal instead of a refusal (header ``MVD-Propose``), its reason, and the id of
    # an approved proposal this request carries (ADR 0003 decision 15).
    propose: bool = False
    reason: str = ""
    proposal: str | None = None
    # (principal, assignment, action, scope) cleared by an approval in this request,
    # so the later steps of one approved request do not ask again; with the id of the
    # person who approved it.
    cleared: dict[tuple[str, str | None, str, str | None], str] = field(default_factory=dict)
    # The same keys run under an approved proposal: the decider's actor and mode.
    proposed: dict[tuple[str, str | None, str, str | None], tuple[str, Mode]] = field(
        default_factory=dict
    )
    # The id of the person whose browser session was found to come from a strong sign-in,
    # set by the check itself (``web.require_strong``).
    strong: str | None = None


_current: ContextVar[RequestContext | None] = ContextVar("mvd_request", default=None)


def request_digest(method: str, path: str, query: str, body: bytes) -> str:
    parts = (method.upper().encode(), path.encode(), query.encode(), body)
    h = hashlib.sha256()
    for part in parts:
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


@contextmanager
def serving(context: RequestContext | None) -> Iterator[None]:
    token = _current.set(context)
    try:
        yield
    finally:
        _current.reset(token)


def current() -> RequestContext | None:
    return _current.get()


@dataclass(frozen=True)
class Approval:
    id: str
    principal: str
    assignment: str | None
    actor: str
    action: str
    scope: str | None
    summary: str
    status: str
    created_at: str
    expires_at: str
    decided_by: str | None
    reason: str | None
    # Set when the request was made on the principal's own instruction (Principal.via).
    via: str | None = None

    @property
    def is_open(self) -> bool:
        return self.status == "pending" and _live(self.expires_at)


_COLUMNS = (
    "id, principal, assignment, actor, action, scope, summary, status, created_at,"
    " expires_at, decided_by, reason, via"
)


def _approval(row: sqlite3.Row | tuple[object, ...]) -> Approval:
    def text(value: object) -> str | None:
        return None if value is None else str(value)

    return Approval(
        str(row[0]),
        str(row[1]),
        text(row[2]),
        str(row[3]),
        str(row[4]),
        text(row[5]),
        str(row[6]),
        str(row[7]),
        str(row[8]),
        str(row[9]),
        text(row[10]),
        text(row[11]),
        text(row[12]),
    )


class _Duplicate(ValueError):
    pass


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise _Duplicate(key)
        found[key] = MASK if SECRET_KEY.search(key) and value is not None else value
    return found


def shown(context: RequestContext) -> str | None:
    """What the approver reads: the request line and the whole body, secrets masked.
    None when the body cannot be shown whole."""
    if len(context.body) > BODY_LIMIT:
        return None
    if not context.body:
        return context.summary
    try:
        text = context.body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        parsed = json.loads(text, object_pairs_hook=_pairs)
    except _Duplicate:
        return None
    except ValueError:
        return f"{context.summary}\n{text}"
    return f"{context.summary}\n{json.dumps(parsed, ensure_ascii=False, indent=1)}"


def _live(expires_at: object) -> bool:
    try:
        return datetime.fromisoformat(str(expires_at)) > datetime.now(UTC)
    except ValueError:
        return False


class Approvals:
    """Approval requests in one store."""

    def __init__(self, store: Store, permissions: Permissions) -> None:
        self._store = store
        self._permissions = permissions

    def file(
        self, principal: Principal, action: str, scope: str | None, context: RequestContext
    ) -> str | None:
        """File a request, or return the open one for the same exact request. None when
        it cannot be filed (a body that cannot be shown whole, too many open requests)."""
        summary = shown(context)
        if summary is None:
            return None
        approval_id = "ap_" + secrets.token_hex(12)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            rows = conn.execute(
                "SELECT id, assignment, action, scope, digest, expires_at, via FROM approval"
                " WHERE principal = ? AND status = 'pending'",
                (principal.id,),
            ).fetchall()
            live = [r for r in rows if _live(r[5])]
            for r in live:
                if (r[1], r[2], r[3], r[4], r[6]) == (
                    principal.assignment,
                    action,
                    scope,
                    context.digest,
                    principal.via,
                ):
                    return str(r[0])
            if len(live) >= PENDING_LIMIT:
                return None
            conn.execute(
                "INSERT INTO approval (id, principal, assignment, actor, action, scope, summary,"
                " status, created_at, expires_at, digest, via)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                (
                    approval_id,
                    principal.id,
                    principal.assignment,
                    principal.actor,
                    action,
                    scope,
                    summary,
                    now.isoformat(timespec="microseconds"),
                    (now + LIFETIME).isoformat(timespec="microseconds"),
                    context.digest,
                    principal.via,
                ),
            )
        return approval_id

    def get(self, approval_id: str) -> Approval | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM approval WHERE id = ?",  # noqa: S608 (constant)
                (approval_id,),
            ).fetchone()
        return _approval(row) if row else None

    def pending_for(self, decider: Principal) -> list[Approval]:
        """Open requests that ``decider`` may decide on."""
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM approval WHERE status = 'pending'"  # noqa: S608 (constant)
                " ORDER BY created_at"
            ).fetchall()
        found = [_approval(r) for r in rows if _live(r[9])]
        return [a for a in found if self._may_decide(decider, a)]

    def history(self, limit: int, before: str | None = None) -> list[Approval]:
        """Decided, withdrawn and expired requests, newest first; ``before`` pages back by
        ``created_at``. Open requests that have not expired yet are left out."""
        now = datetime.now(UTC).isoformat(timespec="microseconds")
        clause = "(status != 'pending' OR expires_at <= ?)"
        params: list[object] = [now]
        if before:
            clause += " AND created_at < ?"
            params.append(before)
        params.append(limit)
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM approval WHERE {clause}"  # noqa: S608 (constant)
                " ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        found = [_approval(r) for r in rows]
        return [replace(a, status="expired") if a.status == "pending" else a for a in found]

    def requested_by(self, principal: Principal) -> list[Approval]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM approval WHERE principal = ?"  # noqa: S608 (constant)
                " ORDER BY created_at DESC LIMIT 100",
                (principal.id,),
            ).fetchall()
        return [_approval(r) for r in rows]

    def withdraw(self, approval_id: str, requester: Principal) -> Approval:
        """The requester takes back its own open request; it is closed as rejected, with
        the requester as decider and the reason "withdrawn"."""
        with self._store.unit() as conn:
            found = self.get(approval_id)
            if (
                found is None
                or found.status != "pending"
                or found.principal != requester.id
                or found.assignment != requester.assignment
            ):
                raise ApprovalError("no open request of yours with this id")
            conn.execute(
                "UPDATE approval SET status = 'rejected', decided_by = ?, decider = ?,"
                " decided_at = ?, reason = 'withdrawn' WHERE id = ? AND status = 'pending'",
                (requester.actor, requester.id, utc_now(), approval_id),
            )
        withdrawn = self.get(approval_id)
        if withdrawn is None:
            raise ApprovalError("no request with this id")
        return withdrawn

    def to_notify(self, now: datetime | None = None) -> list[Approval]:
        """Open requests whose deciders were not all told yet and that no round holds now,
        oldest first."""
        cutoff = ((now or datetime.now(UTC)) - NOTICE_LEASE).isoformat(timespec="seconds")
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM approval"  # noqa: S608 (constant)
                " WHERE status = 'pending' AND notified_at IS NULL"
                " AND (notice_claimed_at IS NULL OR notice_claimed_at < ?) ORDER BY created_at",
                (cutoff,),
            ).fetchall()
        return [_approval(r) for r in rows if _live(r[9])]

    def claim_notice(self, approval_id: str, now: datetime | None = None) -> set[str] | None:
        """Take one request for a round of notices, unless another round holds it: the ids
        already told, or None when not taken."""
        at = now or datetime.now(UTC)
        cutoff = (at - NOTICE_LEASE).isoformat(timespec="seconds")
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE approval SET notice_claimed_at = ? WHERE id = ? AND notified_at IS NULL"
                " AND (notice_claimed_at IS NULL OR notice_claimed_at < ?)",
                (at.isoformat(timespec="seconds"), approval_id, cutoff),
            ).rowcount
            if changed != 1:
                return None
            row = conn.execute(
                "SELECT notified_to FROM approval WHERE id = ?", (approval_id,)
            ).fetchone()
        return set(json.loads(row[0])) if row and row[0] else set()

    def notice_done(self, approval_id: str, told: set[str], complete: bool) -> None:
        """Record who was told; when ``complete``, the request needs no more notices. When
        not, the claim stays until its lease ends, and a later round tells the rest."""
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE approval SET notified_to = ?, notified_at = ? WHERE id = ?",
                (json.dumps(sorted(told)), utc_now() if complete else None, approval_id),
            )

    def may_decide(self, decider: Principal, request: Approval) -> bool:
        """Whether ``decider`` may decide on ``request`` now."""
        return self._may_decide(decider, request)

    def decide(
        self, approval_id: str, decider: Principal, *, approve: bool, reason: str = ""
    ) -> Approval:
        """Approve or reject an open request."""
        with self._store.unit() as conn:
            found = self.get(approval_id)
            if found is None or found.status != "pending" or not _live(found.expires_at):
                raise ApprovalError("no open request with this id")
            if not self._may_decide(decider, found):
                raise ApprovalError("you may not decide on this request")
            conn.execute(
                "UPDATE approval SET status = ?, decided_by = ?, decider = ?, decided_at = ?,"
                " reason = ? WHERE id = ? AND status = 'pending'",
                (
                    "approved" if approve else "rejected",
                    decider.actor,
                    decider.id,
                    utc_now(),
                    reason[:500],
                    approval_id,
                ),
            )
        decided = self.get(approval_id)
        if decided is None:
            raise ApprovalError("no request with this id")
        return decided

    def _may_decide(self, decider: Principal, request: Approval) -> bool:
        # A person acting as themselves, who did not ask for it, is not the object it
        # changes, and holds the action as their own in a mode looser than approve (so
        # nobody approves through a proxy what they would need approval for). A request made
        # on a person's own instruction (``via``) that person may decide as well: it is
        # their instruction, carried out by someone else (ADR 0004 decision 6).
        own = self._permissions.own_mode(decider, request.action, request.scope)
        effective = self._permissions.mode(decider, request.action, request.scope)
        return (
            decider.active
            and decider.kind is Kind.PERSON
            and decider.assignment is None
            and decider.restriction is None
            and decider.standing is None
            and (decider.id != request.principal or request.via is not None)
            and not self._is_object(decider, request.scope)
            and own is not None
            and own is not Mode.APPROVE
            and effective is not None
            and effective is not Mode.APPROVE
        )

    def _is_object(self, decider: Principal, scope: str | None) -> bool:
        """Whether the request changes the decider, or a role or group they are part of."""
        if scope is None:
            return False
        if scope == f"principal:{decider.id}":
            return True
        kind, _, rest = scope.partition(":")
        if kind in ("role", "group") and rest:
            return self._permissions.part_of(decider, Holder(kind, rest.split("/", 1)[0]))
        return False

    def use(
        self,
        conn: sqlite3.Connection,
        approval_id: str,
        principal: Principal,
        action: str,
        scope: str | None,
        digest: str,
    ) -> str | None:
        """Mark a matching approved request used, inside the action's transaction: the id of
        who approved it, or None when it does not match."""
        row = conn.execute(
            "SELECT principal, assignment, action, scope, digest, status, expires_at, decider,"
            " via FROM approval WHERE id = ?",
            (approval_id,),
        ).fetchone()
        if row is None or row[7] is None:
            return None
        matches = (
            str(row[0]) == principal.id
            and (None if row[1] is None else str(row[1])) == principal.assignment
            and str(row[2]) == action
            and (None if row[3] is None else str(row[3])) == scope
            and secrets.compare_digest(str(row[4]), digest)
            and str(row[5]) == "approved"
            and _live(row[6])
            and (None if row[8] is None else str(row[8])) == principal.via
        )
        if not matches:
            return None
        # The decider must still be allowed to decide now.
        drow = conn.execute(
            "SELECT id, name, kind, active FROM principal WHERE id = ?", (str(row[7]),)
        ).fetchone()
        decider = (
            Principal(str(drow[0]), str(drow[1]), Kind(str(drow[2])), bool(drow[3]))
            if drow
            else None
        )
        found = self.get(approval_id)
        if decider is None or found is None or not self._may_decide(decider, found):
            return None
        changed = conn.execute(
            "UPDATE approval SET status = 'used', used_at = ? WHERE id = ? AND status = ?",
            (utc_now(), approval_id, "approved"),
        ).rowcount
        return decider.id if changed == 1 else None

    def reports(self, limit: int = 100) -> list[dict[str, object]]:
        """Actions done under mode ``report``, newest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, at, actor, action, target FROM report_entry ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        keys = ("id", "at", "actor", "action", "target")
        return [dict(zip(keys, r, strict=True)) for r in rows]
