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
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from mvd.core.paths import InsecurePathError
from mvd.security.vault import Vault, VaultError

ENV_DIR = "MVD_VAULT_DIR"
ENV_KEY_FILE = "MVD_VAULT_KEY_FILE"
CREDENTIAL = "vault-master"
ENV_CREDENTIALS = "CREDENTIALS_DIRECTORY"
ROOT_UID = 0


class NotConfigured(Exception):
    """No vault directory is set."""


@dataclass(frozen=True)
class Settings:
    """Where the vault is; tests pass the directory and key directly."""

    directory: Path | None = None
    key: bytes | None = None
    environ: Mapping[str, str] | None = None


def _credential_name(path: Path, credentials: str | None) -> tuple[str, str] | None:
    """The resolved credentials directory and file name when ``path`` sits directly in it.

    ``credentials`` is ``$CREDENTIALS_DIRECTORY``, which systemd sets to an absolute path.
    Both sides are resolved, so a path that only reaches the directory through a symlink
    elsewhere still counts, and a symlink out of it does not (the file itself is opened
    without following a symlink).
    """
    if not credentials or not Path(credentials).is_absolute():
        return None
    if path.name in ("", ".", ".."):
        return None
    try:
        directory = os.path.realpath(credentials)
        parent = os.path.realpath(path.parent)
    except (OSError, ValueError):
        return None
    return (directory, path.name) if parent == directory else None


def _key_file_ok(st: os.stat_result, credential: bool) -> bool:
    if not stat.S_ISREG(st.st_mode):
        return False
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid == os.geteuid() and mode in (0o400, 0o600):
        return True
    # A systemd credential: root's read-only file, read through an ACL (we opened it).
    return credential and st.st_uid == ROOT_UID and mode in (0o400, 0o440)


def _credentials_dir_ok(st: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(st.st_mode)
        and st.st_uid in (ROOT_UID, os.geteuid())
        and not stat.S_IMODE(st.st_mode) & 0o022
    )


def _open_key(path: Path, credentials_directory: str | None) -> tuple[int, bool]:
    """An open file descriptor for the key and whether it is a systemd credential."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    found = _credential_name(path, credentials_directory)
    if found is None:
        return os.open(path, flags), False
    directory, name = found
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(directory, dir_flags)
    try:
        if not _credentials_dir_ok(os.fstat(dir_fd)):
            # Not a directory systemd made: only the strict rule applies.
            return os.open(path, flags), False
        return os.open(name, flags, dir_fd=dir_fd), True
    finally:
        os.close(dir_fd)


def read_private(path: Path, credentials_directory: str | None, limit: int) -> bytes:
    """A secret from a private file, at most ``limit`` bytes, or :class:`VaultError`.

    ``credentials_directory`` is ``$CREDENTIALS_DIRECTORY``; only a file directly inside it
    may be the root-owned 0400 or 0440 credential file systemd makes.
    """
    try:
        fd, credential = _open_key(path, credentials_directory)
    except OSError as exc:
        raise VaultError(f"the key file cannot be opened: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as handle:
        if not _key_file_ok(os.fstat(handle.fileno()), credential):
            raise VaultError(
                "the key file must be a private 0400 or 0600 file, or a systemd credential"
            )
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise VaultError("the key file is too large")
    return data


def read_key(path: Path, credentials_directory: str | None = None) -> bytes:
    """The master key from a private file: exactly 32 bytes."""
    data = read_private(path, credentials_directory, 32)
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
