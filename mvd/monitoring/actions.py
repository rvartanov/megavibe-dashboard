"""The actions of the monitoring domain and the role templates over them.

``monitoring.observation.record`` is meant for agents with a restricted token scoped to
one check (``check:<check-id>``): it can report for that check and nothing else.

Only ``monitoring.registry.manage`` is ``risky``: a check makes the server call the address it
names, also an internal one, and a check that is removed watches nothing any more. The other
actions run the checks that exist, report for one or close an incident.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate

STATUS_READ = "monitoring.status.read"
INCIDENT_READ = "monitoring.incident.read"
CHECK_RUN = "monitoring.check.run"
OBSERVATION_RECORD = "monitoring.observation.record"
INCIDENT_CLOSE = "monitoring.incident.close"
REGISTRY_READ = "monitoring.registry.read"
REGISTRY_MANAGE = "monitoring.registry.manage"

ACTIONS = (
    Action(STATUS_READ, Risk.READ, "action.monitoring.status.read"),
    Action(INCIDENT_READ, Risk.READ, "action.monitoring.incident.read"),
    # A check run is a gate step before the measuring, so it cannot be proposed yet.
    Action(CHECK_RUN, Risk.WRITE, "action.monitoring.check.run", proposable=False),
    Action(OBSERVATION_RECORD, Risk.WRITE, "action.monitoring.observation.record"),
    Action(INCIDENT_CLOSE, Risk.WRITE, "action.monitoring.incident.close"),
    # The settings hold whole addresses, sometimes with a key, which the status never shows:
    # so this is in no role template, and a role does not get it by an upgrade.
    Action(REGISTRY_READ, Risk.READ, "action.monitoring.registry.read"),
    Action(REGISTRY_MANAGE, Risk.RISKY, "action.monitoring.registry.manage"),
)

READ_ACTIONS = (STATUS_READ, INCIDENT_READ)

ROLES = (
    RoleTemplate("monitoring-watcher", "role.monitoring_watcher", READ_ACTIONS),
    RoleTemplate(
        "monitoring-operator",
        "role.monitoring_operator",
        (*READ_ACTIONS, CHECK_RUN, INCIDENT_CLOSE),
    ),
)

SCOPE_PREFIX = "check:"
