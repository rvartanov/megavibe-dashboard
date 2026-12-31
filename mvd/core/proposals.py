"""Proposals: without the right, ask someone who has it (ADR 0003 decision 15).

An entity that may not do an action sends the request with header ``MVD-Propose`` (and
an optional reason in ``MVD-Reason``). Instead of a plain refusal, :meth:`Core.perform`
files a proposal bound to the proposer, its assignment, the action, the scope and the
digest of the exact request, and raises :class:`ProposalFiled`. A proposal is data and
grants nothing.

It goes to the ``concierge`` role (filled by a person or an AI service like any role):
an entity acting as that role, or a person acting as themselves, can approve it, reject
it, pass it on to a person (``escalate``), or answer it with another route. Approving
means the action runs exactly as proposed, under the authority and mode of the one who
approves: the decider must be allowed the action on that scope in mode ``free`` or
``report`` (``approve`` mode, and for anyone but a person every risky action, go to a
person). The proposer then sends the same request again with header
``MVD-Proposal``; the decider's authority is checked again and the proposal is used in
the same transaction as the action. Nobody decides on their own proposal or on a change
to themselves, and every step is audited.
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from mvd.core.actions import ActionRegistry, Risk
from mvd.core.approvals import RequestContext, shown
from mvd.core.identity import Kind, Principal, direct_roles, live_assignment
from mvd.core.notices import UNTOLD, Notices, cutoff
from mvd.core.permissions import Holder, Mode, Permissions, by_itself
from mvd.core.storage import Store, utc_now

CONCIERGE = "concierge"
LIFETIME = timedelta(days=7)
PENDING_LIMIT = 20
DECISIONS = ("approve", "reject", "escalate", "answer")


class ProposalFiled(Exception):
    """The request was filed as a proposal; ``proposal`` is its id."""

    def __init__(self, action: str, scope: str | None, proposal: str | None) -> None:
        super().__init__(action)
        self.action = action
        self.scope = scope
        self.proposal = proposal


class ProposalError(ValueError):
    """A proposal decision is not acceptable."""


@dataclass(frozen=True)
class Proposal:
    id: str
    principal: str
    assignment: str | None
    actor: str
    action: str
    scope: str | None
    summary: str
    reason: str
    status: str
    created_at: str
    expires_at: str
    decided_by: str | None
    answer: str | None


_COLUMNS = (
    "id, principal, assignment, actor, action, scope, summary, reason, status, created_at,"
    " expires_at, decided_by, answer"
)


def _proposal(row: sqlite3.Row | tuple[object, ...]) -> Proposal:
    def text(value: object) -> str | None:
        return None if value is None else str(value)

    return Proposal(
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
        str(row[10]),
        text(row[11]),
        text(row[12]),
    )


def _live(expires_at: object) -> bool:
    try:
        return datetime.fromisoformat(str(expires_at)) > datetime.now(UTC)
    except ValueError:
        return False


class Proposals:
    """Proposals in one store."""

    def __init__(self, store: Store, permissions: Permissions, actions: ActionRegistry) -> None:
        self._store = store
        self._permissions = permissions
        self._actions = actions
        self.notices = Notices(store, "proposal")

    # -- filing -----------------------------------------------------------

    def file(
        self, principal: Principal, action: str, scope: str | None, context: RequestContext
    ) -> str | None:
        """File a proposal, or return the open one for the same exact request. None when it
        cannot be filed (a body that cannot be shown whole, too many open proposals)."""
        summary = shown(context)
        if summary is None:
            return None
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            rows = conn.execute(
                "SELECT id, assignment, action, scope, digest, expires_at FROM proposal"
                " WHERE principal = ? AND status IN ('pending', 'escalated')",
                (principal.id,),
            ).fetchall()
            live = [r for r in rows if _live(r[5])]
            for r in live:
                if (r[1], r[2], r[3], r[4]) == (
                    principal.assignment,
                    action,
                    scope,
                    context.digest,
                ):
                    return str(r[0])
            if len(live) >= PENDING_LIMIT:
                return None
            # A person already said no (or answered) to this exact request: the concierge
            # does not get to overrule that, so it goes straight to a person again.
            person_decided = conn.execute(
                "SELECT 1 FROM proposal WHERE principal = ? AND assignment IS ? AND action = ?"
                " AND scope IS ? AND digest = ? AND status IN ('rejected', 'answered')"
                " AND decider IS NOT NULL AND decider_assignment IS NULL",
                (principal.id, principal.assignment, action, scope, context.digest),
            ).fetchone()
            status = "escalated" if person_decided else "pending"
            proposal_id = "pr_" + secrets.token_hex(12)
            conn.execute(
                "INSERT INTO proposal (id, principal, assignment, actor, action, scope, digest,"
                " summary, reason, status, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    proposal_id,
                    principal.id,
                    principal.assignment,
                    principal.actor,
                    action,
                    scope,
                    context.digest,
                    summary,
                    context.reason[:500],
                    status,
                    now.isoformat(timespec="microseconds"),
                    (now + LIFETIME).isoformat(timespec="microseconds"),
                ),
            )
        return proposal_id

    # -- reading ----------------------------------------------------------

    def get(self, proposal_id: str) -> Proposal | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM proposal WHERE id = ?",  # noqa: S608 (constant)
                (proposal_id,),
            ).fetchone()
        return _proposal(row) if row else None

    def open_for(self, decider: Principal) -> list[Proposal]:
        """Open proposals ``decider`` may decide on: pending ones for the concierge,
        pending and escalated ones for a person."""
        statuses = ("pending",) if is_concierge(decider) else ("pending", "escalated")
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM proposal WHERE status IN (?, ?)"  # noqa: S608 (constant)
                " ORDER BY created_at",
                (statuses[0], statuses[-1]),
            ).fetchall()
        found = [_proposal(r) for r in rows if _live(r[10])]
        return [p for p in found if self._may_see(decider, p)]

    def filed_by(self, principal: Principal) -> list[Proposal]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM proposal WHERE principal = ?"  # noqa: S608 (constant)
                " ORDER BY created_at DESC LIMIT 100",
                (principal.id,),
            ).fetchall()
        return [_proposal(r) for r in rows]

    def to_notify(self, agents: Iterable[Principal], now: datetime | None = None) -> list[Proposal]:
        """Open proposals that wait for a person of whom not everybody was told yet, oldest
        first: what was passed on, what is risky (nobody else can say yes to it), and what none
        of ``agents``, as they can come in now, may decide on as the concierge. An action that MVD
        no longer has is left out: nobody can approve it."""
        with self._store.reading() as conn:
            there = [c for a in agents if is_concierge(a) and (c := as_concierge(conn, a))]
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM proposal WHERE status IN ('pending', 'escalated')"  # noqa: S608 (constants)
                f" AND {UNTOLD} ORDER BY created_at",
                (cutoff(now),),
            ).fetchall()
        found = [_proposal(r) for r in rows if _live(r[10]) and str(r[4]) in self._actions]
        return [
            p
            for p in found
            if p.status == "escalated"
            or self._actions.get(p.action).risk is Risk.RISKY
            or not any(self._may_see(f, p) for f in there)
        ]

    # -- deciding ---------------------------------------------------------

    def decide(
        self, proposal_id: str, decider: Principal, decision: str, *, reason: str = ""
    ) -> Proposal:
        """``approve``, ``reject``, ``escalate`` (to a person) or ``answer`` (another
        route, in ``reason``)."""
        if decision not in DECISIONS:
            raise ProposalError("unknown decision")
        with self._store.unit() as conn:
            if is_concierge(decider):
                narrowed = as_concierge(conn, decider)
                if narrowed is None:
                    raise ProposalError("you may not decide on this proposal")
                decider = narrowed
            found = self.get(proposal_id)
            if found is None or not _live(found.expires_at):
                raise ProposalError("no open proposal with this id")
            allowed_from = ("pending",) if is_concierge(decider) else ("pending", "escalated")
            if found.status not in allowed_from or not self._may_see(decider, found):
                raise ProposalError("you may not decide on this proposal")
            if decision == "approve" and self.authority(decider, found) is None:
                raise ProposalError(
                    "you cannot approve this yourself: escalate it, or answer with another route"
                )
            if decision == "escalate" and not is_concierge(decider):
                raise ProposalError("a person decides; there is nobody to pass it to")
            if decision == "answer" and not reason.strip():
                raise ProposalError("an answer names the other route")
            status = {
                "approve": "approved",
                "reject": "rejected",
                "escalate": "escalated",
                "answer": "answered",
            }[decision]
            changed = conn.execute(
                "UPDATE proposal SET status = ?, decided_by = ?, decider = ?,"
                " decider_assignment = ?, decided_at = ?, answer = ?"
                " WHERE id = ? AND status = ?",
                (
                    status,
                    decider.actor,
                    decider.id,
                    decider.assignment,
                    utc_now(),
                    reason[:1000] or None,
                    proposal_id,
                    found.status,
                ),
            ).rowcount
            if changed != 1:
                raise ProposalError("no open proposal with this id")
            if decision == "escalate":
                # It waits for a person from now on, whatever was told before; who already heard
                # of it (``notified_to``) does not hear of it again.
                conn.execute(
                    "UPDATE proposal SET notified_at = NULL, notice_claimed_at = NULL WHERE id = ?",
                    (proposal_id,),
                )
        decided = self.get(proposal_id)
        if decided is None:
            raise ProposalError("no proposal with this id")
        return decided

    def authority(self, decider: Principal, proposal: Proposal) -> Mode | None:
        """The mode the proposal runs in under ``decider``'s authority, or None when the
        decider cannot approve it (not allowed, only in mode ``approve``, or a risky action
        while the decider is no person as themselves: ADR 0028 decision 10)."""
        if not self._may_see(decider, proposal):
            return None
        answer = self._permissions.answer(decider, proposal.action, proposal.scope)
        mode = answer.mode
        if mode is None or mode is Mode.APPROVE:
            return None
        if decider.assignment is None and not by_itself(answer.because):
            return None  # what came through a role does not decide for somebody else
        themselves = decider.kind is Kind.PERSON and decider.assignment is None
        risky = self._actions.get(proposal.action).risk is Risk.RISKY
        return None if risky and not themselves else mode

    def _may_see(self, decider: Principal, proposal: Proposal) -> bool:
        # The concierge role, or a person acting as themselves; never the proposer, never
        # someone the proposal would change, never through a narrowed token.
        if not decider.active or decider.restriction is not None or decider.standing:
            return False
        if not (is_concierge(decider) or (decider.kind is Kind.PERSON and not decider.role)):
            return False
        if decider.id == proposal.principal:
            return False
        scope = proposal.scope or ""
        if scope == f"principal:{decider.id}":
            return False
        kind, _, rest = scope.partition(":")
        if (
            kind in ("role", "group")
            and rest
            and self._permissions.part_of(decider, Holder(kind, rest.split("/", 1)[0]))
        ):
            return False
        # The concierge triages every proposal; a person sees only what they could do.
        if is_concierge(decider):
            return True
        answer = self._permissions.answer(decider, proposal.action, proposal.scope)
        # What came through a role does not decide for somebody else, a refusal neither.
        return answer.mode is not None and by_itself(answer.because)

    # -- using ------------------------------------------------------------

    def use(
        self,
        conn: sqlite3.Connection,
        proposal_id: str,
        principal: Principal,
        action: str,
        scope: str | None,
        digest: str,
    ) -> tuple[str, Mode] | None:
        """Check an approved proposal against this exact request and the decider's
        authority now; mark it used. Returns ``(decider actor, mode)`` or None."""
        row = conn.execute(
            "SELECT principal, assignment, action, scope, digest, status, expires_at,"
            " decider, decider_assignment FROM proposal WHERE id = ?",
            (proposal_id,),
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
        )
        if not matches:
            return None
        decider = _principal(conn, str(row[7]), None if row[8] is None else str(row[8]))
        proposal = self.get(proposal_id)
        if decider is None or proposal is None:
            return None
        mode = self.authority(decider, proposal)
        if mode is None:
            return None
        changed = conn.execute(
            "UPDATE proposal SET status = 'used', used_at = ? WHERE id = ? AND status = ?",
            (utc_now(), proposal_id, "approved"),
        ).rowcount
        return (decider.actor, mode) if changed == 1 else None


def is_concierge(who: Principal) -> bool:
    return who.assignment is not None and (who.role == CONCIERGE or CONCIERGE in who.roles)


def as_concierge(conn: sqlite3.Connection, who: Principal) -> Principal | None:
    """``who`` acting as the concierge role only: its concierge assignment and that role's
    grants, never the other roles the connection fills. A concierge decision rests on the
    concierge role alone, and the decision records that role (plan step 0c review)."""
    if who.role == CONCIERGE:
        return replace(who, roles=(CONCIERGE,), adds=False)
    for assignment, _, name in direct_roles(conn, who.id):
        if name == CONCIERGE:
            return replace(
                who, assignment=assignment, role=CONCIERGE, roles=(CONCIERGE,), adds=False
            )
    return None


def _principal(
    conn: sqlite3.Connection, principal_id: str, assignment: str | None
) -> Principal | None:
    row = conn.execute(
        "SELECT id, name, kind, active FROM principal WHERE id = ?", (principal_id,)
    ).fetchone()
    if row is None:
        return None
    who = Principal(str(row[0]), str(row[1]), Kind(str(row[2])), bool(row[3]))
    if assignment is None:
        return who
    live = live_assignment(conn, assignment, who.id)
    if live is None:
        return None
    return Principal(
        who.id,
        who.name,
        who.kind,
        who.active,
        None,
        assignment,
        live[1],
        # Only concierge decisions carry an assignment; they rest on that role alone.
        (live[1],),
    )
