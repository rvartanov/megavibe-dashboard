"""Monitoring: Checks, incidents, alerts, the status tree, servers and backups.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("monitoring.overview.read", Risk.READ, "action.monitoring.overview.read"),)

DOMAIN = Domain(
    name="monitoring",
    label="domain.monitoring",
    icon="activity",
    actions=ACTIONS,
    nav=(NavItem("/monitoring", "domain.monitoring", "activity", "monitoring.overview.read"),),
    order=50,
)
