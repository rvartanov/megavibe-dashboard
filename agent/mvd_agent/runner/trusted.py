"""Reading files that only root can have written.

A file counts as trusted when nobody but root (or the user the runner runs as, in a test)
could have changed it or put something else in its place: that holds for the file itself, for
every folder above it and for every symbolic link on the way.
"""

from __future__ import annotations

import os
import stat
from collections import deque
from pathlib import Path

from mvd_agent.runner import Refused

ROOT = 0
MAX_BYTES = 64 * 1024
MAX_LINKS = 40
OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH  # an ACL that lets someone write shows up here too


def check(path: Path, code: str, owner: int = ROOT) -> os.stat_result:
    """Walk to ``path`` from the root folder, link by link; ``Refused(code)`` when someone else
    could change what is found there. Gives the state of the file it ends at."""
    if not path.is_absolute() or ".." in path.parts:
        raise Refused(code)
    left = deque(path.parts[1:])
    here = Path("/")
    links = 0
    try:
        info = _own(here, owner, code)
        while left:
            part = left.popleft()
            if part == "..":  # only from a link; ``here`` is a real folder, so this is its parent
                here = here.parent
                info = _own(here, owner, code)
                continue
            step = here / part
            info = _own(step, owner, code)
            if not stat.S_ISLNK(info.st_mode):
                if left and not stat.S_ISDIR(info.st_mode):
                    raise Refused(code)
                here = step
                continue
            links += 1
            if links > MAX_LINKS:
                raise Refused(code)
            target = Path(os.readlink(step))
            if target.is_absolute():
                here = Path("/")
                left.extendleft(reversed(target.parts[1:]))
            else:
                left.extendleft(reversed(target.parts))
    except OSError:
        raise Refused(code) from None
    return info


def _own(path: Path, owner: int, code: str) -> os.stat_result:
    info = os.lstat(path)
    if info.st_uid not in (ROOT, owner):
        raise Refused(code)
    if stat.S_ISLNK(info.st_mode):
        return info  # a link has no mode of its own; its folder and owner were checked
    # In a sticky folder (/tmp) others can add names, but not replace one of root.
    sticky = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX
    if info.st_mode & OTHERS_WRITE and not sticky:
        raise Refused(code)
    return info


def read(path: Path, code: str, owner: int = ROOT) -> bytes:
    """The bytes of a trusted regular file, itself not a link; ``Refused(code)`` otherwise."""
    if not stat.S_ISREG(check(path, code, owner).st_mode):
        raise Refused(code)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as file:
            data = file.read(MAX_BYTES + 1)
    except OSError:
        raise Refused(code) from None
    if len(data) > MAX_BYTES:
        raise Refused(code)
    return data
