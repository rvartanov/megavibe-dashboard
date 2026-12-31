"""The role and the agent of the Concierge come with MVD (ADR 0023 decision 2): whoever chooses an
AI and gives its key has a Concierge that works, and nothing else to set up.

The role is made when the server starts, with the rights below; the agent when an AI is chosen. Each
right is given once, so what the maintainer takes away at Roles stays away. While someone else fills
the role (a person, a group, an agent that ever had a key), it gets no rights here: nobody else's
reach grows by an update.
"""

from __future__ import annotations

from dataclasses import replace

from mvd.core import builtin
from mvd.core.builtin import Right
from mvd.core.context import Core
from mvd.core.i18n import DEFAULT_LANGUAGE, translate
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode, RoleTemplate
from mvd.core.proposals import CONCIERGE

# What it reads and what it may change. The value of a secret, conversations between others, files,
# rights, keys and settings are not in it. What of this waits for an approval is decided per call
# (``mvd.concierge.runner``); risky actions are never in a template and stand in :data:`RIGHTS`.
OWN = RoleTemplate(
    "concierge-ai",
    "role.concierge_ai",
    (
        "concierge.case.close",
        "concierge.case.note",
        "concierge.case.read",
        "core.audit.read",
        "core.principal.read",
        "core.push.send",
        "core.push.urgent",
        "core.role.read",
        "core.service.read",
        "core.settings.read",
        "docs.log.read",
        "docs.log.write",
        "docs.page.meta",
        "docs.page.propose",
        "docs.page.read",
        "docs.page.write",
        "docs.register.define",
        "docs.register.read",
        "docs.register.write",
        "docs.value.read",
        "docs.value.write",
        "monitoring.check.run",
        "monitoring.incident.close",
        "monitoring.incident.read",
        "monitoring.registry.read",
        "monitoring.status.read",
        "monitoring.visitors.view",
        "security.folder.create",
        "security.folder.read",
        "system.certificate.read",
        "system.dns.manage",
        "system.dns.read",
        "system.domain.manage",
        "system.domain.read",
        "system.inventory.expect",
        "system.machine.read",
        "system.route.apply",
        "system.route.preview",
        "system.route.read",
        "system.route.recheck",
        "system.route.rollback",
        "tasks.board.manage",
        "tasks.task.close",
        "tasks.task.comment",
        "tasks.task.create",
        "tasks.task.move",
        "tasks.task.read",
        "tasks.task.update",
    ),
)
RIGHTS = (
    Right("concierge-keeper", template=True),
    Right(OWN.name, template=True),
    Right("core.mail.send"),  # by name: no template gives it
    Right("monitoring.registry.manage", mode=Mode.APPROVE),
    Right("security.secret.move", mode=Mode.APPROVE),
    Right("system.dns.publish", mode=Mode.APPROVE),
    Right("system.route.publish", mode=Mode.APPROVE),
)
# What the role was given by hand before it came with MVD. In mode ``approve`` these would make
# everything wait, also what the rights above let it do at once.
BEFORE = ("monitoring-operator", "system-operator")


def make_role(core: Core) -> None:
    """The role with its rights, when the server starts."""
    with core.store.unit() as conn:
        given = {str(r[0]) for r in conn.execute("SELECT name FROM concierge_ai_given")}
        role = core.roles.role_by_name(CONCIERGE)
        if role is not None and given.issuperset(r.name for r in RIGHTS):
            return
        if role is None:
            about = translate("role.concierge.about", DEFAULT_LANGUAGE)
            role = builtin.role(core, CONCIERGE, about)
        if builtin.used_by_others(core, role):
            return
        if not given:
            builtin.take_back(core, role, BEFORE, Mode.APPROVE)
        for right in RIGHTS:
            if right.name not in given:
                builtin.give(core, role, right)
                conn.execute("INSERT INTO concierge_ai_given (name) VALUES (?)", (right.name,))


def make_agent(core: Core) -> None:
    """The agent in the role, once. Taken out of the role by hand, it stays out."""
    if agent_id(core) is not None:
        return
    make_role(core)  # in case it did not work out when the server started
    with core.store.unit():
        role = core.roles.role_by_name(CONCIERGE)
        if role is not None and agent_id(core) is None:
            remember(core, builtin.agent(core, role, CONCIERGE).id)


def agent_id(core: Core) -> str | None:
    with core.store.reading() as conn:
        row = conn.execute("SELECT agent FROM concierge_ai_self").fetchone()
    return str(row[0]) if row is not None else None


def acting(core: Core) -> Principal | None:
    """That agent in the ``concierge`` role only, or None while it does not fill the role itself
    or one of them is off."""
    own = agent_id(core)
    found = core.identities.get(own) if own is not None else None
    if found is None or not found.active or found.kind is not Kind.AGENT:
        return None
    role = core.roles.role_by_name(CONCIERGE)
    if role is None or not role.active:
        return None
    assignment = core.roles.live_assignment_of(role.id, found)
    if assignment is None:
        return None
    # In this role, not its others. Its single rights add up, as for anybody; what it decides
    # for somebody else is narrowed to the role (``proposals.as_concierge``).
    return replace(found, assignment=assignment.id, role=role.name, roles=(role.name,), adds=True)


def works_in(core: Core, agent: str) -> str | None:
    who = acting(core)
    return who.assignment if who is not None and who.id == agent else None


def remember(core: Core, agent: str) -> None:
    with core.store.unit() as conn:
        conn.execute("INSERT INTO concierge_ai_self (one, agent) VALUES (1, ?)", (agent,))
