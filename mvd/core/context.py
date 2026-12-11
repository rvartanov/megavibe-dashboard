"""The shared context every domain receives: store, identities, permissions,
audit, events and the list of domains. Built once by ``mvd.app``.

:meth:`Core.perform` is the one path for an action: it checks the grant,
writes the audit entry for ``write`` and ``risky`` actions and refuses
everything else. API routes, the MCP server and the Concierge all go
through it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from mvd.core.actions import ActionRegistry, Risk
from mvd.core.audit import AuditChain
from mvd.core.domain import Domain
from mvd.core.events import EventBus
from mvd.core.identity import Identities, Principal
from mvd.core.permissions import Permissions
from mvd.core.storage import Store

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
    domains: Sequence[Domain] = field(default_factory=tuple)

    def perform(
        self,
        principal: Principal,
        action: str,
        run: Callable[[], T],
        *,
        scope: str | None = None,
        detail: str = "",
    ) -> T:
        """Check, run and audit one action. Raises :class:`Forbidden` when refused.

        ``detail`` says what exactly was done (a role, a token id) and goes into
        the audit target. A ``risky`` action is recorded as ``started`` before
        it runs, so a crash between the action and its outcome still leaves a
        trace.
        """
        registered = self.actions.get(action)
        target = scope or registered.domain
        if detail:
            target = f"{target} {detail}"
        if not self.permissions.allowed(principal, action, scope):
            if registered.audited:
                self.audit.append(principal.actor, action, target, "denied")
            raise Forbidden(action, scope)
        if registered.risk is Risk.RISKY:
            self.audit.append(principal.actor, action, target, "started")
        try:
            result = run()
        except Exception:
            if registered.audited:
                self.audit.append(principal.actor, action, target, "failed")
            raise
        if registered.audited:
            self.audit.append(principal.actor, action, target, "ok")
        return result
