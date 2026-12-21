"""Monitoring: the watchdog of the estate.

It watches systems (network > machine > service) through checks of named monitor types.
When a check stays wrong, it opens an incident, tells the rest of MVD through the core
events ``monitoring.incident.opened`` and ``monitoring.incident.closed`` and sends a
notice. Checks and alerts work without AI. See ``docs/domains/monitoring.md``.
"""

from __future__ import annotations

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem
from mvd.core.tools import Tool
from mvd.monitoring import web
from mvd.monitoring.actions import ACTIONS, ROLES, STATUS_READ
from mvd.monitoring.model import ObservationError
from mvd.monitoring.registry import Registry, RegistryError
from mvd.monitoring.service import (
    BadTimezone,
    Busy,
    NotConfigured,
    NotPushCheck,
    Service,
    Settings,
    TooSoon,
    UnknownCheck,
    check_environment,
    load_registry,
)
from mvd.monitoring.store import SCHEMA

# What the command line reports as a plain message instead of a traceback.
USER_ERRORS = (
    RegistryError,
    NotConfigured,
    UnknownCheck,
    NotPushCheck,
    Busy,
    TooSoon,
    BadTimezone,
    ObservationError,
)

__all__ = [
    "DOMAIN",
    "USER_ERRORS",
    "Registry",
    "RegistryError",
    "Service",
    "Settings",
    "check_environment",
    "domain",
    "load_registry",
]


def domain(settings: Settings | None = None) -> Domain:
    """The domain; ``settings`` choose the registry and replace the outside world in tests."""

    def router(core: Core) -> APIRouter:
        return web.router(core, settings)

    def health(core: Core) -> Health:
        return Service(core, settings).health()

    def tools(core: Core) -> list[Tool]:
        return web.tools(core, settings)

    return Domain(
        name="monitoring",
        label="domain.monitoring",
        icon="activity",
        actions=ACTIONS,
        roles=ROLES,
        schemas=(SCHEMA,),
        nav=(NavItem("/monitoring", "domain.monitoring", "activity", STATUS_READ, group="estate"),),
        router=router,
        health=health,
        tools=tools,
        order=50,
    )


DOMAIN = domain()
