"""Communication: Conversations and tasks between people and agents, the secure inbox, file sharing
and notifications.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("communication.overview.read", Risk.READ, "action.communication.overview.read"),)

DOMAIN = Domain(
    name="communication",
    label="domain.communication",
    icon="bell",
    actions=ACTIONS,
    nav=(
        NavItem(
            "/communication",
            "domain.communication",
            "bell",
            "communication.overview.read",
        ),
    ),
    order=20,
)
