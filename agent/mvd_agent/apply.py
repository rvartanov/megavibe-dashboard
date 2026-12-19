"""Applying the routes MVD wants on this machine (ADR 0006 step 3).

MVD renders one Caddyfile fragment per machine. The machine's own Caddyfile imports it (for
example ``import mvd.d/*.caddy``); everything else in that Caddyfile stays the machine's own.
The agent only ever writes that one managed file, and only when the file is missing or was
written by MVD before (it starts with MVD's header), so a person's file is never overwritten.

One apply, in order:

1. check the new file (MVD's header with the revision, size limit);
2. write it next to the managed file and move it into place in one step, keeping the old text;
3. ``caddy validate`` the whole Caddyfile;
4. ``caddy reload`` it through the local admin address;
5. check that the running configuration serves every host of the desired routes;
6. report the result to MVD.

When step 3, 4 or 5 fails the old file goes back (or the new one is removed when there was
none) and Caddy is reloaded with it, then the failure is reported; MVD pauses changes to the
machine until a person resumes them. A revision that failed is not tried again by this
process; a restart tries it once more.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mvd_agent import collect

HEADER = "# Managed by MVD: changes here are overwritten."
REVISION = re.compile(r"\A# Managed by MVD: changes here are overwritten\. Revision (\d+)\.\n")
MAX_FILE_BYTES = 256 * 1024
TIMEOUT = 60

Runner = Callable[[list[str]], tuple[int, str]]
Reader = Callable[[], dict[str, Any] | None]


def run_program(argv: list[str]) -> tuple[int, str]:
    """Run a fixed argument list (no shell); the exit code and the last output."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument lists, no shell
            argv, capture_output=True, text=True, timeout=TIMEOUT, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, type(exc).__name__
    return done.returncode, (done.stderr or done.stdout)[-2000:]


def revision_of(text: str | None) -> int | None:
    """The revision in MVD's header, or None for a missing or foreign file."""
    if text is None:
        return None
    found = REVISION.match(text)
    return int(found.group(1)) if found else None


@dataclass
class Applier:
    """Applies MVD's file for this machine to the local Caddy."""

    managed: Path
    caddyfile: Path
    caddy: str
    admin: str
    run: Runner = run_program
    running: Reader | None = None
    failed: set[int] = field(default_factory=set)
    reported: int | None = None

    def _read(self) -> str | None:
        try:
            return self.managed.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def _write(self, text: str) -> None:
        folder = self.managed.parent
        handle, name = tempfile.mkstemp(prefix=".mvd-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(name, 0o644)  # Caddy reads it as its own user
            os.replace(name, self.managed)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def _restore(self, old: str | None) -> None:
        if old is None:
            self.managed.unlink(missing_ok=True)
        else:
            self._write(old)

    def _caddy(self, command: str) -> bool:
        argv = [self.caddy, command, "--config", str(self.caddyfile), "--adapter", "caddyfile"]
        if command == "reload":
            argv += ["--address", self.admin.removeprefix("http://")]
        return self.run(argv)[0] == 0

    def _serves(self, routes: list[dict[str, Any]]) -> bool:
        read = self.running or (lambda: collect.caddy_config(self.admin))
        hosts = {s["host"] for s in collect.sites(read())}
        return all(r.get("domain") in hosts for r in routes)

    def step(self, desired: dict[str, Any]) -> tuple[int, bool, str | None] | None:
        """Apply ``desired`` when it is new: ``(revision, ok, code)`` to report, or None when
        there is nothing to report."""
        revision = desired.get("revision")
        text = desired.get("file")
        if not isinstance(revision, int) or not isinstance(text, str):
            return None
        old = self._read()
        current = revision_of(old)
        if old is not None and current is None:
            if revision in self.failed:
                return None
            self.failed.add(revision)
            return (revision, False, "managed_foreign")
        if current == revision:
            if revision > 0 and self.reported != revision:
                # Applied before (perhaps by an earlier run that stopped before it reported).
                self.reported = revision
                return (revision, True, None)
            return None
        if revision == 0 and old is None:
            return None  # nothing managed yet, nothing to write
        if revision in self.failed:
            return None
        if revision_of(text) != revision or len(text.encode("utf-8")) > MAX_FILE_BYTES:
            self.failed.add(revision)
            return (revision, False, "file_invalid")
        self._write(text)
        code = None
        if not self._caddy("validate"):
            code = "caddy_invalid"
        elif not self._caddy("reload"):
            code = "reload_failed"
        elif not self._serves(desired.get("routes") or []):
            code = "check_failed"
        if code is not None:
            self._restore(old)
            if code != "caddy_invalid":
                self._caddy("reload")  # back to what ran before
            self.failed.add(revision)
            return (revision, False, code)
        self.reported = revision
        return (revision, True, None)
