"""Security and access: who may do what, the vault, the access register and what is exposed.

The vault (``vault``) reads and writes the Secrets Service file format, so the service can
move in without re-encryption (``docs/migration/secrets-service.md``). The API under
``/api/security`` lists folders and item names, reads and writes values and searches names;
every route goes through core permissions with a ``vault:<folder>`` scope. ``mvd security import``
turns Secrets Service tokens into principals with the same reach (``importer``). The
compatibility API and the vault page arrive in their own changes. See ``docs/domains/security.md``.
"""

from __future__ import annotations

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.tools import Tool
from mvd.security import web
from mvd.security.actions import ACTIONS, OVERVIEW_READ, ROLES
from mvd.security.importer import SCHEMA
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import VaultError

__all__ = ["DOMAIN", "Settings", "domain"]


def domain(settings: Settings | None = None) -> Domain:
    """The domain; ``settings`` choose the vault in tests."""

    def router(core: Core) -> APIRouter:
        return web.router(core, settings)

    def tools(core: Core) -> list[Tool]:
        return web.tools(core, settings)

    def health(core: Core) -> Health:
        try:
            Service(settings).vault()
        except NotConfigured:
            return Health(Status.OK, "no vault configured")
        except VaultError as exc:
            return Health(Status.WARNING, f"vault unavailable: {exc}")
        return Health(Status.OK)

    return Domain(
        name="security",
        label="domain.security",
        icon="shield",
        actions=ACTIONS,
        roles=ROLES,
        nav=(NavItem("/security", "domain.security", "shield", OVERVIEW_READ, group="estate"),),
        router=router,
        tools=tools,
        health=health,
        schemas=(SCHEMA,),
        order=40,
    )


DOMAIN = domain()
