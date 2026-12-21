"""AI: Agents, models and providers, budget and MCP servers.

Not moved into MVD yet; this domain only holds its name and actions. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain

ACTIONS = (Action("ai.overview.read", Risk.READ, "action.ai.overview.read"),)

DOMAIN = Domain(
    name="ai",
    label="domain.ai",
    icon="bot",
    actions=ACTIONS,
    # No menu entry until the domain is built (ADR 0011).
    order=70,
)
