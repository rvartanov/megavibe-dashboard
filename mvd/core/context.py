"""The shared context every domain receives: store, identities, permissions,
audit, events and the list of domains. Built once by ``mvd.app``.

:meth:`Core.perform` is the one path for an action: it checks the grant,
writes the audit entry for ``write`` and ``risky`` actions and refuses
everything else. API routes, the MCP server and the Concierge all go
through it. The grant's mode decides the rest (ADR 0003 decisions 6 and 7):
``report`` queues a report in the same transaction, ``approve`` files an
approval request and raises :class:`ApprovalRequired` until the same request
comes back with a matching approval.

Without the right, a request with header ``MVD-Propose`` is filed as a proposal
for someone who has it and raises :class:`ProposalFiled` (ADR 0003 decision 15).
Once approved, the same request with the proposal's id runs under the decider's
authority and mode, and the proposal is used in the action's transaction.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TypeVar

from mvd.core.actions import ActionRegistry, Risk
from mvd.core.aiport import AiBridge
from mvd.core.approvals import ApprovalRequired, Approvals, RequestContext, current
from mvd.core.audit import AuditChain
from mvd.core.credentials import Credentials
from mvd.core.domain import Domain
from mvd.core.events import EventBus
from mvd.core.files import Files
from mvd.core.given import Way, giving
from mvd.core.home_devices import HomeDevices
from mvd.core.identity import Identities, Kind, Principal, Restriction
from mvd.core.later import Later
from mvd.core.links import Links
from mvd.core.machine_checks import MachineChecks
from mvd.core.oauth import GRANT_PREFIX, OAuth
from mvd.core.oidc import OIDC
from mvd.core.outbox import Outbox
from mvd.core.passkeys import Origins, Passkeys
from mvd.core.permissions import Mode, Permissions, strictest
from mvd.core.proposals import CONCIERGE, ProposalFiled, Proposals
from mvd.core.push import Push
from mvd.core.roles import Roles
from mvd.core.sessions import Sessions
from mvd.core.settings import Settings
from mvd.core.signout import SignOuts
from mvd.core.standing import StandingOrders
from mvd.core.storage import Store, utc_now
from mvd.core.taskport import TaskBridge
from mvd.core.tools import Tool
from mvd.core.visits import Visits
from mvd.core.wake import Wakes

T = TypeVar("T")


class Forbidden(Exception):
    """The principal has no grant for this action on this object."""

    def __init__(self, action: str, scope: str | None) -> None:
        super().__init__(action)
        self.action = action
        self.scope = scope


class SignInAgain(Forbidden):
    """The action is risky and the person is only signed in because the device is remembered."""


def _decided(
    principal: Principal, context: RequestContext, approver: str | None, on_behalf: str
) -> tuple[Way | None, str | None]:
    """How a person decided what this request does (:mod:`mvd.core.given`), and who: only what
    was checked here or by the strong sign-in itself. Anything else is nobody's decision."""
    if approver is not None:
        return Way.APPROVAL, approver
    if principal.standing is not None:
        return Way.ORDER, principal.id
    if (
        principal.kind is Kind.PERSON
        and context.strong == principal.id
        and principal.assignment is None
        and principal.restriction is None
        and principal.via is None
        and principal.within is None
        and not on_behalf
    ):
        return Way.SESSION, principal.id
    return None, None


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
    credentials: Credentials
    roles: Roles
    approvals: Approvals
    proposals: Proposals
    oauth: OAuth
    oidc: OIDC
    signouts: SignOuts
    wakes: Wakes
    standing: StandingOrders
    push: Push
    later: Later
    outbox: Outbox
    settings: Settings
    links: Links
    files: Files
    domains: Sequence[Domain] = field(default_factory=tuple)
    origins: Origins = field(default_factory=Origins)
    # Checks that machine agents measure; None without a monitoring domain.
    machine_checks: MachineChecks | None = None
    # Visitors of the public sites, counted on the machines; None without a monitoring domain.
    visits: Visits | None = None
    home_devices: HomeDevices | None = None
    tasks: TaskBridge = field(default_factory=TaskBridge)
    ai: AiBridge = field(default_factory=AiBridge)
    # The tools of these domains, made once (``mcp.tools_of``).
    tools: tuple[Sequence[Domain], dict[str, Tool]] | None = field(default=None, repr=False)

    def on_behalf(self, person_id: str, via: str) -> Principal | None:
        """The principal through which ``via`` carries out an instruction of a person (ADR
        0003 decision 18, ADR 0004 decision 6), or None when the person is not an active
        person. It holds the person's rights, read fresh; it carries a restriction, so it
        never acts as the person themselves (it cannot change grants, decide approvals or
        file proposals), and risky actions and actions a person decides are in mode
        ``approve``, which the person decides with their own passkey."""
        person = self.identities.get(person_id)
        if person is None or not person.active or person.kind is not Kind.PERSON:
            return None
        risky = tuple(a.name for a in self.actions if a.risk is Risk.RISKY)
        return replace(person, restriction=Restriction(("*", *risky)), via=via)

    def way_in_revoked(self, came_in: str) -> bool:
        """Whether the token or the OAuth connection that somebody came in with
        (``Principal.token``) was taken back since."""
        if came_in.startswith(GRANT_PREFIX):
            return self.oauth.grant_revoked(came_in)
        return self.identities.token_revoked(came_in)

    def all_of(self, refs: Iterable[tuple[str, str | None]]) -> Principal | None:
        """Principals by id, with the role each acts as, each within the next: what they may all
        do now. None without any, or when one of them has no access any more."""
        found: Principal | None = None
        for ref, name in refs:
            who = self.identities.get(ref)
            if who is None or not who.active:
                return None
            if name is not None:
                role = self.roles.role_by_name(name)
                held = self.roles.live_assignment_of(role.id, who) if role and role.active else None
                if role is None or held is None:
                    return None
                who = replace(
                    who, assignment=held.id, role=role.name, roles=(role.name,), adds=True
                )
            found = replace(who, within=found)
        return found

    def refuse_lapsed(
        self,
        principal: Principal,
        action: str,
        scope: str | None = None,
        target: str = "",
        *,
        always: bool = False,
    ) -> None:
        """Raise :class:`SignInAgain` for a risky action from a device that only stayed signed
        in: what guards a risky action may not rest on a session of weeks old. ``always``: for
        any action, when it would go beyond the person's own rights (a proposal)."""
        registered = self.actions.get(action)
        if principal.lapsed and (always or registered.risk is Risk.RISKY):
            self.audit.append(
                principal.actor, action, target or scope or registered.domain, "denied"
            )
            raise SignInAgain(action, scope)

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
        context = current()
        key = (principal.id, principal.assignment, action, scope)
        on_behalf = ""  # the decider of an approved proposal this runs under
        proposal = None
        if (
            mode is None
            and registered.audited
            and registered.proposable
            # A narrowed token stays narrowed (ADR 0003 decision 2): it never proposes.
            and principal.restriction is None
            # Acting under a standing order covers that order only: it never proposes.
            and principal.standing is None
            # A proposal never runs in mode ``approve``, so do not file one that would.
            and at_least is not Mode.APPROVE
            and context is not None
        ):
            if key in context.proposed:
                # A later step of a request that already used its proposal.
                on_behalf, granted = context.proposed[key]
                mode = strictest([granted, at_least])
            elif context.proposal is not None:
                self.refuse_lapsed(principal, action, scope, target, always=True)
                proposal = context.proposal
            elif context.propose:
                # A remembered device that lapsed asks for nothing on the person's behalf.
                self.refuse_lapsed(principal, action, scope, target, always=True)
                filed = self.proposals.file(principal, action, scope, context)
                if filed is None:
                    self.audit.append(principal.actor, action, target, "denied")
                else:
                    why = f" reason={context.reason[:200]!r}" if context.reason else ""
                    self.audit.append(
                        principal.actor, action, f"{target} proposal={filed}{why}", "proposed"
                    )
                    # A proposal waits for the concierge (ADR 0009 decision 5).
                    self.wakes.wake_role(CONCIERGE)
                raise ProposalFiled(action, scope, filed)
        if mode is None and proposal is None:
            # Every refusal is recorded, reads included.
            self.audit.append(principal.actor, action, target, "denied")
            raise Forbidden(action, scope)
        self.refuse_lapsed(principal, action, scope, target)
        in_use = self.permissions.used(principal, action, scope)
        if not registered.audited:
            result = run()
            if in_use is not None:
                # A read never fails for this; the next use writes it down.
                with contextlib.suppress(sqlite3.OperationalError):
                    in_use()
            return result
        needs_approval = mode is Mode.APPROVE and not (context and key in context.cleared)
        if on_behalf and needs_approval:
            mode = None  # a proposal never runs in mode ``approve``
        if mode is not None and needs_approval and (context is None or context.approval is None):
            filed = None
            if context is not None:
                filed = self.approvals.file(principal, action, scope, context)
            self.audit.append(
                principal.actor, action, f"{target} approval={filed}".strip(), "pending"
            )
            raise ApprovalRequired(action, scope, filed)
        used: tuple[str, Mode] | None = None
        approver = context.cleared.get(key) if context is not None else None
        try:
            # The action and its audit entry commit together or not at all.
            with self.store.atomic() as conn:
                if proposal is not None and context is not None:
                    # Under the decider's authority, checked again now.
                    used = self.proposals.use(
                        conn, proposal, principal, action, scope, context.digest
                    )
                    target = f"{target} proposal={proposal}"
                    if used is None or strictest([used[1], at_least]) is Mode.APPROVE:
                        raise Forbidden(action, scope)
                    on_behalf = used[0]
                    mode = strictest([used[1], at_least])
                elif mode is None:
                    raise Forbidden(action, scope)
                elif needs_approval:
                    if context is None or context.approval is None:
                        raise Forbidden(action, scope)
                    approver = self.approvals.use(
                        conn, context.approval, principal, action, scope, context.digest
                    )
                    if approver is None:
                        raise Forbidden(action, scope)
                    target = f"{target} approval={context.approval}"
                if on_behalf:
                    target = f"{target} approved-by={on_behalf}"
                if context is None:
                    result = run()  # the command line says itself how it gives (``giving``)
                else:
                    with giving(*_decided(principal, context, approver, on_behalf)):
                        result = run()
                extra = outcome_detail(result) if outcome_detail else ""
                done = f"{target} {extra}".strip()
                if mode is Mode.REPORT:
                    conn.execute(
                        "INSERT INTO report_entry (at, actor, action, target) VALUES (?, ?, ?, ?)",
                        (utc_now(), principal.actor, action, done[:900]),
                    )
                self.audit.append(principal.actor, action, done, "ok")
                if in_use is not None:
                    in_use()
        except Forbidden:
            self.audit.append(principal.actor, action, target, "denied")
            raise
        except Exception:
            self.audit.append(principal.actor, action, target, "failed")
            raise
        if context is not None:
            if needs_approval and proposal is None and approver is not None:
                # Later steps of the same approved request do not ask again.
                context.cleared[key] = approver
            if used is not None:
                context.proposed[key] = used
        return result
