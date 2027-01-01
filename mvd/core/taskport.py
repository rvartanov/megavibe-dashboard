"""The port between the one task list and the domains whose work shows up in it (ADR 0015
decisions 12 and 13): a task given in a conversation and an entry of the ``waiting`` register.

The tasks domain implements :class:`TaskPort`; ``mvd.app`` wires it. Both sides write in the
caller's transaction, so the message (or entry) and its task are kept together or not at all.
The other way round, a change of the task itself reaches its source through the source's
:data:`TaskMirror`, so what the source stores is always the task's present status and going
back to life without tasks loses nothing.

The port checks no permission: the domain that calls it has checked its own action.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from mvd.core.identity import Principal

MESSAGE = "message"  # a message of kind task, by its id
WAITING = "waiting"  # an entry of the register ``waiting``, by its key

# The words a source knows: a message all four, a register entry ``open`` and ``done``.
STATES = ("open", "accepted", "done", "refused")

# Writes a task's new status on its source: who did it, the source's id, the status in the
# source's words, and the task's number (``T-42``) as the reason. It raises
# :class:`TaskPortError` when the source cannot take that status; the task then stays as it was.
TaskMirror = Callable[[Principal, str, str, str], None]


class TaskPortError(ValueError):
    """The task cannot be made or changed; the caller's change must not happen either."""


@dataclass(frozen=True)
class TaskTurn:
    """An open task of an agent in which someone else had the last say so far."""

    id: str  # T-42
    scope: str  # of its board, for the rights
    seq: int  # grows with every change and comment of someone else
    at: str  # when the last of those was
    by: tuple[tuple[str, str | None], ...]  # who that were: principals, with the role they acted as


class TaskPort(Protocol):
    def message_posted(self, who: Principal, message: str, space: str, assignee: str) -> None:
        """``who`` gave ``assignee`` a task in a conversation of ``space``: make the task,
        and tell the assignee."""

    def message_moved(self, who: Principal, message: str, state: str) -> None:
        """The assignee set the message's status. Nothing without a task (before the import)."""

    def message_held(self, message: str, principal: str) -> bool:
        """Whether the message's task is still this principal's; True without a task."""

    def message_missed(
        self, message: str, space: str, receiver: Principal, text: str
    ) -> str | None:
        """``receiver`` did not read a message in time: make the task to read it and tell them.
        ``text`` is ours and says nothing of the message. Returns the task's id, or None when
        they read no board it could be on, or there is no room on it."""

    def missed_waits(self, receiver: Principal, task: str) -> bool:
        """Whether that task is still open and still theirs."""

    def missed_settled(self, receiver: Principal, task: str, *, read: bool) -> None:
        """They read it, or it is not for them any more: closed, when it is open and theirs."""

    def entry_written(
        self, who: Principal, key: str, state: str, *, what: str, new_text: bool, page: str | None
    ) -> None:
        """An entry of ``waiting`` was saved: ``open``, ``done``, or ``retired``, with its
        text and whether that changed. Nothing until the register was imported."""

    def turns(self, who: Principal) -> list[TaskTurn]:
        """The open tasks of an agent, or of the role it acts as, that someone else made or
        changed, for an agent that MVD runs itself. Only on boards it may read. Not a task
        given in a conversation, whose words are there, nor one that someone else has put on
        waiting and said nothing about since."""

    def writers(self, who: Principal, task: str) -> tuple[tuple[str, str | None], ...]:
        """Everyone but ``who`` who made, changed or commented on a task, as in ``by``."""


class TaskBridge:
    """Holds the port and every source's mirror; without a tasks domain, neither."""

    def __init__(self) -> None:
        self.port: TaskPort | None = None
        self._mirrors: dict[str, TaskMirror] = {}

    def register(self, mirrors: Mapping[str, TaskMirror]) -> None:
        for kind, mirror in mirrors.items():
            if kind in self._mirrors:
                raise ValueError(f"two domains keep tasks of kind {kind}")
            self._mirrors[kind] = mirror

    def mirror(self, who: Principal, kind: str, ref: str, state: str, task: str) -> None:
        mirror = self._mirrors.get(kind)
        if mirror is not None:
            mirror(who, ref, state, task)
