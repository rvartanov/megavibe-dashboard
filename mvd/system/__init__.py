"""System services: routes and certificates (Laddy the Caddy rewritten onto core).

MVD runs and manages its own Caddy instance on the machine, with loopback targets only. This
domain keeps the routes (with one rollback point), previews every change with Caddy's own
validation and Tailscale ownership checks, applies it and shows the domains and certificates.
Making a route public is a separate, risky action. See ``docs/domains/system.md``.
"""

from __future__ import annotations

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.tools import Tool
from mvd.system import web
from mvd.system.actions import ACTIONS, DNS_READ, MACHINE_READ, ROLES, ROUTE_READ
from mvd.system.dns import SharedDns
from mvd.system.errors import RouteError, RuntimeFailure, StateError, SystemProblem
from mvd.system.runtime import CaddyRuntime
from mvd.system.service import (
    Service,
    Settings,
    SharedService,
    check_environment,
    settings_from_env,
)
from mvd.system.store import SCHEMA


class RuntimeHandle:
    """A Caddy this process started; :meth:`stop` ends it (an adopted one is left alone)."""

    def __init__(self, runtime: CaddyRuntime) -> None:
        self._runtime = runtime

    def stop(self) -> None:
        self._runtime.stop()


def start(core: Core, settings: Settings) -> RuntimeHandle | None:
    """Start the managed Caddy with the stored routes, or adopt one that is running.

    Returns None when nothing was configured or an instance was adopted.
    """
    started = Service(core, settings).start_runtime()
    return None if started is None else RuntimeHandle(started)


# What the command line reports as a plain message instead of a traceback.
USER_ERRORS = (SystemProblem,)

__all__ = [
    "DOMAIN",
    "USER_ERRORS",
    "RouteError",
    "RuntimeFailure",
    "RuntimeHandle",
    "Service",
    "Settings",
    "SharedService",
    "StateError",
    "SystemProblem",
    "check_environment",
    "domain",
    "settings_from_env",
    "start",
]


def domain(settings: Settings | None = None) -> Domain:
    """The domain; ``settings`` choose Caddy and Tailscale (tests replace the outside world)."""

    # One service per core: its certificate cache is what keeps /health cheap.
    shared = SharedService(settings)
    # One DNS reader per core, shared by the page and the Concierge's tools.
    dns = SharedDns()

    def router(core: Core) -> APIRouter:
        return web.router(core, settings, shared, dns)

    def tools(core: Core) -> list[Tool]:
        return web.tools(core, dns)

    def health(core: Core) -> Health:
        try:
            return shared.get(core).health()
        except SystemProblem:
            return Health(Status.WARNING, "a system setting is not valid")

    return Domain(
        name="system",
        label="domain.system",
        icon="server",
        actions=ACTIONS,
        roles=ROLES,
        schemas=(SCHEMA,),
        # Machines and DNS have their own read actions: either also opens the page.
        nav=(
            NavItem(
                "/system",
                "domain.system",
                "server",
                ROUTE_READ,
                also=(MACHINE_READ, DNS_READ),
                group="estate",
            ),
        ),
        router=router,
        tools=tools,
        health=health,
        order=60,
    )


DOMAIN = domain()
