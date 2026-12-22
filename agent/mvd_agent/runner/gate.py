"""From a message to a command: every check an order has to pass (ADR 0016 decision 3)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mvd_agent.runner import Refused, actions, orders, policy, trusted

FOLDER = Path("/etc/mvd-agent")
NUMBERS = Path("/var/lib/mvd-agent-runner/last-number")


@dataclass(frozen=True)
class Command:
    """What to run: no shell, a fixed environment, one account, a time limit."""

    number: int
    role: str
    action: str
    argv: tuple[str, ...]
    account: str
    seconds: int


@dataclass(frozen=True)
class Gate:
    """The checks of one machine. Its files are read again for every order, so a change on the
    machine counts at once."""

    machine: str
    folder: Path = FOLDER
    numbers: Path = NUMBERS
    owner: int = trusted.ROOT
    now: Callable[[], float] = time.time

    def decide(self, message: bytes) -> Command:
        """The command of an order, or :class:`Refused`.

        The number is taken as soon as the order is known to come from MVD and to be for this
        machine now. So an order gets one chance: one that is refused further on, for its policy
        or its parameters, is not looked at again.
        """
        key = orders.load_key(self.folder / "order-key.pub", self.owner)
        order = orders.open_order(message, key)
        if order.machine != self.machine:
            raise Refused("other_machine")
        orders.check_fresh(order, self.now())
        orders.Numbers(self.numbers, self.owner).take(order.number)
        try:
            return self._command(order)
        except Refused as refused:
            refused.number = order.number  # used up: whoever asked has to hear of it
            raise

    def _command(self, order: orders.Order) -> Command:
        allowed = policy.load(self.folder / "policy.toml", self.owner)
        if order.policy != allowed.digest:
            raise Refused("policy_changed")
        role = allowed.role(order.role, order.right)

        call = order.action
        action = actions.load(self.folder / "actions.d", call.name, self.owner)
        if call.digest != action.digest:
            raise Refused("action_changed")
        if order.right != action.right:
            raise Refused("right_differs")
        return Command(
            number=order.number,
            role=order.role,
            action=call.name,
            argv=action.command(call.parameters),
            account=role.account if action.account == actions.ROLE_ACCOUNT else action.account,
            seconds=action.seconds,
        )
