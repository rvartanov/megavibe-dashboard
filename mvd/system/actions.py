"""The actions of the system domain and the role templates over them.

``system.route.publish`` is the one ``risky`` action: any change that makes a route public
(access ``funnel`` or ``public``), through apply or through rollback. Core grants it only by its
exact name, so no role template, no ``system.*`` and no ``*`` ever hands it out. Everything
else stays inside the machine or the tailnet.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate

ROUTE_READ = "system.route.read"
ROUTE_PREVIEW = "system.route.preview"
ROUTE_APPLY = "system.route.apply"
ROUTE_PUBLISH = "system.route.publish"
ROUTE_ROLLBACK = "system.route.rollback"
DOMAIN_READ = "system.domain.read"
DOMAIN_MANAGE = "system.domain.manage"
CERTIFICATE_READ = "system.certificate.read"

ACTIONS = (
    Action(ROUTE_READ, Risk.READ, "action.system.route.read"),
    Action(ROUTE_PREVIEW, Risk.WRITE, "action.system.route.preview"),
    Action(ROUTE_APPLY, Risk.WRITE, "action.system.route.apply"),
    Action(ROUTE_PUBLISH, Risk.RISKY, "action.system.route.publish"),
    Action(ROUTE_ROLLBACK, Risk.WRITE, "action.system.route.rollback"),
    Action(DOMAIN_READ, Risk.READ, "action.system.domain.read"),
    Action(DOMAIN_MANAGE, Risk.WRITE, "action.system.domain.manage"),
    Action(CERTIFICATE_READ, Risk.READ, "action.system.certificate.read"),
)

READ_ACTIONS = (ROUTE_READ, DOMAIN_READ, CERTIFICATE_READ)

ROLES = (
    RoleTemplate("system-viewer", "role.system_viewer", READ_ACTIONS),
    RoleTemplate(
        "system-operator",
        "role.system_operator",
        (*READ_ACTIONS, ROUTE_PREVIEW, ROUTE_APPLY, ROUTE_ROLLBACK, DOMAIN_MANAGE),
    ),
)
