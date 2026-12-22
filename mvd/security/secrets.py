"""The vault as core's :class:`~mvd.core.settings.SecretStore` (ADR 0011 decision 8).

Secrets set on the Settings page (the SMTP password, a DNS provider key) live in the vault
folder ``mvd/``, reserved for MVD itself. Core never reads the vault directly: ``mvd.app``
wires this port. The vault's own key is never set from a page.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from mvd.core.settings import SECRET_FOLDER, Kind, Setting, TopicStatus
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import VaultError, VaultNotFound

log = logging.getLogger(__name__)

RESERVED_MESSAGE = "used by MVD itself: change these on the Settings page"


def reserved(folder: str) -> bool:
    """The folder ``mvd/`` (and anything below it), which MVD keeps for itself."""
    return folder == SECRET_FOLDER or folder.startswith(SECRET_FOLDER + "/")


class VaultSecrets:
    """Reads and writes items in the vault folder ``mvd/``; opens the vault per call."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._service = Service(settings)

    def available(self) -> bool:
        try:
            self._service.vault()
        except (NotConfigured, VaultError):
            return False
        return True

    def read(self, name: str) -> str | None:
        try:
            return self._service.vault().get(SECRET_FOLDER, name)
        except (NotConfigured, VaultError, VaultNotFound):
            return None

    def write(self, name: str, value: str) -> None:
        vault = self._service.vault()
        if SECRET_FOLDER not in vault.folders():
            vault.create_folder(SECRET_FOLDER)
        vault.put(SECRET_FOLDER, name, value)

    def remove(self, name: str) -> None:
        try:
            self._service.vault().remove(SECRET_FOLDER, name)
        except (NotConfigured, VaultError, VaultNotFound):
            return


def secret_names(declared: Iterable[Setting]) -> set[str]:
    """The item names MVD itself keeps in the folder ``mvd/``."""
    return {s.secret_name for s in declared if s.kind is Kind.SECRET}


def foreign_items(settings: Settings | None, names: set[str]) -> tuple[list[str], int]:
    """Items in ``mvd/`` (or a folder below it) that MVD did not put there: a vault from
    before MVD reserved the folder. Returns the folders and how many items; never a value.
    Empty when there is no vault."""
    try:
        vault = Service(settings).vault()
        folders: list[str] = []
        count = 0
        for folder in vault.folders():
            if not reserved(folder):
                continue
            # Below ``mvd/`` MVD keeps nothing: every item there is someone else's.
            own = names if folder == SECRET_FOLDER else set()
            found = [n for n in vault.names(folder) if n not in own]
            if found:
                folders.append(folder)
                count += len(found)
    except (NotConfigured, VaultError, VaultNotFound, OSError, ValueError):
        return [], 0
    return folders, count


def warn_foreign_items(settings: Settings | None, names: set[str]) -> None:
    """At start-up: say in the log that the reserved folder holds items from before, which
    the vault pages and the compatibility API no longer give out (the refusal stays)."""
    folders, count = foreign_items(settings, names)
    if folders:
        log.warning(
            "the vault folder %s/ is reserved for MVD's own settings, but %d item(s) in %s"
            " were not put there by MVD and can no longer be read or changed through the"
            " vault: move them to another folder (see docs/settings.md, upgrade note)",
            SECRET_FOLDER,
            count,
            ", ".join(folders),
        )


def vault_status(settings: Settings | None = None, names: set[str] | None = None) -> TopicStatus:
    """Settings > Vault: works, not set up, or a problem; never a path or the key. Items in
    the reserved folder that MVD did not put there are a problem: nobody can reach them
    through the vault any more until they are moved."""
    try:
        Service(settings).vault()
    except NotConfigured:
        return TopicStatus("vault", "not_set_up", "settings.status.vault.none")
    except VaultError:
        return TopicStatus("vault", "problem", "settings.status.vault.broken")
    folders, count = foreign_items(settings, names or set())
    if folders:
        return TopicStatus(
            "vault",
            "problem",
            "settings.status.vault.reserved_items",
            values={"count": str(count), "folders": ", ".join(folders)},
        )
    return TopicStatus("vault", "works")
