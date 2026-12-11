"""Security and access: Who may do what, the vault, the access register and what is exposed.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("security.overview.read", Risk.READ, "action.security.overview.read"),)

DOMAIN = Domain(
    name="security",
    label="domain.security",
    icon="shield",
    actions=ACTIONS,
    nav=(NavItem("/security", "domain.security", "shield", "security.overview.read"),),
    order=40,
)
