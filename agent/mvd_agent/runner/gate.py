"""From a message to a command: every check an order has to pass (ADR 0016 decision 3)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mvd_agent.runner import Refused, actions, orders, policy, trusted

FOLDER = Path("/etc/mvd-agent")
NUMBERS = Path("/var/lib/mvd-agent-runner/last-number")
SHELL = ("/bin/bash", "--noprofile", "--norc", "-c", "--")  # what follows is never an option


@dataclass(frozen=True)
class Command:
    """What to run: no shell, a fixed environment, one account, a time limit."""

    number: int
    role: str
    action: str
    argv: tuple[str, ...]
    account: str
    seconds: int
    own_account: bool = False  # the role's own: the runner makes it, and it starts at home
    agent: str | None = None  # whose folder it runs in, where every agent of the role has one
    at_once: int | None = None
    memory_percent: int = policy.MEMORY_PERCENT


@dataclass(frozen=True)
class Gate:
    """The checks of one machine. Its files are read again for every order, so a change on the
    machine counts at once."""

    machine: str
    folder: Path = FOLDER
    numbers: Path = NUMBERS
    owner: int = trusted.ROOT
    now: Callable[[], float] = time.time

    def verified(self, message: bytes) -> orders.Order:
        """An order that MVD signed for this machine; it may be an old one."""
        order = orders.open_order(
            message, orders.load_key(self.folder / "order-key.pub", self.owner)
        )
        if order.machine != self.machine:
            raise Refused("other_machine")
        return order

    def decide(self, message: bytes) -> Command:
        """The command of an order, or :class:`Refused`.

        The number is taken as soon as the order is known to come from MVD and to be for this
        machine now. So an order gets one chance: one that is refused further on, for its policy
        or its parameters, is not looked at again.
        """
        order = self.verified(message)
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

        call = order.call
        if isinstance(call, orders.Line):
            return self._line(order, call, role)
        action = actions.load(self.folder / "actions.d", call.name, self.owner)
        if call.digest != action.digest:
            raise Refused("action_changed")
        if order.right != action.right:
            raise Refused("right_differs")
        own = action.account == actions.ROLE_ACCOUNT
        return Command(
            number=order.number,
            role=order.role,
            action=call.name,
            argv=action.command(call.parameters),
            account=role.account if own else action.account,
            seconds=action.seconds,
            own_account=own,
        )

    def _line(self, order: orders.Order, line: orders.Line, role: policy.RolePolicy) -> Command:
        """Any command, only within a session that is no longer than this machine allows."""
        if order.right not in policy.SESSION_RIGHTS:
            raise Refused("right_differs")
        if not 0 < line.ends_at - line.opened_at <= role.max_minutes * 60:
            raise Refused("session_too_long")
        if line.opened_at > order.signed_at:
            raise Refused("order_malformed")
        left = int(line.ends_at - self.now())
        if left < 1:
            raise Refused("session_over")
        root = order.right == "root"
        own_folder = role.at_once is not None and not root
        if own_folder != (line.agent is not None):
            raise Refused("agent_differs")  # MVD and this machine do not agree on the folders
        return Command(
            number=order.number,
            role=order.role,
            action=line.session,
            argv=(*SHELL, line.command),
            account="root" if root else role.account,
            seconds=min(line.seconds, left),
            own_account=not root,
            agent=line.agent,
            at_once=role.at_once if own_folder else None,
            memory_percent=policy.MEMORY_PERCENT if root else role.memory_percent,
        )
