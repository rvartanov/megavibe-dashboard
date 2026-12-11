"""Docs: The estate wiki: how it works and what was decided, runbooks and the log.

Not moved into MVD yet; this domain only claims its place in the menu. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain, NavItem

ACTIONS = (Action("docs.overview.read", Risk.READ, "action.docs.overview.read"),)

DOMAIN = Domain(
    name="docs",
    label="domain.docs",
    icon="book-open",
    actions=ACTIONS,
    nav=(NavItem("/docs", "domain.docs", "book-open", "docs.overview.read"),),
    order=30,
)
