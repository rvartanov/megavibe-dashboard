"""The vault as the security domain uses it: where it is, its key and what a caller sees.

The vault directory comes from ``MVD_VAULT_DIR`` and the 32-byte master key from the file
``MVD_VAULT_KEY_FILE`` or, under systemd, the credential ``vault-master``
(``$CREDENTIALS_DIRECTORY/vault-master``). The key file must be a private regular file of
this user (mode 0400 or 0600). A file directly inside ``$CREDENTIALS_DIRECTORY`` may also be
the root-owned 0400 or 0440 file systemd makes, which the service reads through an ACL.
Without a directory the vault is simply not configured.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from mvd.core.paths import InsecurePathError
from mvd.core.secret_file import read_secret_file
from mvd.security.vault import Vault, VaultError

ENV_DIR = "MVD_VAULT_DIR"
ENV_KEY_FILE = "MVD_VAULT_KEY_FILE"
CREDENTIAL = "vault-master"
ENV_CREDENTIALS = "CREDENTIALS_DIRECTORY"


class NotConfigured(Exception):
    """No vault directory is set."""


@dataclass(frozen=True)
class Settings:
    """Where the vault is; tests pass the directory and key directly."""

    directory: Path | None = None
    key: bytes | None = None
    environ: Mapping[str, str] | None = None


def read_private(path: Path, credentials_directory: str | None, limit: int) -> bytes:
    """A secret from a private file, at most ``limit`` bytes, or :class:`VaultError`.

    ``credentials_directory`` is ``$CREDENTIALS_DIRECTORY``; only a file directly inside it
    may be the root-owned 0400 or 0440 credential file systemd makes.
    """
    try:
        data = read_secret_file(path, credentials_directory, limit=limit + 1)
    except InsecurePathError:
        raise VaultError(
            "the key file must be a private 0400 or 0600 file, or a systemd credential"
        ) from None
    except OSError as exc:
        raise VaultError(f"the key file cannot be opened: {exc.strerror}") from None
    if len(data) > limit:
        raise VaultError("the key file is too large")
    return data


def read_key(path: Path, credentials_directory: str | None = None) -> bytes:
    """The master key from a private file: exactly 32 bytes."""
    data = read_private(path, credentials_directory, 33)
    if len(data) != 32:
        raise VaultError("the vault key must be exactly 32 bytes")
    return data


class Service:
    """Opens the vault for one request."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self.settings.environ is None else self.settings.environ

    def directory(self) -> Path | None:
        if self.settings.directory is not None:
            return self.settings.directory
        value = self.environ.get(ENV_DIR)
        return Path(value) if value else None

    def _key(self) -> bytes:
        if self.settings.key is not None:
            return self.settings.key
        path = self.environ.get(ENV_KEY_FILE)
        credentials = self.environ.get(ENV_CREDENTIALS)
        if not path and credentials:
            path = str(Path(credentials) / CREDENTIAL)
        if not path:
            raise VaultError(f"no vault key: set {ENV_KEY_FILE} or the credential {CREDENTIAL}")
        return read_key(Path(path), credentials)

    def vault(self) -> Vault:
        directory = self.directory()
        if directory is None:
            raise NotConfigured
        key = self._key()
        try:
            return Vault(directory, key)
        except (InsecurePathError, OSError, sqlite3.Error) as exc:
            # A directory that is not private or a damaged file: say what kind, no paths.
            raise VaultError(f"the vault cannot be opened ({type(exc).__name__})") from None

    def visible_folders(self, allowed: Callable[[str], bool]) -> list[str]:
        """The folders ``allowed`` lets through, sorted."""
        return [f for f in self.vault().folders() if allowed(f)]
