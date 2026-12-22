"""The accounts of the roles on this machine (ADR 0016 decision 8).

The runner makes the account that the policy names when its role first needs it: a system account
of its own, without a password, a login shell or a way in over SSH (it has expired, which only
signing in looks at). It is kept when the role loses its rights, so its number is never given to
another. An account the runner did not make is never used, whatever the policy says.
"""

from __future__ import annotations

import contextlib
import json
import os
import pwd
import stat
import subprocess
import tempfile
from pathlib import Path

from mvd_agent.runner import Refused
from mvd_agent.runner.policy import ACCOUNT

SYSTEMD_RUN = "/usr/bin/systemd-run"
USERADD = "/usr/sbin/useradd"
USERMOD = "/usr/sbin/usermod"
SHADOW = Path("/etc/shadow")
COMMENT = "MVD role account"
SHELL = "/usr/sbin/nologin"
HOMES = Path("/home")


class Accounts:
    def __init__(
        self, folder: Path, *, systemd_run: str = SYSTEMD_RUN, homes: Path = HOMES
    ) -> None:
        self._folder = folder / "accounts"
        self._systemd_run = systemd_run
        self._homes = homes

    def ensure(self, name: str) -> None:
        """The account is there and is ours, or ``Refused``."""
        if not ACCOUNT.fullmatch(name):
            raise Refused("account_unusable")
        try:
            made = self._made(name)
            there = _entry(name)
            if made is None:
                if there is not None:
                    raise Refused("account_taken")
                # Noted first: when the machine stops halfway, the account is still known as ours.
                self._note(name, None)
                self._add(name)
                there = _entry(name)
                made = {"uid": None}
            elif there is None and made["uid"] is None:
                self._add(name)  # noted, and never made
                there = _entry(name)
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            raise Refused("account_failed") from None
        if there is None:
            raise Refused("account_failed")
        uid = made["uid"]
        ours = (COMMENT, SHELL, str(self._homes / name))
        if there.pw_uid == 0 or (there.pw_gecos, there.pw_shell, there.pw_dir) != ours:
            raise Refused("account_taken")
        if uid is None:
            try:
                # A folder left behind by an account of before is not taken over with its files.
                if _owner(there.pw_dir) != there.pw_uid:
                    raise Refused("account_taken")
                self._note(name, there.pw_uid)
            except OSError:
                raise Refused("account_failed") from None
        elif uid != there.pw_uid:
            raise Refused("account_taken")  # removed by hand and made again by another
        try:
            if not _expired(name):
                # ``useradd`` leaves the date out for a system account, without a word.
                self._systemd("--expiredate=1970-01-02", name, program=USERMOD)
            if not _expired(name):
                raise Refused("account_failed")
        except (OSError, subprocess.TimeoutExpired):
            raise Refused("account_failed") from None

    def _add(self, name: str) -> None:
        self._systemd(
            "--system",
            "--user-group",
            "--create-home",
            f"--home-dir={self._homes / name}",
            "--key=HOME_MODE=0700",
            f"--shell={SHELL}",
            f"--comment={COMMENT}",
            name,
            program=USERADD,
        )

    def _systemd(self, *arguments: str, program: str) -> None:
        """Through systemd, as the runner itself can write nothing outside its own folder."""
        subprocess.run(  # noqa: S603 (fixed programs; the name passed the pattern)
            [
                self._systemd_run,
                "--quiet",
                "--wait",
                "--collect",
                f"--description=Account {arguments[-1]} for MVD",
                "--",
                program,
                *arguments,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"LC_ALL": "C.UTF-8"},
            timeout=30,
            check=False,  # what the account is now says enough
        )

    def _made(self, name: str) -> dict[str, int | None] | None:
        try:
            found = json.loads((self._folder / name).read_text(encoding="ascii"))
        except FileNotFoundError:
            return None
        uid = found["uid"]
        if uid is not None and (isinstance(uid, bool) or not isinstance(uid, int)):
            raise ValueError("uid")
        return {"uid": uid}

    def _note(self, name: str, uid: int | None) -> None:
        self._folder.mkdir(mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self._folder, prefix=".")
        try:
            with os.fdopen(fd, "w", encoding="ascii") as file:
                json.dump({"uid": uid}, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._folder / name)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise


def _entry(name: str) -> pwd.struct_passwd | None:
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def _expired(name: str) -> bool:
    """Whether nobody can sign in as this account, with a key it puts in its own home either."""
    for line in SHADOW.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(":")
        if fields[0] == name:  # the first one counts, as for the system itself
            return len(fields) > 7 and fields[7] == "1"
    return False


def _owner(folder: str) -> int | None:
    """The account a folder belongs to; None when it is something else, such as a link."""
    found = os.lstat(folder)
    return found.st_uid if stat.S_ISDIR(found.st_mode) else None
