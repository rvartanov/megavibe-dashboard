"""Tasks that come from elsewhere (ADR 0015 decisions 12 and 13): a message of kind ``task``
and an entry of the register ``waiting`` each have one task here, made and changed in the
same transaction through :class:`mvd.core.taskport.TaskPort`.

A task from a message holds no word of it: its title is empty here and shown per viewer
(:meth:`mvd.tasks.Service.show`), because a board has other readers than a conversation.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.taskport import MESSAGE, WAITING, TaskPortError, TaskTurn
from mvd.tasks import pings
from mvd.tasks.store import ESTATE, MAX_TITLE, Conflict, Task, TaskError, Tasks, board_scope

CLOSED = {"done": "done", "refused": "refused", "retired": "dropped"}


def word(kind: str, task: Task) -> str:
    """The task's status in the words of its source."""
    if task.status == "done":
        return "done" if kind == WAITING or task.outcome == "done" else "refused"
    return "open" if kind == WAITING or task.status == "todo" else "accepted"


def headline(what: str) -> tuple[str, str]:
    """Title and text of a task from a longer text: all of it is the text when it does not
    fit the title."""
    line = " ".join(what.split())
    if len(line) <= MAX_TITLE and line == what.strip():
        return line, ""
    return (line if len(line) <= MAX_TITLE else line[: MAX_TITLE - 1] + "…"), what.strip()


def new_fields(owner: str, link: tuple[str, str] | None, what: str = "") -> dict[str, Any]:
    title, text = headline(what)
    return {
        "title": title,
        "text": text,
        "owner_kind": "principal",
        "owner": owner,
        "due": None,
        "priority": "normal",
        "labels": [],
        "links": [{"kind": link[0], "ref": link[1]}] if link else [],
    }


def board_for(store: Tasks, space: str) -> str:
    """The board named like a conversation's space, else ``estate``."""
    return space if any(b.name == space and not b.archived for b in store.boards()) else ESTATE


def changed(core: Core, who: Principal, before: Task | None, after: Task) -> None:
    """What every change of a task sets off, in its transaction: the new owner is told and
    the source, if it has one, gets the new status."""
    pings.assigned(core, who, before, after)
    source = Tasks(core.store).source(after.number)
    if before is None or source is None:
        return
    kind, ref = source
    if word(kind, before) != word(kind, after):
        try:
            core.tasks.mirror(who, kind, ref, word(kind, after), after.id)
        except TaskPortError as exc:
            raise Conflict(str(exc)) from None


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except TaskError as exc:
        raise TaskPortError(str(exc)) from None


class Port:
    """The tasks domain's side of :class:`mvd.core.taskport.TaskPort`."""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._store = Tasks(core.store)

    def message_posted(self, who: Principal, message: str, space: str, assignee: str) -> None:
        with _errors(), self._core.store.unit():
            fields = new_fields(assignee, (MESSAGE, message))
            board = board_for(self._store, space)
            made = self._store.add(who, board, fields, source=(MESSAGE, message))
            changed(self._core, who, None, made)

    def message_moved(self, who: Principal, message: str, state: str) -> None:
        number = self._store.sourced(MESSAGE, message)
        if number is None:
            return
        task = self._store.get(number)
        if word(MESSAGE, task) != state:
            self._put(who, task, _status(state))

    def message_held(self, message: str, principal: str) -> bool:
        number = self._store.sourced(MESSAGE, message)
        if number is None:
            return True
        task = self._store.get(number)
        return (task.owner_kind, task.owner) == ("principal", principal)

    def message_missed(
        self, sender: Principal, message: str, space: str, receiver: str, text: str
    ) -> str | None:
        owner = self._core.identities.get(receiver)
        boards = dict.fromkeys((board_for(self._store, space), ESTATE))
        board = next(
            (
                b
                for b in boards
                if owner and owner.active and pings.reads(self._core, owner, board_scope(b))
            ),
            None,
        )
        if board is None:
            return None
        with _errors(), self._core.store.unit():
            fields = {**new_fields(receiver, (MESSAGE, message)), "text": text}
            made = self._store.add(sender, board, fields)
            changed(self._core, sender, None, made)
        return made.id

    def missed_settled(self, receiver: Principal, task: str) -> None:
        now = self._store.get(int(task.removeprefix("T-")))
        if now.status != "done" and (now.owner_kind, now.owner) == ("principal", receiver.id):
            self._put(receiver, now, _status("done"))

    def entry_written(
        self, who: Principal, key: str, state: str, *, what: str, new_text: bool, page: str | None
    ) -> None:
        owner = self._store.waiting_owner()
        if owner is None:
            return
        number = self._store.sourced(WAITING, key)
        if number is None:
            if state != "open":
                return
            fields = new_fields(owner, ("page", page) if page else None, what)
            with _errors(), self._core.store.unit():
                made = self._store.add(who, ESTATE, fields, source=(WAITING, key))
                changed(self._core, who, None, made)
            return
        task = self._store.get(number)
        put: dict[str, Any] = {}
        if (state == "open") != (task.status != "done"):
            put = _status(state)
        if new_text:
            put["title"], put["text"] = headline(what)
        self._put(who, task, put)

    def turns(self, who: Principal) -> list[TaskTurn]:
        roles = [r for name in who.roles if (r := self._core.roles.role_by_name(name))]
        owners = [("principal", who.id), *(("role", r.id) for r in roles)]
        found = []
        boards = [
            b.name
            for b in self._store.boards()
            if self._core.permissions.allowed(who, pings.READ, b.scope)
        ]
        for task in self._store.find(boards, owners=owners):
            source = self._store.source(task.number)
            if task.status == "done" or (source is not None and source[0] == MESSAGE):
                continue
            changes = self._store.changes(task.number)
            put = [(at, author) for at, author, _, status in changes if status]
            wrote = [(at, author, role) for at, author, role, _ in changes if author != who.id]
            said = [
                (c["at"], c["author"], c["role"])
                for c in self._store.comments(task.number)
                if c["author"] != who.id
            ]
            since = put[-1][0] if put and put[-1][1] != who.id else ""
            if task.status == "waiting" and since and all(at < since for at, _, _ in said):
                continue
            if both := wrote + said:
                by = tuple(dict.fromkeys((author, role) for _, author, role in both))
                last = max(at for at, _, _ in both)
                found.append(TaskTurn(task.id, task.scope, len(both), last, by))
        return found

    def writers(self, who: Principal, task: str) -> tuple[tuple[str, str | None], ...]:
        number = int(task.removeprefix("T-"))
        wrote = [(author, role) for _, author, role, _ in self._store.changes(number)]
        said = [(c["author"], c["role"]) for c in self._store.comments(number)]
        return tuple(dict.fromkeys(w for w in wrote + said if w[0] != who.id))

    def _put(self, who: Principal, task: Task, fields: dict[str, Any]) -> None:
        to = fields.get("status", task.status)
        name = "updated"
        if to != task.status:
            name = {"done": "closed", "todo": "reopened"}.get(to, "moved")
        with _errors(), self._core.store.unit():
            changed(self._core, who, task, self._store.change(who, task, fields, name))


def _status(state: str) -> dict[str, Any]:
    """The task's fields for a status in a source's words."""
    if state in CLOSED:
        return {"status": "done", "outcome": CLOSED[state], "note": "", "waiting_on": ""}
    status = "doing" if state == "accepted" else "todo"
    return {"status": status, "outcome": None, "note": "", "waiting_on": ""}
