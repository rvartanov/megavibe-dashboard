"""Docs: the estate wiki (ADR 0013 decision 10), first part: pages.

Pages with a path, a title and a Markdown text; every save is a new version that is kept
forever (author, time, reason and source), with history, the changed lines between two
versions, restore as a new version, an owner per page and a simple search. The MCP tools
keep the hub's handbook names (``hb_*``). Registers with entries and checks (``reg_*``),
values (``hb_values``, ``hb_value``) and the decision log (``hb_log``, ``hb_log_read``) live
next to the pages, and so do proposed changes with their review (``hb_propose``,
``hb_proposals``, ``hb_review``). The hub's handbook moves in through
:mod:`mvd.docs.hub_import` (``mvd hub import``). See ``docs/domains/docs.md``.

Actions:

- ``docs.page.read`` (read): the whole wiki; reading is not scoped.
- ``docs.page.write`` (write): a new version of a page, also a restore, on ``page:<path>``.
  Nothing is lost by a write (every version stays), so it is not risky.
- ``docs.page.propose`` (write): propose a text, revise, comment and withdraw, on
  ``page:<path>``. It changes no page: a decision on a proposal is ``docs.page.write``.
- ``docs.page.meta`` (write): who answers for a page, on ``page:<path>``. The owner is a
  label, not a right: who may write a page comes from grants only, so naming an owner
  hands out nothing and is a plain, audited write.
- ``docs.register.read`` (read): registers, entries, their versions and the checks.
- ``docs.register.write`` (write): a new version of an entry, also retiring it, on
  ``register:<name>``; every version stays.
- ``docs.register.define`` (write): create a register or change its fields, on
  ``register:<name>``; old entries keep their data. Not in ``docs-editor``.
- ``docs.value.read`` (read): values; one that looks private is never shown.
- ``docs.value.write`` (write): set or remove a value, on ``value:<key>``; every version stays.
- ``docs.log.read`` (read) and ``docs.log.write`` (write): the log; lines only get added.
- ``docs.log.decide`` (write): record a line of kind ``decision``. Not in ``docs-editor``.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from fastapi import APIRouter

from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.heartbeat import Job
from mvd.core.identity import Principal
from mvd.core.links import LinkResolver, Target
from mvd.core.packages import Part
from mvd.core.permissions import RoleTemplate
from mvd.core.removal import Leaving
from mvd.core.taskport import WAITING, TaskMirror, TaskPortError
from mvd.core.tools import Tool
from mvd.docs import records, review, web
from mvd.docs.log import LOG_DECIDE, LOG_READ, LOG_WRITE
from mvd.docs.pages import PAGE_META, PAGE_READ, PAGE_WRITE, PageError, PageNotFound, Pages
from mvd.docs.proposals import LIVE, PAGE_PROPOSE, Proposals
from mvd.docs.registers import REGISTER_DEFINE, REGISTER_READ, REGISTER_WRITE, Registers
from mvd.docs.schema import SCHEMA
from mvd.docs.search import sources
from mvd.docs.values import VALUE_READ, VALUE_WRITE

ACTIONS = (
    Action(PAGE_READ, Risk.READ, "action.docs.page.read"),
    Action(PAGE_WRITE, Risk.WRITE, "action.docs.page.write"),
    Action(PAGE_PROPOSE, Risk.WRITE, "action.docs.page.propose"),
    Action(PAGE_META, Risk.WRITE, "action.docs.page.meta"),
    Action(REGISTER_READ, Risk.READ, "action.docs.register.read"),
    Action(REGISTER_WRITE, Risk.WRITE, "action.docs.register.write"),
    Action(REGISTER_DEFINE, Risk.WRITE, "action.docs.register.define"),
    Action(VALUE_READ, Risk.READ, "action.docs.value.read"),
    Action(VALUE_WRITE, Risk.WRITE, "action.docs.value.write"),
    Action(LOG_READ, Risk.READ, "action.docs.log.read"),
    Action(LOG_WRITE, Risk.WRITE, "action.docs.log.write"),
    Action(LOG_DECIDE, Risk.WRITE, "action.docs.log.decide"),
)

_READ = (PAGE_READ, REGISTER_READ, VALUE_READ, LOG_READ)
_EDIT = (*_READ, PAGE_WRITE, PAGE_PROPOSE, PAGE_META, REGISTER_WRITE, LOG_WRITE)

ROLES = (
    RoleTemplate("docs-reader", "role.docs_reader", _READ),
    # For an agent that may suggest but not write; without the values.
    RoleTemplate("docs-proposer", "role.docs_proposer", (PAGE_READ, PAGE_PROPOSE)),
    RoleTemplate("docs-editor", "role.docs_editor", _EDIT),
    # Who keeps the wiki: also shapes registers, sets values and records decisions.
    RoleTemplate(
        "docs-keeper",
        "role.docs_keeper",
        (*_EDIT, REGISTER_DEFINE, VALUE_WRITE, LOG_DECIDE),
    ),
)


def router(core: Core) -> APIRouter:
    api = web.router(core)
    api.include_router(records.router(core))
    api.include_router(review.router(core))
    return api


def tools(core: Core) -> list[Tool]:
    return [*web.tools(core), *review.tools(core), *records.tools(core)]


def health(core: Core) -> Health:
    """The wiki's tables answer."""
    Pages(core.store).count()
    return Health(Status.OK)


# The daily copy of the wiki to plain files (``mvd docs export``, ADR 0013 decision 11).
JOB_EXPORT = "docs.export"
JOBS = (Job(JOB_EXPORT, "settings.job.docs_export", "mvd docs export", timedelta(hours=26), False),)


def links(core: Core) -> dict[str, LinkResolver]:
    """What a reference to a wiki page shows, to who may read the wiki."""

    def page(who: Principal, ref: str) -> Target | None:
        if not core.permissions.allowed(who, PAGE_READ):
            return None
        try:
            found = Pages(core.store).page(ref)
        except (PageError, PageNotFound):
            return None
        return Target(found.title, f"#/docs?page={quote(found.path)}", "link.page")

    return {"page": page}


def _waiting_status(core: Core) -> TaskMirror:
    """How a change of a task reaches the entry of the register ``waiting`` it came from."""
    book = Registers(core.store)

    def write(who: Principal, key: str, status: str, task: str) -> None:
        try:
            book.set_status(who, WAITING, key, status, task)
        except PageError as exc:
            raise TaskPortError(str(exc)) from None

    return write


def leaving(core: Core) -> Leaving:
    """Pages keep the name of who wrote them and who answers for them; the overview says how
    many a removed agent still answers for. Its open proposals are withdrawn."""

    def goes(agent: str) -> dict[str, int]:
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM docs_proposal WHERE author = ? AND status IN (?, ?)",
                (agent, *LIVE),
            ).fetchone()
        return {"proposals": int(row[0])}

    def clear(agent: str, by: Principal) -> None:
        who = core.identities.get(agent)
        if who is not None:
            Proposals(core.store).withdraw_all(who, by, "agent removed")

    def stays(agent: str) -> dict[str, int]:
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM docs_page WHERE owner = ?", (agent,)
            ).fetchone()
        return {"pages": int(row[0])}

    return Leaving(goes=goes, stays=stays, clear=clear)


PACKAGES = (
    Part(
        "wiki",
        places=("page", "register", "value"),
        look=("docs.page.read", "docs.register.read", "docs.value.read", "docs.log.read"),
        work=("docs.page.propose",),
        manage=(
            "docs.page.write",
            "docs.page.meta",
            "docs.register.write",
            "docs.register.define",
            "docs.value.write",
            "docs.log.write",
            "docs.log.decide",
        ),
    ),
)


DOMAIN = Domain(
    name="docs",
    label="domain.docs",
    icon="book-open",
    actions=ACTIONS,
    packages=PACKAGES,
    roles=ROLES,
    schemas=(SCHEMA,),
    nav=(NavItem("/docs", "domain.docs", "book-open", PAGE_READ, group="estate"),),
    router=router,
    health=health,
    tools=tools,
    jobs=JOBS,
    links=links,
    search=sources,
    task_mirrors=lambda core: {WAITING: _waiting_status(core)},
    leaving=leaving,
    order=30,
)
