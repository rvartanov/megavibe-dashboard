"""The vault as the security domain uses it: where it is, its key and what a caller sees.

The vault directory comes from ``MVD_VAULT_DIR`` and the 32-byte master key from the file
``MVD_VAULT_KEY_FILE`` or, under systemd, the credential ``vault-master``
(``$CREDENTIALS_DIRECTORY/vault-master``). The key file must be a private regular file of
this user (mode 0400 or 0600). Without a directory the vault is simply not configured.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from mvd.core.paths import InsecurePathError
from mvd.security.vault import Vault, VaultError

ENV_DIR = "MVD_VAULT_DIR"
ENV_KEY_FILE = "MVD_VAULT_KEY_FILE"
CREDENTIAL = "vault-master"


class NotConfigured(Exception):
    """No vault directory is set."""


@dataclass(frozen=True)
class Settings:
    """Where the vault is; tests pass the directory and key directly."""

    directory: Path | None = None
    key: bytes | None = None
    environ: Mapping[str, str] | None = None


def read_key(path: Path) -> bytes:
    """The master key from a private file: exactly 32 bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise VaultError(f"the vault key file cannot be opened: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) not in (0o400, 0o600)
        ):
            raise VaultError("the vault key file must be a private 0400 or 0600 file")
        data = handle.read(33)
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
        if not path and self.environ.get("CREDENTIALS_DIRECTORY"):
            path = str(Path(self.environ["CREDENTIALS_DIRECTORY"]) / CREDENTIAL)
        if not path:
            raise VaultError(f"no vault key: set {ENV_KEY_FILE} or the credential {CREDENTIAL}")
        return read_key(Path(path))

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
