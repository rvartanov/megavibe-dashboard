"""The actions of the system domain and the role templates over them.

``system.route.publish`` is a ``risky`` action: any change that makes a route public
(access ``funnel`` or ``public``), through apply or through rollback. ``system.intent.abandon``
is the other: it gives up an unfinished change without undoing it. Core grants a risky action
only by its exact name, so no role template, no ``system.*`` and no ``*`` ever hands it out.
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
)

READ_ACTIONS = (ROUTE_READ, DOMAIN_READ, CERTIFICATE_READ)

ROLES = (
    RoleTemplate("system-viewer", "role.system_viewer", READ_ACTIONS),
    RoleTemplate(
        "system-operator",
        "role.system_operator",
        (*READ_ACTIONS, ROUTE_PREVIEW, ROUTE_APPLY, ROUTE_ROLLBACK, ROUTE_RECHECK, DOMAIN_MANAGE),
    ),
)
