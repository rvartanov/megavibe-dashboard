"""The assembly: the only module that imports every domain.

:func:`build_core` opens the store with every schema and registers every
action and role template; :func:`create_app` puts the FastAPI app around it.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

import anyio
import anyio.to_thread
from fastapi import Depends, FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.routing import Route

from mvd import (
    __version__,
    ai,
    communication,
    concierge,
    docs,
    modules,
    monitoring,
    security,
    system,
    tasks,
    ui,
)
from mvd import files as files_domain
from mvd.communication import hub_compat as communication_hub_compat
from mvd.communication import hub_import as communication_hub
from mvd.communication.conversations import Conversations
from mvd.concierge import ai as concierge_ai_module
from mvd.concierge import cases as concierge_cases
from mvd.concierge import runner as concierge_runner
from mvd.core import (
    audit,
    backup,
    care,
    credentials,
    file_store,
    files,
    heartbeat,
    identity,
    language,
    later,
    mail,
    oauth,
    oidc,
    outbox,
    passkeys,
    permissions,
    public,
    push,
    service_tools,
    sessions,
    wake,
)
from mvd.core import rights_list as core_rights
from mvd.core import rights_plan as core_plan
from mvd.core import settings as core_settings
from mvd.core import web as core_web
from mvd.core import web_oauth as core_web_oauth
from mvd.core import web_oidc as core_web_oidc
from mvd.core.actions import ActionRegistry
from mvd.core.approvals import Approvals, RequestContext, request_digest, serving
from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, Status
from mvd.core.events import EventBus
from mvd.core.identity import Identities, Principal
from mvd.core.last_method import WorkingMethods
from mvd.core.links import Links
from mvd.core.mcp import PATH as MCP_PATH
from mvd.core.mcp import URL_PATH as MCP_URL_PATH
from mvd.core.mcp import BareRoute, McpServer, changing_tools
from mvd.core.oauth import OAuth
from mvd.core.oidc import OIDC
from mvd.core.packages import Packages
from mvd.core.passkeys import Origins, Passkeys
from mvd.core.paths import ensure_private_file
from mvd.core.permissions import Permissions
from mvd.core.proposals import Proposals
from mvd.core.roles import Roles
from mvd.core.sessions import COOKIE, Sessions
from mvd.core.signout import SignOuts
from mvd.core.standing import StandingOrders
from mvd.core.storage import Schema, Store, open_read_only, recorded_versions
from mvd.core.taskport import WAITING
from mvd.docs import dates as docs_dates
from mvd.docs import export as docs_export_module
from mvd.docs import hub_import as docs_hub
from mvd.docs.pages import PageError
from mvd.docs.registers import RegisterError, RegisterNotFound, Registers
from mvd.monitoring import catalog as monitoring_catalog
from mvd.monitoring import importer as monitoring_importer
from mvd.monitoring import model as monitoring_model
from mvd.monitoring import registry as monitoring_registry_file
from mvd.security import backup as security_backup
from mvd.security import bin as security_bin
from mvd.security import compat as security_compat
from mvd.security import github as security_github
from mvd.security import github_copy as security_github_copy
from mvd.security import importer as security_importer
from mvd.security import reads as security_reads
from mvd.security import service as security_service
from mvd.security import vault as security_vault
from mvd.system import export as system_export_module
from mvd.system import model as system_model
from mvd.system import watch as system_watch_module
from mvd.tasks import care as tasks_care
from mvd.tasks import importer as tasks_importer
from mvd.tasks import store as tasks_store
from mvd.tasks.store import Tasks
from mvd.ui.pages import Release, Static


@contextlib.contextmanager
def _watch_repository(core: Core, name: str, seconds: float) -> Iterator[monitoring.Connection]:
    """The monitoring domain's eyes at GitHub: the security domain's App (domains never
    import each other)."""
    try:
        with security_github.watching(core.settings, name, seconds) as connection:
            yield connection
    except security_github.GithubError as exc:
        raise monitoring.NoConnection(exc.code) from None


def _who_is_on(core: Core, incident: int, readers: Sequence[Principal]) -> care.Care:
    """Who is on a monitoring problem, by its cases and the tasks that link to it. The words go
    along only when everyone who gets them (``readers``) may read them there."""
    ids = concierge_cases.Cases(core.store).of_incident(incident)
    links = [("incident", str(incident)), *(("case", case) for case in ids)]
    return _care_of(core, ids, links, readers)


def _care_of(
    core: Core, ids: list[str], links: list[tuple[str, str]], readers: Sequence[Principal]
) -> care.Care:
    cases = concierge_cases.Cases(core.store)
    allowed = core.permissions.allowed
    may_read = all(allowed(p, concierge_cases.CASE_READ) for p in readers)
    found = [cases.care(case, words=may_read) for case in ids]
    of_tasks = tasks_care.care(
        tasks_store.Tasks(core.store),
        links,
        concierge_runner.is_fixed,
        lambda task: all(allowed(p, tasks.READ, task.scope) for p in readers),
    )
    return care.merge([*found, of_tasks])


def _who_is_on_case(core: Core, case: str, readers: Sequence[Principal]) -> care.Care:
    """The same for another case than a monitoring problem."""
    return _care_of(core, [case], [("case", case)], readers)


MONITORING = monitoring.Settings(github=_watch_repository, on_it=_who_is_on)

DOMAINS: tuple[Domain, ...] = tuple(
    sorted(
        (
            ui.DOMAIN,
            communication.DOMAIN,
            docs.DOMAIN,
            tasks.DOMAIN,
            files_domain.DOMAIN,
            security.DOMAIN,
            monitoring.domain(MONITORING),
            system.DOMAIN,
            ai.DOMAIN,
            modules.DOMAIN,
            concierge.DOMAIN,
            core_web.DOMAIN,
        ),
        key=lambda d: (d.order, d.name),
    )
)

DATABASE = "mvd.db"
MONITORING_ERRORS = monitoring.USER_ERRORS

# No inline script, no eval, nothing from another origin (AGENTS.md).
# On a private entrance while voice is on (ADR 0022 decision 10).
WITH_MICROPHONE = "camera=(), microphone=(self), geolocation=()"
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
    "form-action 'self'"
)
HSTS = "Strict-Transport-Security"
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    # Browsers ignore this over plain http; behind the https proxy it pins https.
    HSTS: "max-age=31536000",
}


def database_schemas(domains: Sequence[Domain] = DOMAINS) -> list[Schema]:
    """Every schema in MVD's database, in the order they are migrated."""
    schemas = [
        audit.SCHEMA,
        identity.SCHEMA,
        permissions.SCHEMA,
        sessions.SCHEMA,
        passkeys.SCHEMA,
        credentials.SCHEMA,
        oauth.SCHEMA,
        oidc.SCHEMA,
        wake.SCHEMA,
        push.SCHEMA,
        outbox.SCHEMA,
        language.SCHEMA,
        core_settings.SCHEMA,
        heartbeat.SCHEMA,
        files.SCHEMA,
        later.SCHEMA,
    ]
    for domain in domains:
        schemas.extend(domain.schemas)
    return schemas


@dataclass(frozen=True)
class _Copy:
    store: Store
    permissions: Permissions
    actions: ActionRegistry
    identities: Identities
    oauth: OAuth
    # This version of MVD first had to bring the copy up to date.
    migrated: bool


@contextlib.contextmanager
def _private_copy(data_dir: Path, domains: Sequence[Domain]) -> Iterator[_Copy]:
    """A private copy of the database that goes afterwards, so the database itself is only read,
    also when this version of MVD would first migrate it."""
    with tempfile.TemporaryDirectory(prefix="mvd-rights-") as made:
        copy = Path(made) / DATABASE
        ensure_private_file(copy)
        with (
            contextlib.closing(open_read_only(Path(data_dir) / DATABASE)) as source,
            contextlib.closing(sqlite3.connect(copy)) as target,
        ):
            source.backup(target)
            held = recorded_versions(target)
        with Store(copy, database_schemas(domains)) as store:
            actions = ActionRegistry()
            for domain in domains:
                actions.register(domain.actions, domain=domain.name)
            perms = Permissions(store, actions)
            for domain in domains:
                perms.add_roles(domain.roles)
            perms.add_packages(Packages.collect(domains).offers())
            identities = Identities(store)
            signed_in = OAuth(store, identities, oauth.fetch_metadata)
            yield _Copy(store, perms, actions, identities, signed_in, store.versions() != held)


def rights_list(data_dir: Path, domains: Sequence[Domain] = DOMAINS) -> dict[str, Any]:
    """What everybody may do (:mod:`mvd.core.rights_list`)."""
    with _private_copy(data_dir, domains) as copy:
        return core_rights.everybody(
            copy.store,
            copy.permissions,
            copy.actions,
            copy.identities,
            copy.oauth,
            version=__version__,
            migrated=copy.migrated,
        )


def rights_plan(data_dir: Path) -> tuple[list[core_plan.Item], bool]:
    """What the next steps of ADR 0028 would change (:mod:`mvd.core.rights_plan`), and whether
    this version first had to bring the copy up to date."""
    with _private_copy(data_dir, DOMAINS) as copy:
        found = core_plan.everything(
            copy.store,
            copy.permissions,
            copy.actions,
            copy.identities,
            copy.oauth,
            Roles(copy.store, copy.identities, copy.permissions),
            open_tasks=Tasks(copy.store).open_of,
            talks=communication.TALKS,
        )
        return found, copy.migrated


def build_core(
    data_dir: Path,
    domains: Sequence[Domain] = DOMAINS,
    origins: Sequence[str] = (),
    consent_origin: str | None = None,
    public_origins: Sequence[str] = (),
    local_origins: Sequence[str] = (),
    monitoring_registry: Path | None = None,
    system_settings: system.Settings | None = None,
    oauth_fetch: oauth.Fetcher = oauth.fetch_metadata,
    mail_sender: mail.Sender | Literal["environment"] | None = "environment",
    environ: Mapping[str, str] | None = None,
) -> Core:
    """Open the store and wire the core. ``origins`` are the public https origins that
    passkeys work on; none means passkeys are off and tokens still work. ``consent_origin``,
    one of them, is where a person decides on an OAuth request that came in on another;
    ``public_origins``, also among them, are public entrances (ADR 0013 A).
    ``local_origins`` are addresses on the home network, not among them (ADR 0013 A.5).
    ``monitoring_registry`` is the monitoring registry file (default: the environment);
    ``system_settings`` say where Caddy and Tailscale are (default: the environment);
    ``mail_sender`` sends MVD's own mail (default: the mail settings in force, from the
    environment or Settings > Mail, read at each send; none while they are incomplete).
    ``environ`` replaces the process environment for the server settings (tests)."""
    if monitoring_registry is not None:
        settings = replace(MONITORING, registry=monitoring_registry)
        domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in domains]
    if system_settings is not None:
        domains = [system.domain(system_settings) if d.name == "system" else d for d in domains]
    allowed = Origins(origins, consent_origin, public_origins, local_origins)
    store = Store(Path(data_dir) / DATABASE, database_schemas(domains))
    actions = ActionRegistry()
    for domain in domains:
        actions.register(domain.actions, domain=domain.name)
    perms = Permissions(store, actions)
    for domain in domains:
        perms.add_roles(domain.roles)
        perms.add_scope_checks(domain.scope_checks)
    perms.add_packages(Packages.collect(domains).offers())
    server_settings = core_settings.Settings(store, (), environ)
    for domain in domains:
        server_settings.register(domain.settings, domain=domain.name)
    mail_source: Callable[[], mail.Sender | None] | None = None
    if mail_sender == "environment":
        mail_sender = None
        mail_source = lambda: mail.sender_from(server_settings)  # noqa: E731

    identities = Identities(store)
    web_sessions = Sessions(store, identities)
    provider = OIDC(store, identities, web_sessions, perms)
    trail = AuditChain(store)
    roles = Roles(store, identities, perms)
    fixed_sender = mail_sender
    working = WorkingMethods(
        allowed.rp_ids(),
        lambda: (mail_source() if mail_source else fixed_sender) is not None,
    )
    approvals = Approvals(store, perms)
    sign_in = credentials.Credentials(
        store,
        identities,
        web_sessions,
        provider.keys.derived,
        working,
        sender=mail_sender,
        mail_source=mail_source,
    )
    standing = StandingOrders(store, identities, perms, roles)
    core = Core(
        store=store,
        actions=actions,
        identities=identities,
        permissions=perms,
        audit=trail,
        events=EventBus(),
        sessions=web_sessions,
        passkeys=Passkeys(store, identities, web_sessions, working),
        credentials=sign_in,
        roles=roles,
        approvals=approvals,
        proposals=Proposals(store, perms, actions),
        oauth=OAuth(store, identities, oauth_fetch),
        oidc=provider,
        signouts=SignOuts(store, identities, perms, provider, trail),
        wakes=wake.Wakes(store, provider.keys.derived),
        standing=standing,
        later=later.Later(store, server_settings),
        push=push.Push(
            store,
            identities,
            provider.keys.derived(b"web push server key"),
            allowed.consent or next(iter(allowed.all()), None),
        ),
        outbox=outbox.Outbox(store, identities, perms, standing, sign_in, trail),
        settings=server_settings,
        links=Links(approvals),
        files=files.Files(store, Path(data_dir) / files.DIRECTORY, perms, trail, server_settings),
        domains=tuple(domains),
        origins=allowed,
    )
    perms.changing_tools = changing_tools(core)
    for domain in domains:
        if domain.secret_store is not None:
            # The vault keeps the secrets set on the Settings page (ADR 0011 decision 8).
            server_settings.secrets = domain.secret_store(core)
            core.wakes.secrets = server_settings.secrets
        if domain.machine_checks is not None:
            core.machine_checks = domain.machine_checks(core)
        if domain.visits is not None:
            core.visits = domain.visits(core)
        if domain.home_devices is not None:
            core.home_devices = domain.home_devices(core)
    for domain in domains:
        if domain.links is not None:
            core.links.register(domain.links(core))
        if domain.file_hosts is not None:
            for host in domain.file_hosts(core):
                core.files.register(host)
    for domain in domains:
        if domain.task_port is not None:
            core.tasks.port = domain.task_port(core)
        if domain.ai_port is not None:
            core.ai.port = domain.ai_port(core)
        if domain.task_mirrors is not None:
            core.tasks.register(domain.task_mirrors(core))
    for domain in domains:
        if domain.listen is not None:
            domain.listen(core)
    return core


def monitoring_service(core: Core, registry: Path | None = None) -> monitoring.Service:
    """The monitoring service for the command line (``mvd monitoring``)."""
    return monitoring.Service(core, replace(MONITORING, registry=registry))


SYSTEM_ERRORS = system.USER_ERRORS

SECURITY_ERRORS = (security_vault.VaultError, security_importer.ImportError_)
SecurityNotConfigured = security_service.NotConfigured


def security_compat_listen(value: str) -> tuple[str, int]:
    """The checked ``127.0.0.1:PORT`` of ``mvd serve --vault-compat``; ValueError if not."""
    return security_compat.parse_listen(value)


def security_compat_gateway(
    hosts: Sequence[str], devices: Path | None
) -> security_compat.Gateway | None:
    """The checked ``--vault-compat-host`` and ``--vault-compat-devices``; ValueError if not."""
    return security_compat.parse_gateway(hosts, devices)


def security_compat_app(
    core: Core, listen: str, gateway: security_compat.Gateway | None = None
) -> FastAPI:
    """The Secrets Service ``/api/v1`` on its old address (``mvd serve --vault-compat``)."""
    return security_compat.compat_app(core, listen, gateway=gateway)


def verify_database_copy(path: Path) -> backup.DatabaseReport:
    """Check a copy of MVD's database (``mvd backup verify --database``); read only.
    Raises ``backup.CopyError`` when it cannot be used."""
    return backup.verify_database(path, database_schemas())


def files_check(data_dir: Path, *, decrypt: int) -> dict[str, int]:
    """Compare the files of a data directory, or of a restored copy of one, with its database
    (``mvd files check``); read only, counts only. Raises ``files.NotConfigured`` for
    ``decrypt`` without a usable key and ``sqlite3.Error`` or ``OSError`` for a database that
    cannot be read."""
    key = files.key_from(os.environ) if decrypt else None
    if decrypt and key is None:
        raise files.NotConfigured("there is no key")
    contents = file_store.FileStore(Path(data_dir) / files.DIRECTORY, key)
    with contextlib.closing(open_read_only(Path(data_dir) / DATABASE)) as conn:
        return files.check_files(conn, contents, decrypt=decrypt)


FILES_CHECK_ERRORS = (files.NotConfigured,)


def verify_vault_copy(path: Path, key_file: Path) -> security_backup.VaultReport:
    """Check a copy of the vault with a key (``mvd backup verify --vault``); read only.
    Raises ``backup.CopyError`` when it cannot be used."""
    credentials_directory = os.environ.get(security_service.ENV_CREDENTIALS)
    return security_backup.verify_vault(path, key_file, credentials_directory)


def vault_reads(core: Core, name: str) -> list[tuple[str, str, str, int]] | None:
    """Which items a principal read lately (``mvd security reads``), for the operator on the
    server; None when there is no such principal. Audited."""
    vault = security_service.Service().vault()
    who = core.identities.by_name(name)
    if who is None:
        return None
    found = security_reads.history(core, vault, who)
    core.audit.append("operator:cli", "security.folder.read", f"reads of principal:{who.id}", "ok")
    return found


def security_import(core: Core, *, apply: bool) -> security_importer.Report:
    """Import the Secrets Service tokens of the configured vault (``mvd security import``).
    Raises ``SecurityNotConfigured`` without a vault, one of ``SECURITY_ERRORS`` otherwise."""
    return security_importer.run_import(core, security_service.Service().vault(), apply=apply)


def system_service(core: Core, settings: system.Settings | None = None) -> system.Service:
    """The system service for the command line (``mvd system``)."""
    return system.Service(core, settings)


def system_export(core: Core, out: Path) -> dict[str, int]:
    """The daily export of the desired state (``mvd system export``, ADR 0006 decision 10)."""
    done = system_export_module.export(core, out)
    # What is watched, once the database holds it; without sign-ins or keys in addresses.
    checks = monitoring_catalog.Catalog(core.store).read()
    if checks is not None:
        text = monitoring_registry_file.dump(checks, hide_keys=True)
        done["changed"] += system_export_module.write(out / "monitoring.toml", text)
    heartbeat.beat(core.store, system.JOB_EXPORT)
    return done


DOCS_EXPORT_ERRORS = (docs_export_module.ExportProblem,)


def docs_export(core: Core, out: Path, *, with_values: bool, lang: str) -> dict[str, int]:
    """The daily copy of the wiki to plain files (``mvd docs export``, ADR 0013 decision 11);
    counts only. Raises one of ``DOCS_EXPORT_ERRORS`` before writing when it cannot run."""
    done = docs_export_module.export(core, out, with_values=with_values, lang=lang)
    heartbeat.beat(core.store, docs.JOB_EXPORT)
    return done


def system_watch(core: Core) -> dict[str, int]:
    """Publish machine and certificate events, and register dates that come up, for the
    Concierge (``mvd system watch``)."""
    done = system_watch_module.watch(core)
    monitoring_service(core).tell_open(system_watch_module.ACTOR)
    done["dates"] = docs_dates.tell(core, system_watch_module.ACTOR)
    heartbeat.beat(core.store, system.JOB_WATCH)
    return done


def wake_send(core: Core) -> int:
    """Send the wakes that are due once (``mvd wake send``, and the server's loop), after
    telling who owns a task that is due today."""
    try:
        tasks.pings.ping_due(core)
    except Exception:  # a fault with one task must not keep every wake waiting
        log.exception("telling owners of due tasks failed")
    sent = core.wakes.deliver_due()
    heartbeat.beat(core.store, heartbeat.WAKE.name)
    return sent


def concierge_ai(core: Core) -> tuple[concierge_ai_module.Ai, str, str]:
    """The AI that answers as the Concierge, and the actions that stop it and let it go on
    (``mvd operator concierge``)."""
    return (
        concierge_ai_module.Ai(core),
        concierge_ai_module.STOP,
        concierge_ai_module.RESUME,
    )


def send_sign_outs(core: Core) -> int:
    """Tell services which sign-ins ended (ADR 0005 decision 5), once."""
    return core.signouts.run()


def system_settings_from(
    caddy: Path | None = None, tailscale: Path | None = None
) -> system.Settings:
    """The system settings from the environment; a path given here wins. Raises
    ``system.SystemProblem`` (one of ``SYSTEM_ERRORS``) for a bad setting."""
    return system.settings_from_env(os.environ, caddy=caddy, tailscale=tailscale)


def system_change(args: argparse.Namespace) -> system_model.Change | None:
    """The route change that the options of ``mvd system preview|apply`` describe."""
    if args.remove:
        return system_model.Change("remove_route", route_id=args.remove)
    wanted = {
        "id": args.id,
        "domain": args.domain,
        "path": args.path,
        "port": args.port,
        "transport": args.transport,
        "access": args.access,
        "edge_port": args.edge_port,
    }
    values = {key: value for key, value in wanted.items() if value is not None}
    return system_model.Change("save_route", values) if values else None


def system_rollback() -> system_model.Change:
    return system_model.Change("rollback")


def start_system(core: Core, settings: system.Settings) -> system.RuntimeHandle | None:
    """Start (or adopt) the managed Caddy for ``mvd serve``; the handle stops it again."""
    return system.start(core, settings)


MONITORING_MAX_BODY = monitoring_model.MAX_BODY_BYTES
monitoring_local_text = monitoring_model.local_text


def check_monitoring_environment() -> None:
    """Refuse a broken monitoring setting (the time zone) at start; raises
    ``monitoring.BadTimezone`` (one of ``MONITORING_ERRORS``)."""
    monitoring.check_environment(os.environ)


def check_service_tools(core: Core) -> None:
    """Refuse a file with tools of services that cannot be used, at start; raises
    ``ServiceToolsError``."""
    service_tools.check(core)


def load_monitoring_registry(path: Path) -> monitoring.Registry:
    """Read and validate a monitoring registry file; raises ``monitoring.RegistryError``."""
    return monitoring.load_registry(path)


def monitoring_dump(registry: monitoring.Registry) -> str:
    """The registry in the file format (``mvd monitoring export``)."""
    return monitoring_registry_file.dump(registry)


MONITORING_IMPORT_ERRORS = (monitoring_importer.ArgosImportError,)


def monitoring_import(
    core: Core, registry: monitoring.Registry, source: Path, *, apply: bool
) -> monitoring_importer.Report:
    """Import a running Argos's database (``mvd monitoring import``)."""
    return monitoring_importer.run_import(core, registry, source, apply=apply)


HUB_IMPORT_ERRORS = (communication_hub.HubImportError, docs_hub.HubImportError)


@dataclass(frozen=True)
class HubImportReport:
    """What ``mvd hub import`` read and, with ``applied``, wrote: counts only."""

    applied: bool
    people: communication_hub.People
    conversations: communication_hub.Report
    handbook: docs_hub.Report


def _first_administrator(core: Core) -> str | None:
    """The id of the person ``mvd init`` made administrator: the oldest active one with the
    ``admin`` role on everything that it gave itself, which only ``mvd init`` can do."""
    with core.store.reading() as db:
        row = db.execute(
            "SELECT p.id FROM grant_entry g JOIN principal p ON p.id = g.principal"
            " WHERE g.role = 'admin' AND g.scope IS NULL AND p.active = 1 AND p.kind = 'person'"
            " AND g.granted_by = p.kind || ':' || p.name ORDER BY g.granted_at, p.id LIMIT 1"
        ).fetchone()
    return None if row is None else str(row[0])


def hub_import(core: Core, source: Path, *, apply: bool) -> HubImportReport:
    """Import a copy of the hub database (``mvd hub import``, ADR 0013 decision 13): its
    participants as principals, its handbook into the wiki and its conversations, once, into
    empty tables, in one transaction. Without ``apply`` nothing is written. Raises one of
    ``HUB_IMPORT_ERRORS`` before writing anything when the import cannot run whole."""
    conn = communication_hub.open_hub(source)
    try:
        try:
            people = communication_hub.read_people(conn, core.identities)
            handbook_rows, handbook = docs_hub.read(conn, people.actors())
            conversation_rows, conversations = communication_hub.read(conn, people)
        except sqlite3.Error as exc:
            raise communication_hub.HubImportError(
                f"the hub database cannot be read: {exc}"
            ) from None
    finally:
        conn.close()
    with core.store.reading() as db:
        filled = [
            t
            for t in (*docs_hub.TABLES, *communication_hub.TABLES)
            if db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()  # noqa: S608 - fixed names
        ]
    if filled:
        raise communication_hub.HubImportError(
            "these tables already hold data (" + ", ".join(filled) + ");"
            " the import runs once, into empty tables"
        )
    stand_in = _first_administrator(core)
    if handbook.unnamed and stand_in is None:
        raise communication_hub.HubImportError(
            f"{handbook.unnamed} registers name nobody who changed them and MVD has no active"
            " first administrator (made by mvd init) to stand in"
        )
    if handbook.operator and stand_in is None:
        raise communication_hub.HubImportError(
            f"{handbook.operator} handbook rows were written with the hub's command line and MVD"
            " has no active first administrator (made by mvd init) to stand in"
        )
    if conversations.public_unread and stand_in is None:
        raise communication_hub.HubImportError(
            f"{conversations.public_unread} public conversations have no reader left and MVD"
            " has no active first administrator (made by mvd init) to stand in"
        )
    report = HubImportReport(apply, people, conversations, handbook)
    if not apply:
        return report
    try:
        with core.store.atomic() as db:
            ids = people.create(core.identities)
            docs_hub.write(db, handbook_rows, ids, people.actors(), stand_in)
            communication_hub.write(db, conversation_rows, ids, stand_in)
            core.audit.append(
                "operator:cli",
                "hub.import",
                f"hub principals={len(ids)} new={len(ids) - people.reused}"
                f" pages={handbook.pages} versions={handbook.versions}"
                f" registers={handbook.registers} entry_versions={handbook.entry_versions}"
                f" values={handbook.values} log={handbook.log} flagged={handbook.flagged}"
                f" unnamed={handbook.unnamed} operator={handbook.operator}"
                f" conversations={conversations.conversations} members={conversations.members}"
                f" messages={conversations.messages} tasks={conversations.tasks}"
                f" hub_tokens={conversations.tokens}",
                "ok",
            )
    except sqlite3.Error as exc:
        # Nothing was written: it is one transaction.
        raise communication_hub.HubImportError(f"MVD cannot take this database: {exc}") from None
    return report


TASKS_IMPORT_ERRORS = (tasks_importer.TasksImportError, RegisterError)


def tasks_import(core: Core, waiting_owner: str, *, apply: bool) -> tasks_importer.Report:
    """Make tasks of the conversations' tasks and the open entries of the register
    ``waiting`` (``mvd tasks import``, ADR 0015 decision 20), in one transaction. Raises one
    of ``TASKS_IMPORT_ERRORS`` before writing anything when it cannot run."""
    conversations, registers = Conversations(core.store), Registers(core.store)
    return tasks_importer.run_import(
        core,
        lambda: [tasks_importer.Given(*row) for row in conversations.tasks_given()],
        lambda: [tasks_importer.Waiting(*row) for row in registers.open_entries(WAITING)],
        waiting_owner,
        apply=apply,
    )


def hub_compat_app(core: Core) -> FastAPI:
    """The hub's ``/v0`` on its old address (``mvd serve --hub-compat``, ADR 0013 d.12)."""

    def fields_of(name: str) -> list[dict[str, Any]]:
        try:
            return Registers(core.store).register(name).fields
        except (RegisterNotFound, PageError):
            return []

    return communication_hub_compat.compat_app(
        core, fields_of, lambda who: concierge.attention_items(core, who)
    )


def hub_token_revoke(core: Core, token_id: str) -> bool:
    """End one imported hub token (``mvd hub token revoke``); False when there is none."""
    return communication_hub_compat.revoke(core, token_id, "operator:cli")


APPROVABLE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
APPROVAL_BODY_LIMIT = 64 * 1024
APPROVAL_HEADER = "MVD-Approval"
APPROVAL_ID = re.compile(r"ap_[0-9a-f]{24}")
PROPOSE_HEADER = "MVD-Propose"
REASON_HEADER = "MVD-Reason"
PROPOSAL_HEADER = "MVD-Proposal"
PROPOSAL_ID = re.compile(r"pr_[0-9a-f]{24}")


log = logging.getLogger(__name__)
WAKE_INTERVAL = 20.0  # seconds between looks for wakes that are due
MISSED_INTERVAL = 300.0  # and between looks for messages that were not read in time
FILES_INTERVAL = 3600.0  # and between clean-ups of files
SIGN_OUT_INTERVAL = 20.0  # seconds between looks for sign-ins that ended
CONCIERGE_INTERVAL = 3.0  # seconds between looks for a message to the Concierge


def monitoring_rescue(core: Core) -> None:
    """Notices that are due while the scheduled run of monitoring stands still: people still
    hear of a problem that nobody took up."""
    monitoring_service(core).rescue()


async def _send_wakes(core: Core) -> None:
    """Send due wakes while the server runs (ADR 0009 decision 5); ``mvd wake send`` does the
    same once from a timer. Claims are atomic, so both may run."""
    swept = looked = float("-inf")
    while True:
        try:
            await anyio.to_thread.run_sync(wake_send, core)
        except Exception:  # a store hiccup must not stop the loop
            log.exception("sending wakes failed")
        try:
            # New approvals reach the people who decide (plan step 0a).
            await anyio.to_thread.run_sync(core_web.notify_approvals, core)
        except Exception:  # a mail server hiccup must not stop the loop
            log.exception("sending approval notices failed")
        try:
            # Push messages that are due (ADR 0014), mail when no device took them.
            await anyio.to_thread.run_sync(core_web.deliver_push, core)
        except Exception:  # a push service hiccup must not stop the loop
            log.exception("sending push messages failed")
        try:
            # Mail to people that is due (core.mail.send).
            await anyio.to_thread.run_sync(core.outbox.deliver_due)
        except Exception:  # a store hiccup must not stop the loop
            log.exception("sending mail to people failed")
        try:
            # Messages that were not read in time, where a person turned that on.
            due = time.monotonic() - looked > MISSED_INTERVAL
            if due:
                looked = time.monotonic()
            await anyio.to_thread.run_sync(
                functools.partial(communication.look_for_missed, core, read_only=not due)
            )
        except Exception:  # a store hiccup must not stop the loop
            log.exception("looking for missed messages failed")
        try:
            # Monitoring notices, only while its own scheduled run stands still.
            await anyio.to_thread.run_sync(monitoring_rescue, core)
        except Exception:  # a registry or mail hiccup must not stop the loop
            log.exception("sending monitoring notices failed")
        try:
            # Cases that people have to hear of, with the agents first.
            await anyio.to_thread.run_sync(concierge.tell_case_news, core, _who_is_on_case)
        except Exception:  # a store hiccup must not stop the loop
            log.exception("sending news of cases failed")
        if time.monotonic() - swept > FILES_INTERVAL:
            swept = time.monotonic()
            try:
                # Drafts nobody sent and contents removed a week ago (ADR 0020).
                await anyio.to_thread.run_sync(core.files.sweep)
            except Exception:  # a full or missing disk must not stop the loop
                log.exception("cleaning up files failed")
            try:
                # Drop boxes empty themselves; what nobody fetched becomes a case.
                await anyio.to_thread.run_sync(files_domain.tidy, core)
            except Exception:  # a store hiccup must not stop the loop
                log.exception("tidying the drop boxes failed")
            try:
                # Copies of repositories from before a deletion, after 90 days.
                await anyio.to_thread.run_sync(security_github_copy.tidy, core)
            except Exception:  # a full or missing disk must not stop the loop
                log.exception("cleaning up copies of repositories failed")
            try:
                # Vault items that were removed long enough ago are erased.
                await anyio.to_thread.run_sync(security_bin.tidy, core)
            except Exception:  # a vault that cannot be opened must not stop the loop
                log.exception("clearing the bin of the vault failed")
        await anyio.sleep(WAKE_INTERVAL)


async def _send_sign_outs(core: Core) -> None:
    """Sign-ins that ended in MVD end at the services too (ADR 0005 decision 5). A task of its
    own, so a slow service does not hold up the rounds above."""
    while True:
        try:
            await anyio.to_thread.run_sync(send_sign_outs, core)
        except Exception:  # a store hiccup must not stop the loop
            log.exception("sending sign-outs failed")
        await anyio.sleep(SIGN_OUT_INTERVAL)


async def _begin_concierge(core: Core) -> None:
    """Before the first request, so its role is there from the start."""
    try:
        await anyio.to_thread.run_sync(concierge_runner.begin, core)
    except Exception:  # a store hiccup: the same work is done later by itself
        log.exception("starting the Concierge failed")


async def _answer_as_concierge(core: Core, ending: threading.Event) -> None:
    """The AI inside MVD answers what waits for the Concierge (ADR 0023), one message at a
    time. A task of its own, because an answer can take minutes. Off, it is one small look.
    ``ending`` ends an answer that runs, so stopping MVD waits for a moment only."""
    while True:
        busy = False
        try:
            if core.ai.port is not None:
                await anyio.to_thread.run_sync(core.ai.port.tend)
        except Exception:  # a store hiccup must not stop the loop
            log.exception("keeping the sign-in at an AI provider failed")
        try:
            await anyio.to_thread.run_sync(concierge_runner.check_key, core)
            busy = await anyio.to_thread.run_sync(
                lambda: concierge_runner.run_once(core, ending=ending.is_set)
            )
        except Exception:  # a store hiccup must not stop the loop
            log.exception("answering as the Concierge failed")
        if not busy:
            await anyio.sleep(CONCIERGE_INTERVAL)


def create_app(core: Core, public_listener: bool = False) -> FastAPI:
    """The web app. ``public_listener``: this app serves a public entrance's own listener
    (ADR 0013 A), where every request follows the public rules; the background rounds run
    in the private app only."""
    mcp = McpServer(core)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        ending = threading.Event()
        if not public_listener:
            await _begin_concierge(core)
        async with mcp.running(), anyio.create_task_group() as tasks:
            if not public_listener:
                tasks.start_soon(_send_wakes, core)
                tasks.start_soon(_send_sign_outs, core)
                tasks.start_soon(_answer_as_concierge, core, ending)
            try:
                yield
            finally:
                ending.set()
                tasks.cancel_scope.cancel()

    app = FastAPI(
        title="MegaVibe Dashboard",
        version=__version__,
        openapi_url=None,  # served below, for signed-in callers only
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.core = core

    # What the database cannot hold is a fault of the request, wherever it came in.
    @app.exception_handler(UnicodeEncodeError)
    async def half_character(request: Request, exc: UnicodeEncodeError) -> Response:
        if not any("\ud800" <= c <= "\udfff" for c in exc.object[exc.start : exc.end]):
            raise exc
        log.warning("refused: the text holds half a character", exc_info=exc)
        return JSONResponse({"detail": "the text holds half a character"}, status_code=400)

    @app.exception_handler(OverflowError)
    async def number_too_large(request: Request, exc: OverflowError) -> Response:
        if "SQLite INTEGER" not in str(exc):
            raise exc
        log.warning("refused: a number is too large", exc_info=exc)
        return JSONResponse({"detail": "a number is too large"}, status_code=400)

    app.state.mcp = mcp

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Changes through the API carry a digest of the exact request, so an action in
        # mode ``approve`` can be bound to it (ADR 0003 decision 7).
        context = None
        if request.method in APPROVABLE_METHODS and request.url.path.startswith("/api/"):
            length = request.headers.get("content-length")
            no_body = length is None and "transfer-encoding" not in request.headers
            if no_body or (
                length is not None and length.isdigit() and int(length) <= APPROVAL_BODY_LIMIT
            ):
                # Only a declared, bounded body is read here; a streamed one gets no context.
                body = b"" if no_body else await request.body()
                query = request.url.query
                approval = request.headers.get(APPROVAL_HEADER)
                proposal = request.headers.get(PROPOSAL_HEADER)
                context = RequestContext(
                    request_digest(request.method, request.url.path, query, body),
                    f"{request.method} {request.url.path}{'?' + query if query else ''}",
                    approval if approval and APPROVAL_ID.fullmatch(approval) else None,
                    body=body,
                    # Without the right, file a proposal instead (ADR 0003 decision 15).
                    propose=request.headers.get(PROPOSE_HEADER, "").strip() == "1",
                    reason=unquote(request.headers.get(REASON_HEADER, ""))[:500],
                    proposal=proposal if proposal and PROPOSAL_ID.fullmatch(proposal) else None,
                )
        with serving(context):
            return await call_next(request)

    @app.middleware("http")
    async def public_entrance(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # A public entrance closes every way in but its two front doors (``mvd.core.public``),
        # whatever the proxy in front of it passes on. On the public listener that holds for
        # every request; on the private one also for a public entrance's host.
        is_public = public_listener or core.origins.public_host(request.headers.get("host"))
        is_local = core.origins.on_local(request.headers.get("host"))
        public.mark(request.scope, is_public, is_local)
        if is_public and public.refused(request.method, request.url.path, request.headers):
            return JSONResponse({"detail": "not on this address"}, status_code=403)
        if is_local and public.closed_sign_in(request.method, request.url.path):
            return JSONResponse({"detail": "not on this address"}, status_code=403)
        sid = request.cookies.get(COOKIE) if is_public or is_local else None
        if sid:
            remembered = await run_in_threadpool(core.sessions.is_remembered, sid)
            if remembered:
                public.drop_cookie(request.scope, COOKIE)
        return await call_next(request)

    def microphone() -> bool:
        return any(d.microphone is not None and d.microphone(core) for d in core.domains)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        # The policy of the page itself counts; every other answer keeps the microphone off.
        if (
            request.method == "GET"
            and request.url.path == "/"
            and response.status_code in (200, 304)
            and not public.on_public(request.scope)
            and await run_in_threadpool(microphone)
        ):
            response.headers["Permissions-Policy"] = WITH_MICROPHONE
        for name, value in SECURITY_HEADERS.items():
            if name == HSTS and public.on_local(request.scope):
                continue  # it holds for every port of that name, also of plain pages there
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/") or request.url.path == public.API_DESCRIPTION:
            response.headers.setdefault("Cache-Control", "no-store")
        elif request.url.path == "/" or request.url.path.startswith("/static/"):
            # Ask every time whether it changed (a 304 when not). The scripts of the page have
            # an address per release and are kept (``mvd.ui.pages``).
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.get("/health")
    def health() -> dict[str, object]:
        overall = Health(Status.OK)
        for domain in core.domains:
            if domain.health and domain.health(core).status is not Status.OK:
                overall = Health(Status.WARNING, "a domain reports a problem")
                break
        return {**overall.to_json(), "version": __version__}

    # The description of the API, for whoever may call it: any signed-in caller (issue #158).
    @app.get(
        public.API_DESCRIPTION, include_in_schema=False, dependencies=[Depends(core_web.caller)]
    )
    def api_description() -> JSONResponse:
        return JSONResponse(app.openapi())

    for domain in core.domains:
        if domain.router is not None:
            app.include_router(domain.router(core), prefix=f"/api/{domain.name}")

    # OAuth for MCP clients (ADR 0003 decision 9a): metadata, authorize, token, register.
    app.include_router(core_web_oauth.public_router(core))
    # One sign-in for every estate service (ADR 0005): OpenID Connect for registered services.
    app.include_router(core_web_oidc.public_router(core))

    # One MCP server for every entity (ADR 0001 decision 6); the tools come from the domains.
    app.router.routes.append(Route(MCP_PATH, mcp, methods=["GET", "POST", "DELETE"]))
    app.router.routes.append(Route(MCP_URL_PATH, mcp, methods=["GET", "POST", "DELETE"]))
    # Also on the bare address, which people fill in at an AI service; its GET is the page.
    app.router.routes.append(BareRoute(mcp))
    release = Release(ui.STATIC)
    app.state.release = release.version
    app.add_api_route("/", release.index, include_in_schema=False)
    app.add_api_route(
        "/static/v-{version}/{name:path}",
        release.file,
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    # The service worker must come from the root to serve the whole app (ADR 0014).
    app.add_api_route("/sw.js", ui.service_worker, include_in_schema=False)
    app.mount("/static", Static(release, ui.STATIC), name="static")
    return app
