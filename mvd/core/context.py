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

from mvd.core.actions import ActionRegistry
from mvd.core.audit import AuditChain
from mvd.core.domain import Domain
from mvd.core.events import EventBus
from mvd.core.identity import Identities, Principal
from mvd.core.passkeys import Origins, Passkeys
from mvd.core.permissions import Permissions
from mvd.core.roles import Roles
from mvd.core.sessions import Sessions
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
    sessions: Sessions
    passkeys: Passkeys
    roles: Roles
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
        if not self.permissions.allowed(principal, action, scope):
            # Every refusal is recorded, reads included.
            self.audit.append(principal.actor, action, target, "denied")
            raise Forbidden(action, scope)
        if not registered.audited:
            return run()
        try:
            # The action and its audit entry commit together or not at all.
            with self.store.atomic():
                result = run()
                extra = outcome_detail(result) if outcome_detail else ""
                self.audit.append(principal.actor, action, f"{target} {extra}".strip(), "ok")
        except Exception:
            self.audit.append(principal.actor, action, target, "failed")
            raise
        return result
