"""System services: Routes and certificates, DNS and the agent on each machine.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("system.overview.read", Risk.READ, "action.system.overview.read"),)

DOMAIN = Domain(
    name="system",
    label="domain.system",
    icon="server",
    actions=ACTIONS,
    nav=(NavItem("/system", "domain.system", "server", "system.overview.read"),),
    order=60,
)
