"""Carrying out a command and keeping what came of it (ADR 0016 decisions 8, 11 and 12).

Every command runs in its own transient systemd unit, made by ``systemd-run``: there systemd
gives it the account, the time and memory limit and, except for root, no way to more rights
(``NoNewPrivileges``). When it ends, whatever it left behind ends with it. The runner itself
has no network; the command has what its account has.

A stop on the machine itself (:func:`stop_here`) and the orders meet at two locks, on folders that
are there anyway, so that a full disk does not matter: every order holds ``records`` from its last
look at the stop until its command is gone, and the stop holds ``output`` while it is at work.

Per order there are two files under the runner's own folder, which only root can read: a record
(until MVD has the result) and the output (30 days, at most 64 MiB of it, 1 GiB of all together).
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import selectors
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from mvd_agent.runner import Refused
from mvd_agent.runner.folders import Place
from mvd_agent.runner.gate import Command
from mvd_agent.runner.policy import MAX_AT_ONCE

SYSTEMD_RUN = "/usr/bin/systemd-run"
SYSTEMCTL = "/usr/bin/systemctl"
SLICE = "mvd-orders.slice"
STOPPED = "stopped"  # this file in the runner's folder: a stop on the machine itself
KEEP_OUTPUT = 64 * 1024 * 1024
SEND_OUTPUT = 256 * 1024
KEEP_SECONDS = 30 * 24 * 3600
LOOK_EVERY = 0.2
STOP_AGAIN = 5.0
DRAIN = 2.0  # after the command ended, for the last of its output
STOP_ALL = 30.0  # systemd kills after ten seconds what does not end by itself
GIVE_UP = 60.0  # after a stop or the time limit, when systemd does not end it
KEEP_TOTAL = 1024 * 1024 * 1024
ENVIRONMENT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}


def unit(number: int) -> str:
    return f"mvd-order-{number}.service"


def _systemctl_stop(program: str, *what: str, timeout: float) -> bool:
    """Whether systemd says that it is gone (or takes the job, with ``--no-block``)."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        done = subprocess.run(  # noqa: S603 (a fixed program and units with a fixed kind of name)
            [program, "stop", "--no-ask-password", *what],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=ENVIRONMENT,
            timeout=timeout,
            check=False,
        )
        return done.returncode in (0, 5)  # 5: there is no such unit (any more)
    return False


@contextlib.contextmanager
def _opened(folder: Path) -> Iterator[int]:
    """A folder to lock: a real one, that nobody else can put something in."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        found = os.fstat(fd)
        if found.st_uid != os.geteuid() or stat.S_IMODE(found.st_mode) & 0o022:
            raise PermissionError(folder)
        yield fd
    finally:
        os.close(fd)


def _locks(fd: int, how: int) -> bool:
    """Whether the lock could be had at once."""
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def stop_here(state: Path) -> bool:
    """Stop every command on this machine through systemd, also when the runner is not there.
    True when none is left, and none is on its way to systemd either."""
    ends = time.monotonic() + STOP_ALL

    def stop_every() -> bool:
        return _systemctl_stop(SYSTEMCTL, SLICE, timeout=max(1.0, ends - time.monotonic()))

    try:
        with _opened(state / "output") as stopping, _opened(state / "records") as orders:
            while not _locks(stopping, fcntl.LOCK_EX):  # an order that looks, or another stop
                if time.monotonic() >= ends:
                    stop_every()
                    return False
                time.sleep(0.01)
            while True:
                stop_every()
                if _locks(orders, fcntl.LOCK_EX):
                    # Nothing can start now. Once more, for a runner that ended just after it
                    # handed a command to systemd.
                    return stop_every()
                if time.monotonic() >= ends:
                    return False
                time.sleep(LOOK_EVERY)  # one is being started: again, once systemd has it
    except FileNotFoundError:  # no runner ever started here
        return stop_every()
    except OSError:
        stop_every()
        return False


@dataclass
class _Running:
    stop: threading.Event = field(default_factory=threading.Event)
    whose: tuple[str, str] | None = None  # the account and the agent


def _whose(command: Command) -> tuple[str, str] | None:
    return None if command.agent is None else (command.account, command.agent)


class Work:
    """The commands of one machine: running, and done but not yet known to MVD."""

    def __init__(
        self,
        folder: Path,
        *,
        systemd_run: str = SYSTEMD_RUN,
        systemctl: str = SYSTEMCTL,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._stopped = folder / STOPPED
        self._records = folder / "records"
        self._outputs = folder / "output"
        self._systemd_run = systemd_run
        self._systemctl = systemctl
        self._now = now
        self._changed = threading.Condition()
        self._running: dict[int, _Running] = {}
        self._unsaved: dict[int, dict[str, Any]] = {}  # results the disk did not take yet
        self._gone: set[int] = set()  # MVD has the result, and its record could not be removed

    def begin(self) -> None:
        """Make the folders. A command of before a restart cannot be followed any more: it is
        stopped and told as failed, never silently left running."""
        for path in (self._records, self._outputs):
            path.mkdir(mode=0o700, exist_ok=True)
        for path in self._records.glob("*.tmp"):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        for record in self._all():
            if record["status"] == "running":
                gone = self._halt(record["number"], wait=True)
                code = "runner_restarted" if gone else "still_running"
                self._keep({**record, "status": "failed", "code": code})
        with contextlib.suppress(OSError):
            self.forget()

    # -- running --------------------------------------------------------------------------

    def full(self) -> bool:
        with self._changed:
            return len(self._running) >= MAX_AT_ONCE

    def known(self, number: int) -> bool:
        """Whether this order runs, or has a result that MVD does not have yet."""
        with self._changed:
            return (
                number in self._running
                or number in self._unsaved
                or os.path.lexists(self._records / f"{number}.json")
            )

    def busy(self, command: Command) -> bool:
        """Whether this agent has as many commands running as the policy lets it."""
        if command.at_once is None:
            return False
        whose = _whose(command)
        with self._changed:
            return sum(r.whose == whose for r in self._running.values()) >= command.at_once

    def refuse(self, number: int, code: str) -> bool:
        """Keep that an order was refused after its number was taken: it will not come again, so
        MVD has to hear it even when the courier fails now. False when it could not be kept."""
        with self._changed:
            try:
                self._write({"number": number, "status": "refused", "code": code})
            except OSError:
                return False
            self._changed.notify_all()
        return True

    def start(self, command: Command, place: Place | None = None) -> None:
        """Start the command; its record is on disk before anything runs."""
        try:
            account = pwd.getpwnam(command.account)
        except KeyError:
            raise Refused("account_unknown") from None
        try:
            self._write({"number": command.number, "status": "running", "at": int(self._now())})
        except OSError:
            raise Refused("record_failed") from None
        running = _Running(whose=_whose(command))
        with self._changed:
            self._running[command.number] = running
        follow = threading.Thread(
            target=self._follow, args=(command, account, running, place), daemon=True
        )
        try:
            follow.start()
        except RuntimeError:  # no more threads: nothing ran, and the place comes free
            with self._changed:
                del self._running[command.number]
            raise Refused("runner_failed") from None

    def argv(
        self, command: Command, account: pwd.struct_passwd, place: Place | None = None
    ) -> list[str]:
        """The call that makes the unit. Nothing in the command is expanded or read by a shell."""
        limits = [
            f"RuntimeMaxSec={command.seconds + 30}",  # the runner's own clock comes first
            "TimeoutStopSec=10",
            f"MemoryMax={command.memory_percent}%",
            "TasksMax=1024",
            "UMask=0077",
        ]
        if account.pw_uid != 0:
            limits.append("NoNewPrivileges=yes")
        start = account.pw_dir if command.own_account else "/"
        environment = {"LC_ALL": "C.UTF-8"}
        if place is not None:
            start = place.home
            limits += place.properties()
            environment |= place.environment()
        return [
            self._systemd_run,
            "--quiet",
            "--wait",
            "--pipe",
            "--collect",
            "--service-type=exec",
            "--expand-environment=no",
            f"--unit={unit(command.number)}",
            f"--slice={SLICE}",
            f"--uid={command.account}",
            f"--working-directory={start}",
            # Otherwise systemd names the unit after the command, for all to read in its log.
            f"--description=MVD order {command.number}",
            *(f"--setenv={name}={value}" for name, value in environment.items()),
            *(f"--property={limit}" for limit in limits),
            "--",
            *command.argv,
        ]

    def _follow(
        self,
        command: Command,
        account: pwd.struct_passwd,
        running: _Running,
        place: Place | None,
    ) -> None:
        result: dict[str, Any] = {"status": "failed", "code": "runner_failed"}
        try:
            result = self._run(command, account, running, place)
        except OSError:
            self._halt(command.number)
        finally:
            with self._changed:
                self._keep({"number": command.number, "at": int(self._now()), **result})
                del self._running[command.number]
                self._changed.notify_all()
            with contextlib.suppress(OSError):
                self.forget()

    def _run(
        self,
        command: Command,
        account: pwd.struct_passwd,
        running: _Running,
        place: Place | None,
    ) -> dict[str, Any]:
        """Run it, unless a stop on the machine came first. That stop waits for the lock."""
        with _opened(self._records) as orders, _opened(self._outputs) as stopping:
            fcntl.flock(orders, fcntl.LOCK_SH)
            if self._stopped_here(stopping):
                return {"status": "refused", "code": "stopped_here"}
            return self._carry_out(command, account, running, place, stopping)

    def _stopped_here(self, stopping: int) -> bool:
        """Whether this machine is stopped, or a stop is at work that could not be written."""
        if os.path.lexists(self._stopped) or not _locks(stopping, fcntl.LOCK_SH):
            return True
        fcntl.flock(stopping, fcntl.LOCK_UN)
        return False

    def _carry_out(
        self,
        command: Command,
        account: pwd.struct_passwd,
        running: _Running,
        place: Place | None,
        stopping: int,
    ) -> dict[str, Any]:
        ends = time.monotonic() + command.seconds
        why: str | None = None
        code: str | None = None
        began = 0.0  # the stopping
        halted = gone = float("-inf")
        with (
            self._open_output(command.number) as kept,
            subprocess.Popen(  # noqa: S603 (a fixed program; the command passed every check)
                self.argv(command, account, place),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=ENVIRONMENT,
                cwd="/",
            ) as process,
            selectors.DefaultSelector() as ready,
        ):
            assert process.stdout is not None  # noqa: S101 (asked for just above)
            ready.register(process.stdout, selectors.EVENT_READ)
            output = _Output(kept)
            talking = True
            try:
                while talking or process.poll() is None:
                    # Over: whatever still writes was started elsewhere, and the result stands.
                    if process.poll() is not None:
                        gone = time.monotonic() if gone < 0 else gone
                        if time.monotonic() - gone >= DRAIN:
                            break
                    if not talking:
                        time.sleep(LOOK_EVERY)
                    elif ready.select(LOOK_EVERY):
                        data = os.read(process.stdout.fileno(), 64 * 1024)
                        talking = bool(data)
                        output.add(data)
                    if process.poll() is not None:
                        continue
                    if why is None and (running.stop.is_set() or self._stopped_here(stopping)):
                        why, began = "stopped", time.monotonic()
                    elif why is None and time.monotonic() >= ends:
                        why, began = "timeout", time.monotonic()
                    # Again until it is gone: the first may come before the unit is there.
                    if why is not None and time.monotonic() - halted >= STOP_AGAIN:
                        halted = time.monotonic()
                        self._halt(command.number)
                    if why is not None and time.monotonic() - began >= GIVE_UP:
                        # The unit's own time limit is what is left. The place comes free, and MVD
                        # hears that the command may still be there.
                        code = "still_running"
                        process.kill()
            except OSError:
                # Leaving this block waits for the command, so it has to end first.
                self._halt(command.number)
                process.kill()
                raise
        # ``mvd-agent-runner stop`` stops the units itself, and systemd calls such an end a success.
        if why is None and self._stopped_here(stopping):
            why = "stopped"
        exit_code = process.returncode
        return {
            "status": why or "done",
            "code": code,
            "exit_code": exit_code if why is None else None,
            "output_size": output.size,
            "output_digest": output.digest.hexdigest(),
        }

    def _halt(self, number: int, *, wait: bool = False) -> bool:
        """Ask systemd to stop the unit; with ``wait`` the answer says whether it is gone."""
        how = [] if wait else ["--no-block"]
        return _systemctl_stop(self._systemctl, *how, unit(number), timeout=20)

    def stop(self, numbers: list[int] | None = None) -> None:
        """Stop these commands, or all of them."""
        with self._changed:
            for number, running in self._running.items():
                if numbers is None or number in numbers:
                    running.stop.set()

    # -- the results ----------------------------------------------------------------------

    def results(self, wait: float = 0.0) -> list[dict[str, Any]]:
        """The oldest result MVD does not have yet, with the end of its output; waits for one."""
        ends = time.monotonic() + wait
        with self._changed:
            while not (done := [r for r in self._all() if r["status"] != "running"]):
                left = ends - time.monotonic()
                if left <= 0:
                    return []
                self._changed.wait(left)
        record = done[0]
        kept = 0
        tail = b""
        with contextlib.suppress(OSError), open(self._outputs / str(record["number"]), "rb") as f:
            kept = os.fstat(f.fileno()).st_size
            f.seek(max(0, kept - SEND_OUTPUT))
            tail = f.read(SEND_OUTPUT)
        # Nobody counted when the runner itself stopped: then it is what was kept.
        size = record.get("output_size", kept)
        return [
            {
                "number": record["number"],
                "status": record["status"],
                "code": record.get("code"),
                "exit_code": record.get("exit_code"),
                "output": base64.b64encode(tail).decode("ascii"),
                "truncated": size > len(tail),
                "output_size": size,
                "output_digest": record.get("output_digest"),
            }
        ]

    def delivered(self, number: int) -> None:
        """MVD has the result: only the output stays."""
        with self._changed:
            if number not in self._running:
                self._unsaved.pop(number, None)
                self._drop(number)

    def _drop(self, number: int) -> None:
        """Remove a record. One that stays, on a disk that became read-only, is not told again:
        it would hold up every later result."""
        try:
            (self._records / f"{number}.json").unlink(missing_ok=True)
        except OSError:
            self._gone.add(number)
        else:
            self._gone.discard(number)

    def save(self) -> None:
        """Try again what the disk did not take: results to write, and records to remove."""
        with self._changed:
            for number in list(self._gone):
                self._drop(number)
            for record in list(self._unsaved.values()):
                self._keep(record)

    def _keep(self, record: dict[str, Any]) -> None:
        """Write a result, or hold it in memory while that fails (a full disk): MVD gets it from
        there, and :meth:`save` tries again."""
        with self._changed:
            try:
                self._write(record)
            except OSError:
                self._unsaved[record["number"]] = record
            else:
                self._unsaved.pop(record["number"], None)

    def forget(self) -> None:
        """Remove outputs, and results nobody fetched, of over 30 days ago; and the oldest
        outputs when all of them together take too much of the disk."""
        old = self._now() - KEEP_SECONDS
        for folder in (self._records, self._outputs):
            for path in folder.iterdir():
                with contextlib.suppress(OSError):
                    if path.stat().st_mtime < old:
                        path.unlink()
        with self._changed:
            busy = {str(number) for number in self._running}
            busy |= {path.stem for path in self._records.glob("*.json")}  # MVD has yet to get it
        kept = []
        for path in self._outputs.iterdir():
            with contextlib.suppress(OSError):
                kept.append((path.stat().st_mtime, path.stat().st_size, path))
        total = sum(size for _, size, _ in kept)
        for _, size, path in sorted(kept):
            if total <= KEEP_TOTAL:
                break
            if path.name not in busy:
                path.unlink(missing_ok=True)
                total -= size

    def _all(self) -> list[dict[str, Any]]:
        found = {}
        for path in self._records.glob("*.json"):
            with contextlib.suppress(OSError, ValueError):
                record = json.loads(path.read_text(encoding="utf-8"))
                found[int(record["number"])] = record
        found |= self._unsaved  # the disk still says that these run
        return [found[number] for number in sorted(found) if number not in self._gone]

    def _write(self, record: dict[str, Any]) -> None:
        path = self._records / f"{record['number']}.json"
        fd, name = tempfile.mkstemp(suffix=".tmp", dir=self._records)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(record, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise

    def _open_output(self, number: int) -> IO[bytes]:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        return os.fdopen(os.open(self._outputs / str(number), flags, 0o600), "wb", buffering=0)


class _Output:
    """Counts and digests all of the output and keeps it up to a limit."""

    def __init__(self, file: IO[bytes]) -> None:
        self._file = file
        self.size = 0
        self.digest = hashlib.sha256()

    def add(self, data: bytes) -> None:
        self.size += len(data)
        self.digest.update(data)
        room = KEEP_OUTPUT - (self.size - len(data))
        if room > 0:
            with contextlib.suppress(OSError):  # a full disk does not end the command
                self._file.write(data[:room])
