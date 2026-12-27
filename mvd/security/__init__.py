"""Security and access: who may do what, the vault, the access register and what is exposed.

The vault (``vault``) reads and writes the Secrets Service file format, so the service can
move in without re-encryption (``docs/migration/secrets-service.md``). The API under
``/api/security`` lists folders and item names, reads and writes values and searches names;
every route goes through core permissions with a ``vault:<folder>`` scope. ``mvd security import``
turns Secrets Service tokens into principals with the same reach (``importer``). The
compatibility API and the vault page arrive in their own changes. See ``docs/domains/security.md``.
"""

from __future__ import annotations

import contextlib
import sqlite3

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.packages import Part
from mvd.core.paths import InsecurePathError
from mvd.core.removal import VAULT, Leaving, RemovalError
from mvd.core.settings import Kind, SecretStore, Setting, TopicStatus
from mvd.core.tools import Tool
from mvd.security import github, web
from mvd.security.actions import ACTIONS, OVERVIEW_READ, ROLES, SCOPE_TYPE, scope_ok
from mvd.security.bin import BIN_DAYS, DEFAULT_BIN_DAYS
from mvd.security.importer import SCHEMA
from mvd.security.reads import (
    DEFAULT_ITEMS_PER_DAY,
    DEFAULT_PER_MINUTE,
    ITEMS_PER_DAY,
    PER_MINUTE,
)
from mvd.security.secrets import VaultSecrets, secret_names, vault_status, warn_foreign_items
from mvd.security.service import CREDENTIAL, ENV_DIR, ENV_KEY_FILE, NotConfigured, Service, Settings
from mvd.security.vault import VaultError, VaultNotFound

__all__ = ["DOMAIN", "Settings", "domain"]

SETTINGS = (
    # Deploy-time, status only (design section 3.3): never a value or a path to the key.
    Setting(
        "security.vault.directory",
        Kind.PATH,
        "settings.vault.directory",
        "vault",
        env=(ENV_DIR,),
        editable=False,
    ),
    Setting(
        "security.vault.key",
        Kind.PATH,
        "settings.vault.key",
        "vault",
        env=(ENV_KEY_FILE,),
        credential=CREDENTIAL,
        editable=False,
    ),
    # GitHub as a connection (ADR 0002): the App ID, and its key write only in the vault.
    *github.SETTINGS,
    # How fast a credential may read values, and from when many different ones are unusual
    # (:mod:`mvd.security.reads`).
    Setting(
        PER_MINUTE,
        Kind.NUMBER,
        "settings.vault.reads_per_minute",
        "vault",
        default=DEFAULT_PER_MINUTE,
        minimum=1,
        maximum=1000,
        hint="settings.vault.reads_per_minute.hint",
    ),
    Setting(
        ITEMS_PER_DAY,
        Kind.NUMBER,
        "settings.vault.items_per_day",
        "vault",
        default=DEFAULT_ITEMS_PER_DAY,
        minimum=1,
        maximum=1000,
        hint="settings.vault.items_per_day.hint",
    ),
    # How long a removed item waits in the bin before it is erased (:mod:`mvd.security.bin`).
    Setting(
        BIN_DAYS,
        Kind.NUMBER,
        "settings.vault.bin_days",
        "vault",
        default=DEFAULT_BIN_DAYS,
        minimum=1,
        maximum=3650,
        hint="settings.vault.bin_days.hint",
    ),
)


PACKAGES = (
    Part(
        "vault",
        places=("vault", "github"),
        look=("security.overview.read", "security.folder.read"),
        manage=("security.folder.create",),
        by_name=(
            "security.secret.read",
            "security.secret.write",
            "security.secret.move",
            "security.secret.remove",
            "security.secret.erase",
            "security.vault.export",
            "security.alias.remove",
            "security.token.manage",
            "security.github.read",
            "security.github.write",
            "security.github.workflows",
            "security.github.manage",
            "security.github.create",
            "security.github.delete",
            "security.github.visibility",
            "security.github.rename",
            "security.github.access",
        ),
    ),
)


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

    def own_items(core: Core) -> set[str]:
        return secret_names(core.settings.declared()) | core.wakes.key_names()

    def setup(core: Core) -> list[TopicStatus]:
        return [
            vault_status(settings, own_items(core)),
            github.status(core.settings),
        ]

    def secret_store(core: Core) -> SecretStore:
        # Wired once at start-up: say so in the log when the reserved folder ``mvd/``
        # already holds items from before (an upgrade), instead of hiding them silently.
        warn_foreign_items(settings, own_items(core))
        return VaultSecrets(settings)

    def leaving(core: Core) -> Leaving:
        """A key that came from the Secrets Service also exists in the vault's own tables,
        where a rollback would find it: it is revoked there too. The row in ``vault_token``
        stays: it says that the import ran."""

        def imported(agent: str) -> list[str]:
            with core.store.reading() as conn:
                rows = conn.execute("SELECT ss_id FROM vault_token WHERE principal = ?", (agent,))
                return [str(row[0]) for row in rows]

        def blocked(agent: str) -> str | None:
            return VAULT if imported(agent) and not VaultSecrets(settings).available() else None

        def last(agent: str) -> None:
            ids = imported(agent)
            if not ids:
                return
            try:
                vault = Service(settings).vault()
                for one in ids:
                    with contextlib.suppress(VaultNotFound):
                        vault.revoke_token(one, admin=True)
            except (NotConfigured, VaultError, InsecurePathError, OSError, sqlite3.Error):
                raise RemovalError(VAULT) from None

        return Leaving(
            goes=lambda agent: {"vault_keys": len(imported(agent))}, blocked=blocked, last=last
        )

    return Domain(
        name="security",
        label="domain.security",
        icon="shield",
        actions=ACTIONS,
        packages=PACKAGES,
        roles=ROLES,
        nav=(NavItem("/vault", "domain.security", "shield", OVERVIEW_READ, group="estate"),),
        router=router,
        tools=tools,
        health=health,
        schemas=(SCHEMA,),
        settings=SETTINGS,
        setup=setup,
        secret_store=secret_store,
        scope_checks={github.SCOPE_TYPE: github.scope_ok, SCOPE_TYPE: scope_ok},
        leaving=leaving,
        order=40,
    )


DOMAIN = domain()
