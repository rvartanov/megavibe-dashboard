"""A role and an agent that come with MVD (the Concierge, ADR 0023), so nobody has to make them.

Everybody else gets rights from someone who holds them (:mod:`mvd.core.permissions`). What is made
here comes with the program, as the first administrator does (``mvd init``): the code that calls
this names the rights, no request ever does. MVD writes each step in the audit log as its own.
"""

from __future__ import annotations

import secrets
from collections.abc import Collection
from dataclasses import dataclass

from mvd.core.context import Core
from mvd.core.given import Way, giving, record
from mvd.core.identity import IdentityError, Kind, Principal
from mvd.core.permissions import GrantError, Mode
from mvd.core.roles import Role
from mvd.core.storage import utc_now

ACTOR = "system:mvd"


@dataclass(frozen=True)
class Right:
    """One right of a built-in role: a role template, or an action by its name."""

    name: str
    template: bool = False
    mode: Mode = Mode.FREE


def role(core: Core, name: str, description: str) -> Role:
    """The role with this name, made when it is not there. One that is off stays off."""
    with core.store.unit() as conn:
        if (found := core.roles.role_by_name(name)) is not None:
            return found
        made = Role("r_" + secrets.token_hex(8), name, description, True)
        conn.execute(
            "INSERT INTO role (id, name, description, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (made.id, made.name, made.description, ACTOR, utc_now()),
        )
        core.audit.append(ACTOR, "core.role.manage", f"create name={name} role={made.id}", "ok")
    return made


def give(core: Core, to: Role, right: Right) -> None:
    """Give a built-in role one right, on every object."""
    template, pattern = (right.name, None) if right.template else (None, right.name)
    if template is not None and template not in {r.name for r in core.permissions.roles()}:
        raise GrantError(f"unknown role template: {template}")
    if pattern is not None:
        core.actions.get(pattern)  # an unknown action raises
    for has in core.permissions.holder_grants(to.holder):
        same = (has.role, has.pattern, has.scope, has.mode, has.excluded)
        if same == (template, pattern, None, right.mode, ()):
            return
    with core.store.unit() as conn:
        grant = "hg_" + secrets.token_hex(8)
        conn.execute(
            "INSERT INTO holder_grant (id, role, grp, template, pattern, scope, mode, granted_by,"
            " granted_at) VALUES (?, ?, NULL, ?, ?, NULL, ?, ?, ?)",
            (grant, to.id, template, pattern, right.mode.value, ACTOR, utc_now()),
        )
        with giving(Way.MVD):
            record(conn, grant)
        what = f"role={template}" if template else f"pattern={pattern}"
        target = f"role:{to.id} {what} mode={right.mode.value} grant={grant}"
        core.audit.append(ACTOR, "core.grant.manage", target, "ok")


def take_back(core: Core, of: Role, templates: Collection[str], mode: Mode) -> None:
    """Take back templates on every object, which newer rights of the role replace."""
    for grant in core.permissions.holder_grants(of.holder):
        if grant.role in templates and grant.scope is None and grant.mode is mode:
            with core.store.unit():
                core.permissions.revoke_holder(grant.id)
                target = f"revoke role:{of.id} role={grant.role} grant={grant.id}"
                core.audit.append(ACTOR, "core.grant.manage", target, "ok")


def used_by_others(core: Core, of: Role) -> bool:
    """Whether someone else fills the role: a person, a group, or an agent that ever had a key,
    also while they are paused. An agent that never had one is MVD's own, or a set-up somebody
    left halfway."""
    for a in core.roles.assignments(of.id):
        if a.ended_at is not None:
            continue
        who = core.identities.get(a.principal) if a.principal is not None else None
        if who is None or who.kind is Kind.PERSON or _keeps_a_way_in(core, who):
            return True
    return False


def _keeps_a_way_in(core: Core, who: Principal) -> bool:
    """Whether an agent had a key, or an app's sign-in that nobody ended. An app that was
    disconnected keeps its role (ADR 0028 decision 8) but is no longer there: it comes back only
    when a person connects it again."""
    with core.store.reading() as conn:
        found = conn.execute(
            "SELECT 1 FROM token WHERE principal = ? UNION ALL"
            " SELECT 1 FROM oauth_grant WHERE principal = ? AND revoked_at IS NULL LIMIT 1",
            (who.id, who.id),
        ).fetchone()
    return found is not None


def agent(core: Core, fills: Role, name: str) -> Principal:
    """The agent of MVD itself in the role, without any key. An agent with this name that is
    nothing more than that (:func:`_bare`) is taken over, and is then nobody's but MVD's; when the
    name is in use otherwise, another one is made. Paused, or taken out of the role before, it stays
    so: somebody chose that."""
    with core.store.unit() as conn:
        found: Principal | None = None
        for wanted in (name, f"{name}-ai", *(f"{name}-ai-{n}" for n in range(2, 100))):
            there = core.identities.by_name(wanted)
            if there is None:
                found = core.identities.add(wanted, Kind.AGENT, beside_role=True)
                made = f"principal:{found.id} name={wanted}"
                core.audit.append(ACTOR, "core.principal.manage", made, "ok")
                break
            # The name of a removed agent stays taken, also for MVD itself.
            if core.identities.present(there.id) is None:
                continue
            if there.kind is Kind.AGENT and _bare(core, there, fills):
                found = there
                conn.execute(
                    "UPDATE principal SET created_by = NULL, connection_of = NULL WHERE id = ?",
                    (there.id,),
                )
                taken = f"principal:{there.id} name={wanted} taken over"
                core.audit.append(ACTOR, "core.principal.manage", taken, "ok")
                break
        if found is None:
            raise IdentityError(f"no name left for {name}")
        before = [a for a in core.roles.assignments(fills.id) if a.principal == found.id]
        if not before:
            assignment = "a_" + secrets.token_hex(8)
            conn.execute(
                "INSERT INTO assignment (id, role, principal, grp, created_by, created_at)"
                " VALUES (?, ?, ?, NULL, ?, ?)",
                (assignment, fills.id, found.id, ACTOR, utc_now()),
            )
            with giving(Way.MVD):
                record(conn, assignment)
            target = f"role:{fills.id} assign principal:{found.id} assignment={assignment}"
            core.audit.append(ACTOR, "core.role.manage", target, "ok")
    return found


def _bare(core: Core, who: Principal, fills: Role) -> bool:
    """Whether it never had a key and has no rights, groups or other roles, and never
    stood for other agents (which may have left it tasks and conversations)."""
    with core.store.reading() as conn:
        more = conn.execute(
            "SELECT 1 FROM grant_entry WHERE principal = :who"
            " UNION ALL SELECT 1 FROM group_member WHERE principal = :who"
            " UNION ALL SELECT 1 FROM principal WHERE connection_of = :who"
            " UNION ALL SELECT 1 FROM assignment WHERE principal = :who AND role <> :role"
            " AND ended_at IS NULL LIMIT 1",
            {"who": who.id, "role": fills.id},
        ).fetchone()
    return more is None and not had_a_key(core, who)


def can_come_in(core: Core, who: Principal) -> bool:
    """Whether an agent has a key or a sign-in that works now. A role stays with an agent whose
    way in ended (ADR 0028 decision 8), so filling a role does not say that somebody is there."""
    return any(p.id == who.id for *_, p in core.identities.working_tokens()) or any(
        p.id == who.id for _, p in core.oauth.working_grants()
    )


def had_a_key(core: Core, who: Principal) -> bool:
    """Whether it ever had a token or a connection. One that ended counts: it can be renewed."""
    with core.store.reading() as conn:
        found = conn.execute(
            "SELECT 1 FROM token WHERE principal = ?"
            " UNION ALL SELECT 1 FROM oauth_grant WHERE principal = ? LIMIT 1",
            (who.id, who.id),
        ).fetchone()
    return found is not None
