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
never an agent's description of it. Without a digest an action in mode ``approve`` is
refused.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Permissions
from mvd.core.storage import Store, utc_now

LIFETIME = timedelta(hours=24)
SUMMARY_LIMIT = 4000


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
    # (principal, assignment, action, scope) cleared by an approval in this request,
    # so the later steps of one approved request do not ask again.
    cleared: set[tuple[str, str | None, str, str | None]] = field(default_factory=set)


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


_COLUMNS = (
    "id, principal, assignment, actor, action, scope, summary, status, created_at,"
    " expires_at, decided_by, reason"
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
    )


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
    ) -> str:
        approval_id = "ap_" + secrets.token_hex(12)
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO approval (id, principal, assignment, actor, action, scope, summary,"
                " status, created_at, expires_at, digest)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                (
                    approval_id,
                    principal.id,
                    principal.assignment,
                    principal.actor,
                    action,
                    scope,
                    context.summary[:SUMMARY_LIMIT],
                    now.isoformat(timespec="microseconds"),
                    (now + LIFETIME).isoformat(timespec="microseconds"),
                    context.digest,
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

    def requested_by(self, principal: Principal) -> list[Approval]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM approval WHERE principal = ?"  # noqa: S608 (constant)
                " ORDER BY created_at DESC LIMIT 100",
                (principal.id,),
            ).fetchall()
        return [_approval(r) for r in rows]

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
                "UPDATE approval SET status = ?, decided_by = ?, decided_at = ?, reason = ?"
                " WHERE id = ? AND status = 'pending'",
                (
                    "approved" if approve else "rejected",
                    decider.actor,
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
        # A person acting as themselves, who holds the action and did not ask for it.
        return (
            decider.active
            and decider.kind is Kind.PERSON
            and decider.assignment is None
            and decider.restriction is None
            and decider.id != request.principal
            and self._permissions.holds(decider, request.action, request.scope)
        )

    def use(
        self,
        conn: sqlite3.Connection,
        approval_id: str,
        principal: Principal,
        action: str,
        scope: str | None,
        digest: str,
    ) -> bool:
        """Mark a matching approved request used; inside the action's transaction."""
        row = conn.execute(
            "SELECT principal, assignment, action, scope, digest, status, expires_at"
            " FROM approval WHERE id = ?",
            (approval_id,),
        ).fetchone()
        if row is None:
            return False
        matches = (
            str(row[0]) == principal.id
            and (None if row[1] is None else str(row[1])) == principal.assignment
            and str(row[2]) == action
            and (None if row[3] is None else str(row[3])) == scope
            and secrets.compare_digest(str(row[4]), digest)
            and str(row[5]) == "approved"
            and _live(row[6])
        )
        if not matches:
            return False
        return (
            conn.execute(
                "UPDATE approval SET status = 'used', used_at = ? WHERE id = ? AND status = ?",
                (utc_now(), approval_id, "approved"),
            ).rowcount
            == 1
        )

    def reports(self, limit: int = 100) -> list[dict[str, object]]:
        """Actions done under mode ``report``, newest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, at, actor, action, target FROM report_entry ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        keys = ("id", "at", "actor", "action", "target")
        return [dict(zip(keys, r, strict=True)) for r in rows]
