"""AI: Agents, models and providers, budget and MCP servers.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("ai.overview.read", Risk.READ, "action.ai.overview.read"),)

DOMAIN = Domain(
    name="ai",
    label="domain.ai",
    icon="bot",
    actions=ACTIONS,
    nav=(NavItem("/ai", "domain.ai", "bot", "ai.overview.read"),),
    order=70,
)
