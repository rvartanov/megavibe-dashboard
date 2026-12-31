"""``mvd-agent-runner``: the root program that takes orders over a local socket (ADR 0016).

    mvd-agent-runner init                      once, at installation
    mvd-agent-runner check                    does this machine's policy and every action load
    mvd-agent-runner serve --machine NAME --agent USER   (a systemd service with its socket)
    mvd-agent-runner stop | start-again       stop every order here, without MVD

It has no network. Only the user of ``mvd-agent`` (and root) may talk to the socket, and what it
says is not trusted: an order counts by MVD's signature. One question per connection, one line
of JSON each way::

    {"do": "describe"}                  -> {"policy": ..., "roles": ..., "actions": [...]}
    {"do": "order", "message": {...}}   -> {"taken": 1797944400000}
    {"do": "full"}                      -> {"full": false}
    {"do": "stop", "numbers": [...]}    -> {}
    {"do": "results", "wait": 20}       -> {"results": [...]}
    {"do": "delivered", "number": ...}  -> {}

or ``{"refused": "<code>"}``. An order that is refused once its number is used up counts as taken;
its result then says why.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pwd
import socket
import struct
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mvd_agent.messages import text
from mvd_agent.runner import Refused, actions, orders, policy, trusted
from mvd_agent.runner.accounts import Accounts
from mvd_agent.runner.folders import Folders
from mvd_agent.runner.gate import FOLDER, NUMBERS, Gate
from mvd_agent.runner.work import STOPPED, Work, stop_here

STATE = NUMBERS.parent
MAX_LINE = 256 * 1024
MAX_WAIT = 20.0
MAX_TALKING = 16
ASK_SECONDS = 10.0
MAX_LISTED = 200
FORGET_EVERY = 3600
LISTEN_FD = 3  # the first socket systemd hands over


def describe(folder: Path = FOLDER, owner: int = trusted.ROOT) -> dict[str, Any]:
    """What MVD may know: the policy without the account names, and the actions that load."""
    allowed = policy.load(folder / "policy.toml", owner)
    listed = []
    for path in _action_files(folder)[:MAX_LISTED]:
        with contextlib.suppress(Refused):
            action = actions.load(folder / "actions.d", path.stem, owner)
            listed.append(
                {
                    "name": path.stem,
                    "digest": action.digest,
                    "right": action.right,
                    "seconds": action.seconds,
                    "parameters": {
                        name: {"values": list(p.values)}
                        if p.values
                        else {
                            "characters": "".join(sorted(p.characters)),
                            "max_length": p.max_length,
                        }
                        for name, p in action.parameters.items()
                    },
                }
            )
    return {
        "policy": allowed.digest,
        "roles": {
            name: {"allow": sorted(role.allow), "max_minutes": role.max_minutes}
            | ({} if role.at_once is None else {"at_once": role.at_once})
            for name, role in allowed.roles.items()
        },
        "actions": listed,
    }


def _action_files(folder: Path) -> list[Path]:
    try:
        return sorted((folder / "actions.d").glob("*.toml"))
    except OSError:
        return []


class Runner:
    """What each question does; the socket is :func:`serve`'s."""

    def __init__(
        self,
        gate: Gate,
        work: Work,
        state: Path = STATE,
        accounts: Accounts | None = None,
        folders: Folders | None = None,
    ) -> None:
        self._gate = gate
        self._work = work
        self._state = state
        self._accounts = accounts or Accounts(state)
        self._folders = folders or Folders(state)
        self._one = threading.Lock()

    def stopped(self) -> bool:
        return os.path.lexists(self._state / STOPPED)

    def answer(self, question: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._answer(question)
        except Refused as refused:
            return {"refused": refused.code}

    def _answer(self, question: dict[str, Any]) -> dict[str, Any]:
        match question.get("do"):
            case "describe":
                return describe(self._gate.folder, self._gate.owner)
            case "order":
                return {"taken": self._order(question.get("message"))}
            case "full":  # whether to fetch another order at all
                return {"full": self._work.full()}
            case "stop":
                numbers = question.get("numbers")
                if not isinstance(numbers, list):
                    raise Refused("question_malformed")
                self._work.stop([n for n in numbers if isinstance(n, int)])
                return {}
            case "results":
                wait = question.get("wait", 0)
                if isinstance(wait, bool) or not isinstance(wait, int | float) or not wait >= 0:
                    raise Refused("question_malformed")
                return {"results": self._work.results(min(wait, MAX_WAIT))}
            case "delivered":
                number = question.get("number")
                if isinstance(number, bool) or not isinstance(number, int):
                    raise Refused("question_malformed")
                self._work.delivered(number)
                return {}
        raise Refused("question_unknown")

    def _order(self, message: object) -> int:
        raw = json.dumps(message).encode("utf-8")
        with self._one:  # so that there still is room when the command starts
            # First: MVD offers an order again when it did not hear that it arrived. Any other
            # refusal would become its result, while it runs or has one.
            if self._work.known(self._gate.verified(raw).number):
                raise Refused("order_repeated")
            if self.stopped():
                raise Refused("stopped_here")
            if self._work.full():
                raise Refused("busy")
            try:
                command = self._gate.decide(raw)
            except Refused as refused:
                number = refused.number
                if number is not None and self._work.refuse(number, refused.code):
                    return number  # taken: its result says why it did not run
                raise
            try:
                if command.own_account:
                    self._accounts.ensure(command.account)
                if self._work.busy(command):
                    raise Refused("agent_busy")
                place = None
                if command.agent is not None:
                    place = self._folders.ensure(pwd.getpwnam(command.account), command.agent)
                self._work.start(command, place)
            except Refused as refused:
                if self._work.refuse(command.number, refused.code):
                    return command.number
                raise
        # A stop on this machine between the check and the start.
        if self.stopped():
            self._work.stop()
        return command.number

    def watch(self) -> None:
        """Forever: a stop on this machine reaches what runs, a result the disk did not take is
        written after all, and old output goes."""
        forgotten = time.monotonic()
        while True:
            time.sleep(1)
            if self.stopped():
                self._work.stop()
            self._work.save()
            if time.monotonic() - forgotten >= FORGET_EVERY:
                forgotten = time.monotonic()
                with contextlib.suppress(OSError):
                    self._work.forget()


def _peer(connection: socket.socket) -> int:
    """The user at the other end, as the kernel knows it."""
    size = struct.calcsize("3i")
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
    _, uid, _ = struct.unpack("3i", raw)
    return int(uid)


def talk(connection: socket.socket, runner: Runner, users: frozenset[int]) -> None:
    """One question and its answer."""
    with connection, contextlib.suppress(OSError):
        if _peer(connection) not in users:
            return
        ends = time.monotonic() + ASK_SECONDS
        line = bytearray()
        while not line.endswith(b"\n"):
            connection.settimeout(max(0.01, ends - time.monotonic()))
            data = connection.recv(64 * 1024)
            if not data or len(line) + len(data) > MAX_LINE:
                return
            line += data
        try:
            question = json.loads(line)
        except (ValueError, RecursionError):
            question = None
        found = (
            runner.answer(question)
            if isinstance(question, dict)
            else {"refused": "question_malformed"}
        )
        connection.settimeout(ASK_SECONDS)
        connection.sendall(json.dumps(found).encode("utf-8") + b"\n")


def serve(listener: socket.socket, runner: Runner, users: frozenset[int]) -> None:
    places = threading.BoundedSemaphore(MAX_TALKING)

    def one(connection: socket.socket) -> None:
        try:
            talk(connection, runner, users)
        finally:
            places.release()

    while True:
        places.acquire()
        try:
            connection, _ = listener.accept()
        except OSError:
            places.release()
            if listener.fileno() < 0:
                return  # closed (a test)
            time.sleep(0.1)
            continue
        threading.Thread(target=one, args=(connection,), daemon=True).start()


# -- the command line -------------------------------------------------------------------------


def _init(args: argparse.Namespace) -> int:
    args.state.mkdir(mode=0o700, exist_ok=True)
    orders.Numbers(args.state / NUMBERS.name).create()
    print(text("runner.init.done", path=args.state))
    return 0


def _check(args: argparse.Namespace) -> int:
    """Everything that would be refused later, by name, so it is found before it is needed."""
    bad = 0
    folder: Path = args.folder

    def look(name: str, load: Any) -> None:
        nonlocal bad
        try:
            load()
            print(text("runner.check.ok", name=name))
        except Refused as refused:
            bad += 1
            print(text("runner.check.bad", name=name, code=refused.code))

    look("order-key.pub", lambda: orders.load_key(folder / "order-key.pub"))
    look("policy.toml", lambda: policy.load(folder / "policy.toml"))
    for path in _action_files(folder):
        look(
            f"actions.d/{path.name}",
            lambda name=path.stem: actions.load(folder / "actions.d", name),
        )
    return 1 if bad else 0


def _serve(args: argparse.Namespace) -> int:
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        print(text("runner.socket"), file=sys.stderr)
        return 1
    try:
        agent = pwd.getpwnam(args.agent).pw_uid
    except KeyError:
        print(text("runner.agent", user=args.agent), file=sys.stderr)
        return 1
    work = Work(args.state)
    work.begin()
    runner = Runner(
        Gate(args.machine, folder=args.folder, numbers=args.state / NUMBERS.name), work, args.state
    )
    threading.Thread(target=runner.watch, daemon=True).start()
    serve(socket.socket(fileno=LISTEN_FD), runner, frozenset({0, agent}))
    return 0


def _stop(args: argparse.Namespace) -> int:
    failed = None
    try:
        (args.state / STOPPED).touch(mode=0o600)
    except OSError as exc:  # a full disk: what runs has to end all the same
        if not os.path.lexists(args.state / STOPPED):  # it can be stopped already
            failed = type(exc).__name__
    ended = stop_here(args.state)
    if failed is None and ended:
        print(text("runner.stop.done"))
        return 0
    if failed is None:
        print(text("runner.stop.closed"), file=sys.stderr)
    else:
        print(text("runner.stop.open", kind=failed), file=sys.stderr)
    print(text("runner.stop.ended" if ended else "runner.stop.left"), file=sys.stderr)
    return 1


def _start_again(args: argparse.Namespace) -> int:
    (args.state / STOPPED).unlink(missing_ok=True)
    print(text("runner.start.done"))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent-runner", description=text("runner.help"))
    parser.add_argument("--folder", type=Path, default=FOLDER, help=text("runner.folder.help"))
    parser.add_argument("--state", type=Path, default=STATE, help=text("runner.state.help"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name, run in (
        ("init", _init),
        ("check", _check),
        ("serve", _serve),
        ("stop", _stop),
        ("start-again", _start_again),
    ):
        command = sub.add_parser(name, help=text(f"runner.{name}.help"))
        command.set_defaults(run=run)
        if name == "serve":
            command.add_argument("--machine", required=True, help=text("cli.machine.help"))
            command.add_argument("--agent", default="mvd-agent", help=text("runner.agent.help"))
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except Refused as refused:
        print(text("runner.refused", code=refused.code), file=sys.stderr)
    except OSError as exc:
        print(text("runner.failed", kind=type(exc).__name__), file=sys.stderr)
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
