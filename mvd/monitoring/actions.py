"""The actions of the monitoring domain and the role templates over them.

``monitoring.observation.record`` is meant for agents with a restricted token scoped to
one check (``check:<check-id>``): it can report for that check and nothing else.

``monitoring.visitors.view`` stands apart from the other rights to read: how many people visit a
site is no business of whoever watches whether it is up.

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
ALERT_READ = "monitoring.alert.read"
REGISTRY_READ = "monitoring.registry.read"
REGISTRY_MANAGE = "monitoring.registry.manage"
VISITORS_VIEW = "monitoring.visitors.view"
DEVICE_READ = "monitoring.device.read"
DEVICE_MANAGE = "monitoring.device.manage"

ACTIONS = (
    Action(STATUS_READ, Risk.READ, "action.monitoring.status.read"),
    Action(INCIDENT_READ, Risk.READ, "action.monitoring.incident.read"),
    # A check run is a gate step before the measuring, so it cannot be proposed yet.
    Action(CHECK_RUN, Risk.WRITE, "action.monitoring.check.run", proposable=False),
    Action(OBSERVATION_RECORD, Risk.WRITE, "action.monitoring.observation.record"),
    Action(INCIDENT_CLOSE, Risk.WRITE, "action.monitoring.incident.close"),
    # Which alerts GitHub has open, on ``check:<check-id>``. It changes nothing, but a flaw that
    # is not fixed yet is not for everyone who sees the status: as a write it is in the log and
    # in no read-only template.
    Action(ALERT_READ, Risk.WRITE, "action.monitoring.alert.read", proposable=False),
    # What is watched and how, never a sign-in or a key in an address (``registry.dump``).
    Action(REGISTRY_READ, Risk.READ, "action.monitoring.registry.read"),
    Action(REGISTRY_MANAGE, Risk.RISKY, "action.monitoring.registry.manage"),
    Action(VISITORS_VIEW, Risk.READ, "action.monitoring.visitors.view"),
    # What is in somebody's house and which phone was seen when: risky, so no role template and
    # no pattern gives it, only its exact name.
    Action(DEVICE_READ, Risk.RISKY, "action.monitoring.device.read", proposable=False),
    Action(DEVICE_MANAGE, Risk.RISKY, "action.monitoring.device.manage", proposable=False),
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
