"""Docs: The estate wiki: how it works and what was decided, runbooks and the log.

Not moved into MVD yet; this domain only holds its name and actions. Its
code arrives, rewritten onto ``mvd.core``, in its own change.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.domain import Domain

ACTIONS = (Action("docs.overview.read", Risk.READ, "action.docs.overview.read"),)

DOMAIN = Domain(
    name="docs",
    label="domain.docs",
    icon="book-open",
    actions=ACTIONS,
    # No menu entry until the domain is built (ADR 0011).
    order=30,
)
