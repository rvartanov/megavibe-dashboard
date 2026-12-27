"""The actions of the system domain and the role templates over them.

``system.route.publish`` is a ``risky`` action: any change that makes a route public (access
``funnel`` or ``public``), through apply or through rollback. ``system.dns.publish`` is its DNS
twin: any DNS change that touches a record resolving for the public. ``system.intent.abandon``
is another: it gives up an unfinished change without undoing it. ``system.machine.manage`` makes
a machine and its enrolment code, which becomes an agent token. Core grants a risky action only
by its exact name, so no role template, no ``system.*`` and no ``*`` ever hands it out.
Everything else stays inside the machine or the tailnet.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate

ROUTE_READ = "system.route.read"
ROUTE_PREVIEW = "system.route.preview"
ROUTE_APPLY = "system.route.apply"
ROUTE_PUBLISH = "system.route.publish"
ROUTE_ROLLBACK = "system.route.rollback"
ROUTE_RECHECK = "system.route.recheck"
INTENT_ABANDON = "system.intent.abandon"
DOMAIN_READ = "system.domain.read"
DOMAIN_MANAGE = "system.domain.manage"
CERTIFICATE_READ = "system.certificate.read"
MACHINE_READ = "system.machine.read"
MACHINE_MANAGE = "system.machine.manage"
INVENTORY_EXPECT = "system.inventory.expect"
AGENT_POLL = "system.agent.poll"
DNS_READ = "system.dns.read"
DNS_MANAGE = "system.dns.manage"
DNS_PUBLISH = "system.dns.publish"
AGENT_REPORT = "system.agent.report"
MACHINE_ACTIONS = "system.machine.actions"
MACHINE_SUDO = "system.machine.sudo"
MACHINE_SSH = "system.machine.ssh"
MACHINE_ROOT = "system.machine.root"
# What asks for more than a right: a role with it on that machine by name, and the machine's own
# policy. By the word that policy has for each.
ORDER_RIGHTS = {
    MACHINE_ACTIONS: "actions",
    MACHINE_SUDO: "sudo",
    MACHINE_SSH: "ssh",
    MACHINE_ROOT: "root",
}
MACHINE_STOP = "system.machine.stop"
MACHINE_RESUME = "system.machine.resume"
SESSION_READ = "system.session.read"

ACTIONS = (
    # Route changes run in several audited steps under more than one action name, so
    # one proposal cannot carry them yet (ADR 0003 decision 15).
    Action(ROUTE_READ, Risk.READ, "action.system.route.read"),
    Action(ROUTE_PREVIEW, Risk.WRITE, "action.system.route.preview", proposable=False),
    Action(ROUTE_APPLY, Risk.WRITE, "action.system.route.apply", proposable=False),
    Action(ROUTE_PUBLISH, Risk.RISKY, "action.system.route.publish", proposable=False),
    Action(ROUTE_ROLLBACK, Risk.WRITE, "action.system.route.rollback", proposable=False),
    Action(ROUTE_RECHECK, Risk.WRITE, "action.system.route.recheck", proposable=False),
    Action(INTENT_ABANDON, Risk.RISKY, "action.system.intent.abandon", proposable=False),
    Action(DOMAIN_READ, Risk.READ, "action.system.domain.read"),
    Action(DOMAIN_MANAGE, Risk.WRITE, "action.system.domain.manage", proposable=False),
    Action(CERTIFICATE_READ, Risk.READ, "action.system.certificate.read"),
    # Machines (ADR 0006). Making a machine hands out an enrolment code that becomes a
    # token, so it is risky; the agent's own actions are granted only scoped to its machine.
    Action(MACHINE_READ, Risk.READ, "action.system.machine.read"),
    Action(MACHINE_MANAGE, Risk.RISKY, "action.system.machine.manage", proposable=False),
    # Saying that something new on a machine belongs there changes nothing on the machine.
    Action(INVENTORY_EXPECT, Risk.WRITE, "action.system.inventory.expect"),
    Action(AGENT_POLL, Risk.READ, "action.system.agent.poll", proposable=False),
    Action(AGENT_REPORT, Risk.WRITE, "action.system.agent.report", proposable=False),
    # Orders for a machine (ADR 0016). Each right is granted by its exact name and works only
    # for a role, with a grant on that one machine (``orders.py`` checks both).
    Action(MACHINE_ACTIONS, Risk.RISKY, "action.system.machine.actions", proposable=False),
    Action(MACHINE_SUDO, Risk.RISKY, "action.system.machine.sudo", proposable=False),
    # Any command, only within a session (decision 7).
    Action(MACHINE_SSH, Risk.RISKY, "action.system.machine.ssh", proposable=False),
    Action(MACHINE_ROOT, Risk.RISKY, "action.system.machine.root", proposable=False),
    # Stopping is for everyone who sees the machines; starting again is a person's decision.
    Action(MACHINE_STOP, Risk.WRITE, "action.system.machine.stop", proposable=False),
    Action(
        MACHINE_RESUME,
        Risk.RISKY,
        "action.system.machine.resume",
        person_decides=True,
        proposable=False,
    ),
    Action(SESSION_READ, Risk.READ, "action.system.session.read"),
    # DNS at the provider (ADR 0006 decision 6). A change that touches a record resolving
    # for the public is recorded under publish (exact grant) and needs manage too.
    Action(DNS_READ, Risk.READ, "action.system.dns.read"),
    Action(DNS_MANAGE, Risk.WRITE, "action.system.dns.manage", proposable=False),
    Action(DNS_PUBLISH, Risk.RISKY, "action.system.dns.publish", proposable=False),
)

READ_ACTIONS = (ROUTE_READ, DOMAIN_READ, CERTIFICATE_READ, MACHINE_READ, DNS_READ)

ROLES = (
    RoleTemplate("system-viewer", "role.system_viewer", (*READ_ACTIONS, MACHINE_STOP)),
    RoleTemplate(
        "system-operator",
        "role.system_operator",
        (
            *READ_ACTIONS,
            MACHINE_STOP,
            ROUTE_PREVIEW,
            ROUTE_APPLY,
            ROUTE_ROLLBACK,
            ROUTE_RECHECK,
            DOMAIN_MANAGE,
            DNS_MANAGE,
            INVENTORY_EXPECT,
        ),
    ),
)
