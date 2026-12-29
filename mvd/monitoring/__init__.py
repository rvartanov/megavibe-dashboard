"""Monitoring: the watchdog of the estate.

It watches systems (network > machine > service) through checks of named monitor types.
When a check stays wrong, it opens an incident, tells the rest of MVD through the core
events ``monitoring.incident.opened`` and ``monitoring.incident.closed`` and sends a
notice. Checks and alerts work without AI. See ``docs/domains/monitoring.md``.
"""

from __future__ import annotations

import re

from fastapi import APIRouter

from mvd.core.care import AGENTS, FIRST, PEOPLE
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem
from mvd.core.heartbeat import Job
from mvd.core.home_devices import HomeDevices
from mvd.core.identity import Principal
from mvd.core.links import LinkResolver, Target
from mvd.core.packages import Part
from mvd.core.settings import Kind, Setting, TopicStatus
from mvd.core.tools import Tool
from mvd.core.visits import Visits
from mvd.monitoring import notify, web
from mvd.monitoring.actions import (
    ACTIONS,
    DEVICE_READ,
    INCIDENT_READ,
    ROLES,
    STATUS_READ,
    VISITORS_VIEW,
)
from mvd.monitoring.agents import AgentChecks
from mvd.monitoring.catalog import AlreadyInDatabase, OtherList
from mvd.monitoring.editor import EditError
from mvd.monitoring.model import ObservationError
from mvd.monitoring.monitors.repository import Connection, NoConnection
from mvd.monitoring.registry import Registry, RegistryError
from mvd.monitoring.service import (
    ENV_RECIPIENT,
    RECIPIENTS,
    RUNNER_STOPPED,
    USAGE_KEYS,
    BadTimezone,
    Busy,
    NotConfigured,
    NotPushCheck,
    Service,
    Settings,
    TooSoon,
    UnknownCheck,
    UnknownIncident,
    check_environment,
    load_registry,
)
from mvd.monitoring.store import SCHEMA, Ledger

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
    AlreadyInDatabase,
    OtherList,
    EditError,
)

# The registry file is deploy-time and only counts until it is imported into the database
# (design 3.4).
# Who gets the notices is a list of people (default: the maintainer); the older address set
# on the server still wins. The mail itself goes through Settings > Mail.
SETTINGS = (
    Setting(
        RECIPIENTS,
        Kind.PEOPLE,
        "settings.notices.recipients",
        "notices",
        legacy=(ENV_RECIPIENT,),
        hint="settings.notices.recipients.hint",
    ),
    Setting(
        FIRST,
        Kind.CHOICE,
        "settings.notices.first",
        "notices",
        default=PEOPLE,
        choices=(PEOPLE, AGENTS),
        hint="settings.notices.first.hint",
    ),
    Setting(
        "monitoring.server.registry",
        Kind.PATH,
        "settings.monitoring.registry",
        "server",
        env=("MVD_MONITORING_REGISTRY",),
        hint="settings.monitoring.registry.hint",
        editable=False,
    ),
    *(
        Setting(
            key,
            Kind.SECRET,
            f"settings.ai.{provider}_key",
            "ai",
            env=(f"MVD_AI_{provider.upper()}_KEY_FILE",),
            hint=f"settings.ai.{provider}_key.hint",
        )
        for provider, key in USAGE_KEYS.items()
    ),
)

JOB_RUN = "monitoring.run"
_NUMBER = re.compile(r"[1-9][0-9]{0,9}")

__all__ = [
    "DOMAIN",
    "USER_ERRORS",
    "Connection",
    "NoConnection",
    "Registry",
    "RegistryError",
    "Service",
    "Settings",
    "check_environment",
    "domain",
    "load_registry",
]


PACKAGES = (
    Part(
        "monitoring",
        places=("check",),
        look=(
            "monitoring.status.read",
            "monitoring.incident.read",
            "monitoring.registry.read",
            "monitoring.visitors.view",
        ),
        work=("monitoring.check.run", "monitoring.observation.record", "monitoring.incident.close"),
        by_name=(
            "monitoring.alert.read",
            "monitoring.registry.manage",
            "monitoring.device.read",
            "monitoring.device.manage",
        ),
    ),
)


def domain(settings: Settings | None = None) -> Domain:
    """The domain; ``settings`` choose the registry and replace the outside world in tests."""

    def router(core: Core) -> APIRouter:
        return web.router(core, settings)

    def health(core: Core) -> Health:
        return Service(core, settings).health()

    def tools(core: Core) -> list[Tool]:
        return web.tools(core, settings)

    def setup(core: Core) -> list[TopicStatus]:
        return Service(core, settings).setup()

    def machine_checks(core: Core) -> AgentChecks:
        return AgentChecks(Service(core, settings))

    def visits(core: Core) -> Visits:
        return Service(core, settings).visits()

    def home_devices(core: Core) -> HomeDevices:
        return Service(core, settings).devices()

    # The scheduled round every minute; it keeps its own heartbeat row. Not used while
    # nothing is watched (no registry).
    jobs = (
        Job(
            JOB_RUN,
            "settings.job.monitoring_run",
            "mvd monitoring run",
            RUNNER_STOPPED,
            in_use=lambda core: Service(core, settings).registry_source() != "none",
            last_run=lambda core: Ledger(core.store).last_beat(),
        ),
    )

    def links(core: Core) -> dict[str, LinkResolver]:
        """What a reference to a watched thing (machine, service, domain) shows."""

        def resource(who: Principal, ref: str) -> Target | None:
            if not core.permissions.allowed(who, STATUS_READ):
                return None
            try:
                registry = Service(core, settings).registry()
            except RegistryError:
                return None
            found = registry.systems.get(ref) if registry else None
            if found is None:
                return None
            return Target(found.name, f"#/monitoring/thing/{found.id}", "link.resource")

        def incident(who: Principal, ref: str) -> Target | None:
            if not core.permissions.allowed(who, INCIDENT_READ) or not _NUMBER.fullmatch(ref):
                return None
            try:
                found = Service(core, settings).incident(int(ref))
            except UnknownIncident:
                return None
            return Target(
                found["system_name"] or found["system"],
                notify.problem_page(int(ref)),
                "link.incident",
                "closed" if found["closed_at"] else "open",
            )

        return {"resource": resource, "incident": incident}

    return Domain(
        name="monitoring",
        label="domain.monitoring",
        icon="activity",
        actions=ACTIONS,
        packages=PACKAGES,
        roles=ROLES,
        schemas=(SCHEMA,),
        nav=(
            NavItem("/monitoring", "domain.monitoring", "activity", STATUS_READ, group="estate"),
            NavItem("/home-devices", "home_devices.title", "house", DEVICE_READ, group="estate"),
            NavItem("/visitors", "visitors.title", "footprints", VISITORS_VIEW, group="estate"),
        ),
        router=router,
        health=health,
        tools=tools,
        settings=SETTINGS,
        setup=setup,
        machine_checks=machine_checks,
        visits=visits,
        home_devices=home_devices,
        jobs=jobs,
        links=links,
        order=50,
    )


DOMAIN = domain()
