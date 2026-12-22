"""``mvd-agent orders``: carries orders from MVD to the runner and results back (ADR 0016).

Two loops that wait instead of asking over and over: one at MVD for the next order (about 25
seconds), one at the runner for the next result (20 seconds). The courier decides nothing. The
order is signed by MVD and checked by the runner; a courier that was broken into can hold orders
back or lie about results, not make or change an order.
"""

from __future__ import annotations

import base64
import json
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mvd_agent.client import AgentError, call, read_token
from mvd_agent.logs import DEFAULT_OUT, ORDERS_NAME
from mvd_agent.messages import text

RUNNER_SOCKET = Path("/run/mvd-agent-runner/socket")
MAX_ANSWER = 1024 * 1024
RESULT_WAIT = 20
FULL_WAIT = 5  # a place may come free sooner than MVD lets go
MAX_PAUSE = 60.0
TELL_AGAIN = 600.0
ORDERS_FILE = DEFAULT_OUT.with_name(ORDERS_NAME)
COMPARE_EVERY = 24 * 3600.0
COMPARE_AGAIN = 600.0  # after a failure
MAX_ORDERS_FILE = 256 * 1024
MAX_ORDERS_AGE = 3600  # mvd-agent-logs writes it every five minutes


class RunnerAway(Exception):
    """The runner does not answer (not installed, or restarting)."""


def ask(path: Path, question: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    """One question to the runner."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(path))
            connection.sendall(json.dumps(question).encode("utf-8") + b"\n")
            line = bytearray()
            while not line.endswith(b"\n"):
                data = connection.recv(64 * 1024)
                if not data or len(line) > MAX_ANSWER:
                    raise RunnerAway
                line += data
        found = json.loads(line)
    except (OSError, ValueError):
        raise RunnerAway from None
    if not isinstance(found, dict):
        raise RunnerAway
    return found


def number_of(message: dict[str, Any]) -> int:
    """The number in an order, only to name it to MVD; the runner reads its own."""
    payload = str(message["payload"])
    body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return int(body["number"])


def read_ran(path: Path) -> dict[str, Any] | None:
    """What ``mvd-agent-logs`` found in the journal; None when it is not there or old."""
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_ORDERS_FILE + 1)
        found = json.loads(raw) if len(raw) <= MAX_ORDERS_FILE else None
        if not isinstance(found, dict) or not 0 <= time.time() - found["until"] <= MAX_ORDERS_AGE:
            return None
        return {name: found[name] for name in ("since", "until", "numbers")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Courier:
    def __init__(
        self, base: str, token_file: Path, runner: Path = RUNNER_SOCKET, ran: Path = ORDERS_FILE
    ) -> None:
        self._base = base
        self._token_file = token_file
        self._runner = runner
        self._told: object = ...  # what MVD knows of this machine's policy; nothing yet
        self._told_at = 0.0
        self._ran = ran
        self._compare_at = 0.0
        self._compare_said = False

    def _mvd(self, path: str, body: Any = None) -> Any:
        # The token is read again each time, so a renewed one counts at once.
        return call(
            self._base,
            "POST",
            f"/api/system/agent/{path}",
            {} if body is None else body,
            token=read_token(self._token_file),
        )

    def tell_access(self) -> None:
        """What this machine allows, when MVD does not know it yet."""
        found = ask(self._runner, {"do": "describe"})
        # A policy that does not load allows nothing: the same as no runner.
        access = None if "refused" in found else found
        # Now and then also unchanged: MVD may have been put back from a backup.
        if access != self._told or time.monotonic() - self._told_at > TELL_AGAIN:
            self._mvd("access", {"access": access})
            self._told, self._told_at = access, time.monotonic()

    def fetch(self) -> None:
        """Wait at MVD for one order and hand it to the runner."""
        self.compare()
        self.tell_access()  # also: no order is fetched while the runner is away
        # Stops always come through; an order only when there is room for it.
        full = ask(self._runner, {"do": "full"}).get("full") is True
        answer = self._mvd(f"orders/claim?full=true&wait={FULL_WAIT}" if full else "orders/claim")
        if answer["stop"]:
            ask(self._runner, {"do": "stop", "numbers": answer["stop"]})
        message = answer["order"]
        if message is None:
            return
        number = number_of(message)
        # When the runner goes away here, MVD offers the order again.
        found = ask(self._runner, {"do": "order", "message": message})
        if "taken" in found:
            self._mvd(f"orders/{number}/taken")
        else:
            code = str(found.get("refused"))
            self._mvd(f"orders/{number}/result", {"status": "refused", "code": code})

    def compare(self) -> None:
        """Once a day: the numbers of the orders that ran, as the journal of this machine has
        them, for MVD to compare with its log. A failure never holds up an order."""
        if time.monotonic() < self._compare_at:
            return
        self._compare_at = time.monotonic() + COMPARE_AGAIN
        try:
            found = read_ran(self._ran)
            if found is not None:
                # With the clock of this machine, as MVD may read the time differently.
                self._mvd("journal", {**found, "now": int(time.time())})
                self._compare_at = time.monotonic() + COMPARE_EVERY
                self._compare_said = False
                return
            problem = text("orders.journal_missing", path=self._ran)
        except AgentError as exc:
            problem = str(exc)
            if exc.params.get("status") == 404:  # an MVD that does not know this yet
                self._compare_at = time.monotonic() + COMPARE_EVERY
        if not self._compare_said:
            print(f"mvd-agent: {problem}", file=sys.stderr, flush=True)
            self._compare_said = True

    def deliver(self) -> None:
        """Wait at the runner for a result and bring it to MVD."""
        found = ask(self._runner, {"do": "results", "wait": RESULT_WAIT}, timeout=RESULT_WAIT + 15)
        for result in found.get("results", []):
            number = int(result.pop("number"))
            try:
                self._mvd(f"orders/{number}/result", result)
            except AgentError as exc:
                if exc.params.get("status") not in (400, 409):
                    raise
                # MVD does not know this order (any more); it never will.
                print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)
            ask(self._runner, {"do": "delivered", "number": number})

    def run(self) -> None:
        threading.Thread(target=_forever, args=(self.deliver,), daemon=True).start()
        _forever(self.fetch)


def _forever(step: Callable[[], None], sleep: Callable[[float], None] = time.sleep) -> None:
    """Again and again; after a failure with a growing pause, told once per kind of failure."""
    pause, said = 1.0, ""
    while True:
        try:
            step()
            pause, said = 1.0, ""
            continue
        except RunnerAway:
            problem = text("orders.runner_away")
        except AgentError as exc:
            problem = str(exc)
        except Exception as exc:  # noqa: BLE001 (neither loop may end while the other goes on)
            print(f"mvd-agent: {type(exc).__name__}", file=sys.stderr, flush=True)
            problem = text("orders.shape")
        if problem != said:
            print(f"mvd-agent: {problem}", file=sys.stderr, flush=True)
            said = problem
        sleep(pause)
        pause = min(pause * 2, MAX_PAUSE)
