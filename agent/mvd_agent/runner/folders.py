"""A folder for every agent that shares the account of a role on this machine.

Several agents may fill one role. With ``[role.<name>.agents]`` in the policy each of them works
in ``/var/lib/mvd-agents/<account>/<agent>``: that is its ``HOME``, its commands start there,
``/tmp`` is a folder of its own that stays, and it has a hundred ports to itself. So they do not
get in each other's way. It is no wall: they are one account, and whoever wants to can reach
the others' files. Agents that may not trust each other need a role each.

The folders are not in the account's home: root puts them in place for every command, and in its
own home the account could swap one for a link to a folder it may not enter.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from mvd_agent.runner import Refused

SYSTEMD_RUN = "/usr/bin/systemd-run"
INSTALL = "/usr/bin/install"
BASE = Path("/var/lib/mvd-agents")
FOLDER = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}", re.ASCII)
NOTES = "folders.json"
FIRST_PORT = 50000
PORTS = 100
MOST = 100  # agents that ever get ports on one machine: up to 59999


@dataclass(frozen=True)
class Place:
    """Where the commands of one agent run."""

    base: str
    home: str
    port_base: int | None

    @property
    def tmp(self) -> str:
        return f"{self.home}.tmp"

    def properties(self) -> list[str]:
        """Only its own folder is there, and ``/tmp`` is its own."""
        return [
            f"TemporaryFileSystem={self.base}:ro,mode=0755",
            f"BindPaths={self.home}",
            f"BindPaths={self.tmp}:/tmp",
        ]

    def environment(self) -> dict[str, str]:
        found = {"HOME": self.home}
        if self.port_base is not None:
            found["MVD_PORT_BASE"] = str(self.port_base)
        return found


class Folders:
    """The folders of the agents, and which ports each has (a private file)."""

    def __init__(self, state: Path, *, base: Path = BASE, systemd_run: str = SYSTEMD_RUN) -> None:
        self._base = base
        self._notes = state / NOTES
        self._systemd_run = systemd_run

    def ensure(self, account: pwd.struct_passwd, folder: str) -> Place:
        """The folder is there and is the account's, or ``Refused``."""
        if not FOLDER.fullmatch(folder):
            raise Refused("folder_failed")
        name = account.pw_name
        try:
            for parent in (str(self._base), f"{self._base}/{name}"):
                if not os.path.lexists(parent):
                    self._install("-m", "0755", "--", parent)
                if not _is_own(parent, os.geteuid(), closed=True):
                    raise Refused("folder_failed")  # the account could swap what is in it
            home = f"{self._base}/{name}/{folder}"
            mine = (home, f"{home}.tmp")
            if not all(_is_own(path, account.pw_uid) for path in mine):
                owner = ("-o", str(account.pw_uid), "-g", str(account.pw_gid))
                self._install("-m", "0700", *owner, "--", *mine)
            if not all(_is_own(path, account.pw_uid) for path in mine):
                raise Refused("folder_failed")
            place = Place(str(self._base), home, self._ports(f"{name}/{folder}"))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise Refused("folder_failed") from None
        return place

    def _install(self, *arguments: str) -> None:
        """Through systemd, as the runner itself can write nothing outside its own folder. As
        root, and safe as such: only root can change what is above the folders."""
        subprocess.run(  # noqa: S603 (fixed programs; the names passed their patterns)
            [
                self._systemd_run,
                "--quiet",
                "--wait",
                "--collect",
                "--description=Folder of an agent for MVD",
                "--",
                INSTALL,
                "-d",
                *arguments,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"LC_ALL": "C.UTF-8"},
            timeout=30,
            check=False,  # what is there now says enough
        )

    def _ports(self, name: str) -> int | None:
        """The first of the agent's ports, the same every time; None when all are given out."""
        try:
            known = json.loads(self._notes.read_text(encoding="ascii"))
        except FileNotFoundError:
            known = []
        if not isinstance(known, list) or not all(isinstance(one, str) for one in known):
            raise ValueError("folders")
        if name not in known:
            if len(known) >= MOST:
                return None
            known.append(name)
            self._write(known)
        return FIRST_PORT + PORTS * known.index(name)

    def _write(self, known: list[str]) -> None:
        fd, temporary = tempfile.mkstemp(dir=self._notes.parent, prefix=".")
        try:
            with os.fdopen(fd, "w", encoding="ascii") as file:
                json.dump(known, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._notes)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _is_own(path: str, uid: int, *, closed: bool = False) -> bool:
    """A real folder of this user, and with ``closed`` one that nobody else can write in."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return False
    if closed and found.st_mode & 0o022:
        return False
    return stat.S_ISDIR(found.st_mode) and found.st_uid == uid
