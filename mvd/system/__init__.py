"""System services: routes and certificates (Laddy the Caddy rewritten onto core).

MVD runs and manages its own Caddy instance on the machine, with loopback targets only. This
domain keeps the routes (with one rollback point), previews every change with Caddy's own
validation and Tailscale ownership checks, applies it and shows the domains and certificates.
Making a route public is a separate, risky action. See ``docs/domains/system.md``.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.heartbeat import Job
from mvd.core.packages import Part
from mvd.core.removal import MACHINE, Leaving
from mvd.core.settings import Kind, Setting, TopicStatus
from mvd.core.tools import Tool
from mvd.system import web
from mvd.system.actions import (
    ACTIONS,
    CERTIFICATE_READ,
    DNS_READ,
    DOMAIN_READ,
    MACHINE_READ,
    MACHINE_STOP,
    ORDER_RIGHTS,
    ROLES,
    ROUTE_READ,
)
from mvd.system.dns import CREDENTIAL as DNS_CREDENTIAL
from mvd.system.dns import KEY as DNS_KEY
from mvd.system.dns import LOGIN as DNS_LOGIN
from mvd.system.dns import ZONES as DNS_ZONES
from mvd.system.dns import SharedDns
from mvd.system.dns import check_key as check_dns_key
from mvd.system.errors import RouteError, RuntimeFailure, StateError, SystemProblem
from mvd.system.orders import SharedOrders
from mvd.system.runtime import CaddyRuntime
from mvd.system.service import (
    ENV_CADDY,
    ENV_DIR,
    ENV_PROXY_PORT,
    ENV_PUBLIC_HTTP,
    ENV_PUBLIC_HTTPS,
    ENV_TAILSCALE,
    Service,
    Settings,
    SharedService,
    check_environment,
    settings_from_env,
)
from mvd.system.store import SCHEMA
from mvd.system.web_orders import may_stop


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


def _deploy(
    key: str, kind: Kind, label: str, topic: str, env: str, credential: str = ""
) -> Setting:
    return Setting(key, kind, label, topic, env=(env,), credential=credential, editable=False)


# DNS (design section 3.3): the login and zones are editable, the key write only in the
# vault (``mvd/dns-transip-key``); the environment wins. They only feed the read-only
# overview: MVD never changes a record from a page. Program paths and ports of the server
# process are status only: never changed from a page.
SETTINGS = (
    Setting(
        DNS_LOGIN,
        Kind.TEXT,
        "settings.dns.login",
        "dns",
        env=("MVD_DNS_TRANSIP_LOGIN",),
        required=True,
        hint="settings.dns.login.hint",
    ),
    Setting(
        DNS_ZONES,
        Kind.LIST,
        "settings.dns.zones",
        "dns",
        env=("MVD_DNS_ZONES",),
        hint="settings.dns.zones.hint",
    ),
    Setting(
        DNS_KEY,
        Kind.SECRET,
        "settings.dns.key",
        "dns",
        env=("MVD_DNS_TRANSIP_KEY_FILE",),
        credential=DNS_CREDENTIAL,
        required=True,
        hint="settings.dns.key.hint",
        check=check_dns_key,
    ),
    _deploy("system.server.caddy", Kind.PATH, "settings.server.caddy", "server", ENV_CADDY),
    _deploy(
        "system.server.tailscale", Kind.PATH, "settings.server.tailscale", "server", ENV_TAILSCALE
    ),
    _deploy("system.server.directory", Kind.PATH, "settings.server.directory", "server", ENV_DIR),
    _deploy(
        "system.server.proxy_port",
        Kind.NUMBER,
        "settings.server.proxy_port",
        "server",
        ENV_PROXY_PORT,
    ),
    _deploy(
        "system.server.public_http_port",
        Kind.NUMBER,
        "settings.server.public_http_port",
        "server",
        ENV_PUBLIC_HTTP,
    ),
    _deploy(
        "system.server.public_https_port",
        Kind.NUMBER,
        "settings.server.public_https_port",
        "server",
        ENV_PUBLIC_HTTPS,
    ),
)


# Background work (Settings > Background work): the watch every five minutes, the export of
# the desired state daily (ADR 0006 decision 10).
JOB_WATCH = "system.watch"
JOB_EXPORT = "system.export"
JOBS = (
    Job(JOB_WATCH, "settings.job.system_watch", "mvd system watch", timedelta(minutes=20)),
    Job(JOB_EXPORT, "settings.job.system_export", "mvd system export", timedelta(hours=26), False),
)


def leaving(core: Core) -> Leaving:
    """The account of a machine's own agent goes with the machine, not by itself."""

    def refuses(agent: str) -> str | None:
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM system_machine WHERE principal = ?", (agent,)
            ).fetchone()
        return MACHINE if row is not None else None

    return Leaving(refuses=refuses)


PACKAGES = (
    Part(
        "machines",
        places=("machine",),
        look=("system.machine.read", "system.session.read"),
        manage=("system.inventory.expect", "system.machine.stop"),
        by_name=(
            "system.machine.manage",
            "system.machine.actions",
            "system.machine.ssh",
            "system.machine.sudo",
            "system.machine.root",
            "system.machine.resume",
            "system.agent.poll",
            "system.agent.report",
        ),
        on_one=(
            "system.machine.read",
            "system.session.read",
            "system.inventory.expect",
            "system.machine.actions",
            "system.machine.ssh",
            "system.machine.sudo",
            "system.machine.root",
            "system.agent.poll",
            "system.agent.report",
        ),
        on_all=("system.machine.manage", "system.machine.stop", "system.machine.resume"),
    ),
    Part(
        "addresses",
        places=("machine",),
        look=(
            "system.route.read",
            "system.domain.read",
            "system.certificate.read",
            "system.dns.read",
        ),
        work=("system.route.preview",),
        manage=(
            "system.route.apply",
            "system.route.rollback",
            "system.route.recheck",
            "system.domain.manage",
            "system.dns.manage",
        ),
        by_name=("system.route.publish", "system.intent.abandon", "system.dns.publish"),
        on_one=(
            "system.route.read",
            "system.route.preview",
            "system.route.apply",
            "system.route.rollback",
            "system.route.publish",
        ),
    ),
)


def domain(settings: Settings | None = None) -> Domain:
    """The domain; ``settings`` choose Caddy and Tailscale (tests replace the outside world)."""

    # One service per core: its certificate cache is what keeps /health cheap.
    shared = SharedService(settings)
    # One DNS reader per core, shared by the page and the Concierge's tools.
    dns = SharedDns()
    # One set of orders per core: what commands wrote is kept in memory only.
    orders = SharedOrders()

    def router(core: Core) -> APIRouter:
        return web.router(core, settings, shared, dns, orders)

    def tools(core: Core) -> list[Tool]:
        return web.tools(core, dns, orders, router(core))

    def health(core: Core) -> Health:
        try:
            return shared.get(core).health()
        except SystemProblem:
            return Health(Status.WARNING, "a system setting is not valid")

    def setup(core: Core) -> list[TopicStatus]:
        reader = dns.get(core)
        missing = core.settings.missing("dns")
        invalid = core.settings.invalid("dns")
        if invalid:
            # A value set on the server that does not fit: DNS reads nothing until fixed.
            dns_line = TopicStatus("dns", "problem", "settings.status.dns.server_invalid", invalid)
        elif reader.client is None and reader.problem is None:
            dns_line = TopicStatus("dns", "not_set_up", "settings.status.dns.none")
        elif missing:
            dns_line = TopicStatus("dns", "not_set_up", "settings.status.dns.missing", missing)
        elif reader.problem is not None:
            dns_line = TopicStatus("dns", "problem", "settings.status.dns.invalid")
        else:
            # Set up; "Read the zones now" shows whether the provider accepts it.
            dns_line = TopicStatus("dns", "works", "settings.status.dns.ready")
        try:
            caddy = shared.get(core).settings.caddy is not None
        except SystemProblem:
            return [dns_line, TopicStatus("server", "problem", "settings.status.server.invalid")]
        if caddy:
            server = TopicStatus("server", "works", "settings.status.server.caddy")
        else:
            server = TopicStatus("server", "not_used", "settings.status.server.agents")
        return [dns_line, server]

    return Domain(
        name="system",
        label="domain.system",
        icon="server",
        actions=ACTIONS,
        packages=PACKAGES,
        also_asks={**dict.fromkeys(ORDER_RIGHTS, orders.may), MACHINE_STOP: may_stop},
        roles=ROLES,
        schemas=(SCHEMA,),
        nav=(
            NavItem(
                "/machines",
                "domain.machines",
                "server",
                MACHINE_READ,
                # This server's own routes are on the same page.
                also=(ROUTE_READ,),
                group="estate",
            ),
            NavItem(
                "/domains",
                "domain.domains",
                "flag",
                DOMAIN_READ,
                also=(DNS_READ, CERTIFICATE_READ),
                group="estate",
            ),
        ),
        router=router,
        tools=tools,
        health=health,
        settings=SETTINGS,
        setup=setup,
        jobs=JOBS,
        leaving=leaving,
        order=60,
    )


DOMAIN = domain()
