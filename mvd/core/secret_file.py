"""Reading a key or password file that only this service may read.

The file must be a private regular file of this user (mode 0400 or 0600). A file directly
inside ``$CREDENTIALS_DIRECTORY`` may also be the root-owned 0400 or 0440 file systemd makes
for a service with its own user, which the service reads through an ACL.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from mvd.core.paths import InsecurePathError

ROOT_UID = 0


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


def read_secret_file(path: Path, credentials_directory: str | None, *, limit: int) -> bytes:
    """At most ``limit`` bytes of the file, checked on the file that was opened.

    ``credentials_directory`` is ``$CREDENTIALS_DIRECTORY``. Raises ``OSError`` when the file
    cannot be opened or read, ``InsecurePathError`` when others may reach it.
    """
    fd, credential = _open_key(path, credentials_directory)
    with os.fdopen(fd, "rb") as handle:
        if not _key_file_ok(os.fstat(handle.fileno()), credential):
            raise InsecurePathError("the file is not private")
        return handle.read(limit)
