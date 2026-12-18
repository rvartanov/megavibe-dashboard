"""Security and access: Who may do what, the vault, the access register and what is exposed.

The vault (``vault``) reads and writes the Secrets Service file format, so the
service can move in without re-encryption (``docs/migration/secrets-service.md``).
Its actions, API and pages arrive, rewritten onto ``mvd.core``, in their own changes.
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
