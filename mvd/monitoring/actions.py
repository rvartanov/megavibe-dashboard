"""The actions of the monitoring domain and the role templates over them.

``monitoring.observation.record`` is meant for agents with a restricted token scoped to
one check (``check:<check-id>``): it can report for that check and nothing else. No action
here is ``risky``: the worst a holder can do is run the registry's own checks, report for
one check or close an incident, and every one of those is audited.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate

STATUS_READ = "monitoring.status.read"
INCIDENT_READ = "monitoring.incident.read"
CHECK_RUN = "monitoring.check.run"
OBSERVATION_RECORD = "monitoring.observation.record"
INCIDENT_CLOSE = "monitoring.incident.close"

ACTIONS = (
    Action(STATUS_READ, Risk.READ, "action.monitoring.status.read"),
    Action(INCIDENT_READ, Risk.READ, "action.monitoring.incident.read"),
    # A check run is a gate step before the measuring, so it cannot be proposed yet.
    Action(CHECK_RUN, Risk.WRITE, "action.monitoring.check.run", proposable=False),
    Action(OBSERVATION_RECORD, Risk.WRITE, "action.monitoring.observation.record"),
    Action(INCIDENT_CLOSE, Risk.WRITE, "action.monitoring.incident.close"),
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
