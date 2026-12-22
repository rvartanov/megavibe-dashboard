"""The vault as core's :class:`~mvd.core.settings.SecretStore` (ADR 0011 decision 8).

Secrets set on the Settings page (the SMTP password, a DNS provider key) live in the vault
folder ``mvd/``, reserved for MVD itself. Core never reads the vault directly: ``mvd.app``
wires this port. The vault's own key is never set from a page.
"""

from __future__ import annotations

from mvd.core.settings import SECRET_FOLDER, TopicStatus
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import VaultError, VaultNotFound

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


def vault_status(settings: Settings | None = None) -> TopicStatus:
    """Settings > Vault: works, not set up, or a problem; never a path or the key."""
    try:
        Service(settings).vault()
    except NotConfigured:
        return TopicStatus("vault", "not_set_up", "settings.status.vault.none")
    except VaultError:
        return TopicStatus("vault", "problem", "settings.status.vault.broken")
    return TopicStatus("vault", "works")
