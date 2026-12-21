"""Docs: the estate wiki (ADR 0013 decision 10), first part: pages.

Pages with a path, a title and a Markdown text; every save is a new version that is kept
forever (author, time, reason and source), with history, the changed lines between two
versions, restore as a new version, an owner per page and a simple search. The MCP tools
keep the hub's handbook names (``hb_*``). Registers, values, the decision log, proposals and
the import of the hub's handbook arrive in their own changes. See ``docs/domains/docs.md``.

Actions:

- ``docs.page.read`` (read): the whole wiki; reading is not scoped.
- ``docs.page.write`` (write): a new version of a page, also a restore, on ``page:<path>``.
  Nothing is lost by a write (every version stays), so it is not risky.
- ``docs.page.meta`` (write): who answers for a page, on ``page:<path>``. The owner is a
  label, not a right: who may write a page comes from grants only, so naming an owner
  hands out nothing and is a plain, audited write.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.permissions import RoleTemplate
from mvd.docs import web
from mvd.docs.pages import PAGE_META, PAGE_READ, PAGE_WRITE, SCHEMA, Pages

ACTIONS = (
    Action(PAGE_READ, Risk.READ, "action.docs.page.read"),
    Action(PAGE_WRITE, Risk.WRITE, "action.docs.page.write"),
    Action(PAGE_META, Risk.WRITE, "action.docs.page.meta"),
)

ROLES = (
    RoleTemplate("docs-reader", "role.docs_reader", (PAGE_READ,)),
    RoleTemplate("docs-editor", "role.docs_editor", (PAGE_READ, PAGE_WRITE, PAGE_META)),
)


def health(core: Core) -> Health:
    """The wiki's tables answer."""
    Pages(core.store).count()
    return Health(Status.OK)


DOMAIN = Domain(
    name="docs",
    label="domain.docs",
    icon="book-open",
    actions=ACTIONS,
    roles=ROLES,
    schemas=(SCHEMA,),
    nav=(NavItem("/docs", "domain.docs", "book-open", PAGE_READ, group="estate"),),
    router=web.router,
    health=health,
    tools=web.tools,
    order=30,
)
