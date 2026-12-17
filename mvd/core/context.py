"""The shared context every domain receives: store, identities, permissions,
audit, events and the list of domains. Built once by ``mvd.app``.

:meth:`Core.perform` is the one path for an action: it checks the grant,
writes the audit entry for ``write`` and ``risky`` actions and refuses
everything else. API routes, the MCP server and the Concierge all go
through it. The grant's mode decides the rest (ADR 0003 decisions 6 and 7):
``report`` queues a report in the same transaction, ``approve`` files an
approval request and raises :class:`ApprovalRequired` until the same request
comes back with a matching approval.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from mvd.core.actions import ActionRegistry
from mvd.core.approvals import ApprovalRequired, Approvals, current
from mvd.core.audit import AuditChain
from mvd.core.domain import Domain
from mvd.core.events import EventBus
from mvd.core.identity import Identities, Principal
from mvd.core.passkeys import Origins, Passkeys
from mvd.core.permissions import Mode, Permissions, strictest
from mvd.core.roles import Roles
from mvd.core.sessions import Sessions
from mvd.core.storage import Store, utc_now

T = TypeVar("T")


class Forbidden(Exception):
    """The principal has no grant for this action on this object."""

    def __init__(self, action: str, scope: str | None) -> None:
        super().__init__(action)
        self.action = action
        self.scope = scope


@dataclass
class Core:
    store: Store
    actions: ActionRegistry
    identities: Identities
    permissions: Permissions
    audit: AuditChain
    events: EventBus
    sessions: Sessions
    passkeys: Passkeys
    roles: Roles
    approvals: Approvals
    domains: Sequence[Domain] = field(default_factory=tuple)
    origins: Origins = field(default_factory=Origins)

    def perform(
        self,
        principal: Principal,
        action: str,
        run: Callable[[], T],
        *,
        scope: str | None = None,
        detail: str = "",
        outcome_detail: Callable[[T], str] | None = None,
        at_least: Mode = Mode.FREE,
    ) -> T:
        """Check, run and audit one action. Raises :class:`Forbidden` when refused.

        ``detail`` says what was asked (a role, a label) and ``outcome_detail``
        what came of it (the new id); both go into the audit target. Write and
        risky actions run inside one store transaction together with their
        audit entry. Refusals are always recorded, also for reads.
        """
        registered = self.actions.get(action)
        target = scope or registered.domain
        if detail:
            target = f"{target} {detail}"
        mode = self.permissions.mode(principal, action, scope)
        if mode is not None and registered.audited:
            # A route that does one change under several action names passes the
            # strictest mode of all of them, so the recorded action carries it.
            mode = strictest([mode, at_least])
        if mode is None:
            # Every refusal is recorded, reads included.
            self.audit.append(principal.actor, action, target, "denied")
            raise Forbidden(action, scope)
        if not registered.audited:
            return run()
        context = current()
        key = (principal.id, principal.assignment, action, scope)
        needs_approval = mode is Mode.APPROVE and not (context and key in context.cleared)
        if needs_approval and (context is None or context.approval is None):
            filed = None
            if context is not None:
                filed = self.approvals.file(principal, action, scope, context)
            self.audit.append(
                principal.actor, action, f"{target} approval={filed}".strip(), "pending"
            )
            raise ApprovalRequired(action, scope, filed)
        try:
            # The action and its audit entry commit together or not at all.
            with self.store.atomic() as conn:
                if needs_approval:
                    if (
                        context is None
                        or context.approval is None
                        or not self.approvals.use(
                            conn, context.approval, principal, action, scope, context.digest
                        )
                    ):
                        raise Forbidden(action, scope)
                    target = f"{target} approval={context.approval}"
                result = run()
                extra = outcome_detail(result) if outcome_detail else ""
                done = f"{target} {extra}".strip()
                if mode is Mode.REPORT:
                    conn.execute(
                        "INSERT INTO report_entry (at, actor, action, target) VALUES (?, ?, ?, ?)",
                        (utc_now(), principal.actor, action, done[:900]),
                    )
                self.audit.append(principal.actor, action, done, "ok")
        except Exception:
            self.audit.append(principal.actor, action, target, "failed")
            raise
        if needs_approval and context is not None:
            # Later steps of the same approved request do not ask again.
            context.cleared.add(key)
        return result
