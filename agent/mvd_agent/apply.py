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
5. check that the running configuration serves every host of the desired routes, and that
   every changed route answers through the local Caddy (no 502, 503 or 504);
6. report the result to MVD, again on every poll until MVD has it.

When step 3, 4 or 5 fails the old file goes back (or the new one is removed when there was
none) and Caddy is reloaded with it, then the failure is reported; MVD pauses changes to the
machine until a person resumes them. A revision that failed is not tried again by this
process; a restart tries it once more. A file that cannot be written (a full disk) is such a
failure too, so the agent goes on reporting. When the old file cannot go back, it says so
(``restore_failed``) and tries again every round, before anything else. A file already on disk
with the desired revision (an earlier run may have stopped halfway) is validated, reloaded and
checked before it counts.
"""

from __future__ import annotations

import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mvd_agent import collect

HEADER = "# Managed by MVD: changes here are overwritten."
REVISION = re.compile(r"\A# Managed by MVD: changes here are overwritten\. Revision (\d+)\.\n")
MAX_FILE_BYTES = 256 * 1024
TIMEOUT = 60
LOCAL_CERT_WAIT = 5.0  # seconds; Caddy's own authority issues in well under one
PROBE_PORTS = {"http": 80, "https": 443}  # the machine Caddy's default listeners

Runner = Callable[[list[str]], tuple[int, str]]
Reader = Callable[[], dict[str, Any] | None]


def run_program(argv: list[str]) -> tuple[int, str]:
    """Run a fixed argument list (no shell); the exit code and the last output."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument lists, no shell
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT,
            check=False,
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
    probe: Callable[[dict[str, Any]], bool] = field(default=lambda route: probe_route(route))
    failed: set[int] = field(default_factory=set)
    reported: int | None = None
    pending: tuple[int, bool, str | None] | None = None
    last_routes: list[dict[str, Any]] | None = None
    # The earlier file and the one written over it, when the earlier one could not go back yet.
    undo: tuple[bytes | None, bytes | None] | None = None

    def _read(self) -> bytes | None:
        try:
            return self.managed.read_bytes()
        except FileNotFoundError:
            return None

    def _write(self, content: bytes) -> None:
        folder = self.managed.parent
        handle, name = tempfile.mkstemp(prefix=".mvd-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(content)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(name, 0o644)  # Caddy reads it as its own user
            os.replace(name, self.managed)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def _restore(self, old: bytes | None) -> None:
        self.undo = (old, self._read())
        if old is None:
            self.managed.unlink(missing_ok=True)
        else:
            self._write(old)
        self.undo = None

    def _restored(self) -> bool:
        """Put the earlier file back when that did not work before (a full disk), but never
        over what somebody else put there since."""
        if self.undo is None:
            return True
        old, written = self.undo
        try:
            if self._read() != written:
                self.undo = None
                return True
            self._restore(old)
        except OSError:
            return False
        self._caddy("reload")
        return True

    def _caddy(self, command: str) -> bool:
        argv = [self.caddy, command, "--config", str(self.caddyfile), "--adapter", "caddyfile"]
        if command == "reload":
            argv += ["--address", self.admin.removeprefix("http://")]
        return self.run(argv)[0] == 0

    def _serves(self, routes: list[dict[str, Any]]) -> bool:
        read = self.running or (lambda: collect.caddy_config(self.admin))
        hosts = {s["host"] for s in collect.sites(read())}
        return all(r.get("domain") in hosts for r in routes)

    def _answers(self, routes: list[dict[str, Any]]) -> bool:
        """Every changed route answers through the local Caddy (ADR 0006 decision 3). Routes
        that were already in place before are left out, so one broken service elsewhere does
        not block every change."""
        before = {_key(r) for r in self.last_routes or []}
        return all(self.probe(r) for r in routes if _key(r) not in before)

    def _activate(self, routes: list[dict[str, Any]]) -> str | None:
        """Validate, reload and check what is on disk now; the failure code or None."""
        if not self._caddy("validate"):
            return "caddy_invalid"
        if not self._caddy("reload"):
            return "reload_failed"
        if not self._serves(routes) or not self._answers(routes):
            return "check_failed"
        return None

    def delivered(self) -> None:
        """MVD has the pending result; the next step may go on."""
        self.pending = None

    def step(self, desired: dict[str, Any]) -> tuple[int, bool, str | None] | None:
        """The result to report to MVD, or None when there is nothing to report. A result
        stays pending, and is returned again, until :meth:`delivered` is called."""
        if self._restored() and self.pending is None:
            self.pending = self._step(desired)
        return self.pending

    def _step(self, desired: dict[str, Any]) -> tuple[int, bool, str | None] | None:
        revision = desired.get("revision")
        text = desired.get("file")
        routes = desired.get("routes") or []
        if not isinstance(revision, int) or not isinstance(text, str):
            return None
        if revision in self.failed or (revision == self.reported):
            return None
        try:
            return self._put(revision, text, routes)
        except OSError:  # a full disk, or a folder that became read-only
            code = "apply_failed" if self.undo is None else "restore_failed"
            return self._done(revision, routes, code)

    def _put(
        self, revision: int, text: str, routes: list[dict[str, Any]]
    ) -> tuple[int, bool, str | None] | None:
        old = self._read()
        current = None if old is None else revision_of(old.decode("utf-8", errors="replace"))
        if old is not None and current is None:
            self.failed.add(revision)
            return (revision, False, "managed_foreign")
        if current == revision:
            if revision == 0:
                return None
            # On disk from an earlier run that may have stopped halfway: check that it runs
            # before saying so. There is no earlier file left to go back to.
            code = self._activate(routes)
            if code == "check_failed" and self._serves(routes):
                # Caddy serves them and only a service behind it does not answer: they are in
                # place before the next change.
                self.last_routes = routes
            return self._done(revision, routes, code)
        if revision == 0 and old is None:
            return None  # nothing managed yet, nothing to write
        if revision_of(text) != revision or len(text.encode("utf-8")) > MAX_FILE_BYTES:
            self.failed.add(revision)
            return (revision, False, "file_invalid")
        self._write(text.encode("utf-8"))
        code = self._activate(routes)
        if code is not None:
            self._restore(old)
            if code != "caddy_invalid":
                self._caddy("reload")  # back to what ran before
        return self._done(revision, routes, code)

    def _done(
        self, revision: int, routes: list[dict[str, Any]], code: str | None
    ) -> tuple[int, bool, str | None]:
        if code is not None:
            self.failed.add(revision)
            return (revision, False, code)
        self.reported = revision
        self.last_routes = routes
        return (revision, True, None)


def _key(route: dict[str, Any]) -> str:
    return json.dumps(
        {k: route.get(k) for k in ("domain", "path", "port", "transport", "access")},
        sort_keys=True,
    )


def probe_route(route: dict[str, Any]) -> bool:
    """Ask the local Caddy for the route, as a client on this machine would. Only an answer
    that the service behind it is down (502, 503, 504) or no answer at all counts as broken;
    a certificate that is not issued yet, a redirect or a 404 from the service do not.

    Right after a reload a new name never has its certificate yet. One of the machine's own
    authority (``local_https``) follows within moments, so the probe waits for it; otherwise
    a dead service behind a new local route would pass."""
    wait = LOCAL_CERT_WAIT if route.get("access") == "local_https" else 0.0
    end = time.monotonic() + wait
    while (answers := _probe_once(route)) is None:
        if time.monotonic() >= end:
            return True  # no certificate yet (for example ACME still at work)
        time.sleep(0.1)
    return answers


def _probe_once(route: dict[str, Any]) -> bool | None:
    """One request; None when the TLS handshake finds no certificate."""
    domain = str(route.get("domain", ""))
    path = str(route.get("path") or "/")
    secure = route.get("access") != "local_http"
    try:
        port = PROBE_PORTS["https" if secure else "http"]
        with socket.create_connection(("127.0.0.1", port), TIMEOUT) as raw:
            conn: socket.socket = raw
            if secure:
                context = ssl.create_default_context()
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE  # our own Caddy on loopback; not trust
                try:
                    conn = context.wrap_socket(raw, server_hostname=domain)
                except ssl.SSLError:
                    return None
            request = f"GET {path} HTTP/1.1\r\nHost: {domain}\r\nConnection: close\r\n\r\n"
            conn.sendall(request.encode("ascii"))
            with conn.makefile("rb") as answer:
                line = answer.readline(256)  # the whole status line, however it arrives
            status = line.split(b" ", 2)
    except OSError:
        return False
    if not line.endswith(b"\n") or len(status) < 2 or not status[1].isdigit():
        return False
    return status[1] not in (b"502", b"503", b"504")
