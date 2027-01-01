"""The domain contract: what every domain hands to the app.

A domain is a sub-package of ``mvd`` that exposes one ``DOMAIN`` object. The
assembly (``mvd.app``) collects them, registers their actions, role templates
and database schemas, mounts their routers under ``/api/<name>`` and builds
the menu from their navigation entries. A domain never imports another
domain; it talks to the rest through ``core`` (actions, events, the store).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from fastapi import APIRouter

from mvd.core.actions import Action
from mvd.core.aiport import AiPort
from mvd.core.files import FileHost
from mvd.core.heartbeat import Job
from mvd.core.home_devices import HomeDevices
from mvd.core.identity import Principal
from mvd.core.links import LinkResolver
from mvd.core.machine_checks import MachineChecks
from mvd.core.packages import Part
from mvd.core.permissions import RoleTemplate
from mvd.core.removal import Leaving
from mvd.core.search import Source
from mvd.core.settings import SecretStore, Setting, TopicStatus
from mvd.core.storage import Schema
from mvd.core.taskport import TaskMirror, TaskPort
from mvd.core.tools import InstructionCheck, Tool
from mvd.core.visits import Visits

if TYPE_CHECKING:
    from mvd.core.context import Core


class Status(StrEnum):
    OK = "ok"
    WARNING = "warning"
    DOWN = "down"


@dataclass(frozen=True)
class Health:
    """The one status shape every domain (and later every machine) reports."""

    status: Status
    reason: str = ""
    time: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    def to_json(self) -> dict[str, str]:
        return {"status": self.status.value, "reason": self.reason, "time": self.time}


NAV_GROUPS = ("estate", "ai", "access", "none")


@dataclass(frozen=True)
class NavItem:
    """One menu entry. ``label`` is an i18n key, ``icon`` a design-system icon name,
    ``action`` the read action a principal needs to see it; ``also`` are other read actions
    that each show it too (a page with parts that need different rights). ``group`` is the
    menu group it sits in (ADR 0011): ``estate``, ``ai``, ``access`` or ``none`` (top level,
    like Reception)."""

    path: str
    label: str
    icon: str
    action: str
    also: tuple[str, ...] = ()
    group: str = "none"

    def __post_init__(self) -> None:
        if self.group not in NAV_GROUPS:
            raise ValueError(f"unknown menu group: {self.group}")

    def visible(self, allowed: Collection[str]) -> bool:
        """Whether a principal holding ``allowed`` sees this entry."""
        return self.action in allowed or any(a in allowed for a in self.also)


@dataclass(frozen=True)
class Domain:
    name: str
    label: str
    icon: str
    actions: Sequence[Action] = ()
    # Where each action belongs on the pages about rights (:mod:`mvd.core.packages`).
    packages: Sequence[Part] = ()
    # Actions that ask for more than a right, with the check of that: whether this principal can do
    # it on this place (a scope, or None for everywhere). Only the pages about rights ask it.
    also_asks: Mapping[str, Callable[[Core, Principal, str, str | None], bool]] = field(
        default_factory=dict
    )
    roles: Sequence[RoleTemplate] = ()
    schemas: Sequence[Schema] = ()
    nav: Sequence[NavItem] = ()
    router: Callable[[Core], APIRouter] | None = None
    health: Callable[[Core], Health] | None = None
    # The tools this domain offers on the MCP server at ``/mcp``.
    tools: Callable[[Core], Sequence[Tool]] | None = None
    # Tools that come and go while MVD runs (ADR 0027): asked again for every list and every
    # call, for this caller alone. One with the name of a tool above is left out.
    live_tools: Callable[[Core, Principal], Sequence[Tool]] | None = None
    # What of this domain a new connection sees, chosen while connecting (ADR 0027 decision 34; only
    # the modules domain gives one). It refuses what this person may not choose, before anything is
    # made; what it gives back stores the choice for the connection, in the same transaction.
    sees: Callable[[Core, Principal, frozenset[str]], Callable[[str], None]] | None = None
    # Subscribes this domain's event handlers on ``core.events``; called once per core, after
    # it is built (so also in a command-line process that publishes events).
    listen: Callable[[Core], None] | None = None
    # Checks a person's instruction that a tool call names (``mvd_instruction``): only the
    # domain that keeps the instruction knows whether it is real. Core builds the principal.
    instructions: Callable[[Core], InstructionCheck] | None = None
    # The server settings this domain keeps (ADR 0011 decision 7); core serves them all
    # under ``/api/core/settings`` and the Settings page shows one card per topic.
    settings: Sequence[Setting] = ()
    # The status lines this domain gives for Settings cards (vault, DNS, this server, ...);
    # each says whether its part works and, if not, what is missing. Never a secret or path.
    setup: Callable[[Core], Sequence[TopicStatus]] | None = None
    # The port where MVD keeps the secrets set on the Settings page (only the security
    # domain gives one: the vault folder ``mvd/``).
    secret_store: Callable[[Core], SecretStore] | None = None
    # The port through which machine agents measure checks (only the monitoring domain
    # gives one; the system domain uses it).
    machine_checks: Callable[[Core], MachineChecks] | None = None
    # Where the totals of the public sites go that machine agents count (monitoring as well).
    visits: Callable[[Core], Visits] | None = None
    home_devices: Callable[[Core], HomeDevices] | None = None
    # The background work this domain runs from a timer (Settings > Background work shows
    # the last run of each and says when one is late).
    jobs: Sequence[Job] = ()
    # What the one search (``GET /api/core/search``, tool ``mvd_search``) finds in this
    # domain; each source gives back only what the caller may read.
    search: Callable[[Core], Sequence[Source]] | None = None
    # For a scope type of this domain that has one spelling (``github``): whether a scope is
    # in that form. A grant or an exception in another form is refused.
    scope_checks: Mapping[str, Callable[[str], bool]] = field(default_factory=dict)
    # The one task list (ADR 0015 decision 12): only the tasks domain gives the port, and a
    # domain whose own things have a task there gives how to write that task's status back.
    # The providers of a model, for every function that asks one (ADR 0029).
    ai_port: Callable[[Core], AiPort] | None = None
    task_port: Callable[[Core], TaskPort] | None = None
    task_mirrors: Callable[[Core], Mapping[str, TaskMirror]] | None = None
    # The kinds of reference this domain owns (ADR 0015 decision 4), each with how to find
    # its title and state for one viewer; other domains ask through ``core.links``.
    links: Callable[[Core], Mapping[str, LinkResolver]] | None = None
    # The kinds of thing of this domain that files can go with (ADR 0020), each with the right
    # that reading, writing and managing one takes; core keeps and serves the files.
    file_hosts: Callable[[Core], Sequence[FileHost]] | None = None
    # What this domain holds of an agent that is removed (:mod:`mvd.core.removal`).
    leaving: Callable[[Core], Leaving] | None = None
    # Whether the portal may ask the browser for the microphone now (only the ai domain says
    # so, ADR 0022 decision 10); without a yes the page's policy keeps it off.
    microphone: Callable[[Core], bool] | None = None
    # Lower numbers come first in the menu.
    order: int = 100
