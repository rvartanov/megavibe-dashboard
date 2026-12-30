"""Tasks: one list and board for people, services and agents (ADR 0015).

Storage is in :mod:`mvd.tasks.store`; this module holds the actions, the checks and the API
under ``/api/tasks``. The scope of every action is the board (``board:<name>``). A task on a
board the caller may not read answers "no such task", like one that does not exist.

A change that needs more than one right (moving a task to another board, an undo that puts
back a status) needs all of them, and is recorded once with the strictest of their modes.

The MCP tools are in :mod:`mvd.tasks.tools`.

Tasks given in a conversation and the entries of the ``waiting`` register come in through
:mod:`mvd.tasks.port`.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.files import FileHost, check_ids, in_audit
from mvd.core.i18n import LANGUAGES, translate
from mvd.core.identity import Principal
from mvd.core.packages import Part
from mvd.core.permissions import Holder, Mode, RoleTemplate, strictest
from mvd.core.removal import Leaving
from mvd.core.route_tools import route_tool
from mvd.core.search import Source
from mvd.core.tools import Tool
from mvd.core.web import CallerDep
from mvd.core.web import perform as web_perform
from mvd.core.web_files import attaching, files_schema
from mvd.tasks.pings import reads
from mvd.tasks.port import Port, changed
from mvd.tasks.search import tasks_source
from mvd.tasks.store import (
    CONTENT,
    ESTATE,
    LIST_LIMIT,
    MAX_COMMENT,
    MAX_LABELS,
    MAX_LINKS,
    MAX_NOTE,
    MAX_REF,
    MAX_TEXT,
    MAX_TITLE,
    MAX_WAITING,
    OPEN,
    OUTCOMES,
    PRIORITIES,
    SCHEMA,
    STATE,
    STATUSES,
    Board,
    Conflict,
    Full,
    NotFound,
    Task,
    TaskError,
    Tasks,
    board_scope,
    check_board_name,
    check_choice,
    check_due,
    check_labels,
    check_link_filter,
    check_links,
    clean,
    parse_id,
)
from mvd.tasks.tools import tools as task_tools

READ = "tasks.task.read"
CREATE = "tasks.task.create"
UPDATE = "tasks.task.update"
MOVE = "tasks.task.move"
CLOSE = "tasks.task.close"
COMMENT = "tasks.task.comment"
BOARD_MANAGE = "tasks.board.manage"

# No action is risky: a task changes nothing in the estate (ADR 0015 decision 14).
ACTIONS = (
    Action(READ, Risk.READ, "action.tasks.task.read"),
    Action(CREATE, Risk.WRITE, "action.tasks.task.create"),
    Action(UPDATE, Risk.WRITE, "action.tasks.task.update"),
    Action(MOVE, Risk.WRITE, "action.tasks.task.move"),
    Action(CLOSE, Risk.WRITE, "action.tasks.task.close"),
    Action(COMMENT, Risk.WRITE, "action.tasks.task.comment"),
    Action(BOARD_MANAGE, Risk.WRITE, "action.tasks.board.manage"),
)

ROLES = (
    RoleTemplate("task-reader", "role.task_reader", (READ,)),
    RoleTemplate("task-editor", "role.task_editor", (READ, CREATE, UPDATE, MOVE, CLOSE, COMMENT)),
)

Perform = Callable[..., Any]
FILE_KIND = "task"
_KEEP = object()
FROM_CONVERSATION = "tasks.from_conversation"
UPDATABLE = ("title", "text", "owner", "due", "priority", "labels", "links", "board")


class UnknownOwner(TaskError):
    """Nobody by this name: only told to someone who may give a task an owner."""


class Service:
    """The domain's operations, each through ``perform`` (``Core.perform`` or the web
    variant that answers 403 and 202)."""

    def __init__(self, core: Core, perform: Perform) -> None:
        self._core = core
        self._perform = perform
        self.store = Tasks(core.store)

    # -- rights ---------------------------------------------------------------

    def _reads(self, who: Principal, board: str) -> bool:
        return self._core.permissions.allowed(who, READ, board_scope(board))

    def _require_some(self, who: Principal) -> None:
        """Refuse (and record it) when ``who`` may not read any board."""
        if READ not in self._core.permissions.allowed_actions(who):
            self._perform(who, READ, lambda: None)

    def _visible(self, who: Principal, task_id: object) -> Task:
        self._require_some(who)
        task = self.store.get(parse_id(task_id))
        if not self._reads(who, task.board):
            raise NotFound("no such task")
        return task

    def _visible_board(self, who: Principal, name: object) -> Board:
        self._require_some(who)
        board = check_board_name(name)
        if not self._reads(who, board):
            raise NotFound("no such board")
        return self.store.board(board)

    def _do(
        self,
        who: Principal,
        needs: Sequence[tuple[str, str]],
        run: Callable[[], Any],
        detail: str,
        outcome: Callable[[Any], str] | None = None,
    ) -> Any:
        """Run one change that needs every ``(action, scope)`` of ``needs``: recorded once,
        in the strictest of their modes and under the right that asks for it, so whoever
        approves it or a proposal for it is judged on that right."""
        modes = [(need, self._core.permissions.mode(who, *need)) for need in dict.fromkeys(needs)]
        missing = [need for need, mode in modes if mode is None]
        held = [(need, mode) for need, mode in modes if mode is not None]
        floor = strictest(mode for _, mode in held)
        if len(missing) > 1:
            # One proposal covers one right, so this cannot be proposed (nor done).
            floor = Mode.APPROVE
        elif not missing and [m for _, m in held].count(Mode.APPROVE) > 1:
            raise TaskError(
                "this change needs two approvals; do it in steps or ask a person to do it"
            )
        action, scope = missing[0] if missing else next(n for n, m in held if m is floor)
        return self._perform(
            who,
            action,
            run,
            scope=scope,
            detail=detail,
            outcome_detail=outcome,
            at_least=floor,
        )

    # -- owners ---------------------------------------------------------------

    def _owner(self, who: Principal, value: object) -> tuple[str | None, str | None]:
        """``me``, a principal's name or id, ``role:<name>`` or ``group:<name>``; None or
        empty for nobody. A connection of an agent means that agent (ADR 0003 decision 19)."""
        if value is None or value == "":
            return None, None
        if not isinstance(value, str) or len(value) > 200:
            raise TaskError("an owner is a name, role:<name> or group:<name>")
        core = self._core
        kind, _, name = value.partition(":")
        if kind == "role" and name:
            role = core.roles.role_by_name(name)
            if role is not None and role.active:
                return "role", role.id
        elif kind == "group" and name:
            for group in core.roles.groups():
                if group.name == name:
                    return "group", group.id
        else:
            found = (
                core.identities.get(who.id)
                if value == "me"
                else core.identities.by_name(value) or core.identities.get(value)
            )
            if found is not None and found.active:
                head = core.identities.get(core.identities.party(found.id)[0])
                return "principal", head.id if head is not None and head.active else found.id
        raise UnknownOwner("no such owner")

    def owner_reads(self, kind: str, ref: str, board: str) -> bool:
        """Whether an owner can read the board: with its own or its groups' rights, or
        through a role it fills right now; an agent also through one of its connections."""
        core = self._core
        scope = board_scope(board)
        holds = core.permissions.holder_allowed
        if kind != "principal":
            return holds(Holder(kind, ref), READ, scope)
        owner = core.identities.get(ref)
        if owner is None or not owner.active:
            return False
        party = [p for one in core.identities.party(ref) if (p := core.identities.get(one))]
        return any(p.active and reads(core, p, scope) for p in party)

    def _check_owner(self, kind: str | None, ref: str | None, board: str) -> None:
        if kind is not None and ref is not None and not self.owner_reads(kind, ref, board):
            raise TaskError("this owner cannot read the board")

    def mine(self, who: Principal) -> list[tuple[str, str]]:
        """What counts as "me": the caller, with the agent behind it and that agent's other
        connections, its groups and the roles it fills. It finds tasks; it gives no right."""
        roles = self._core.roles
        return [
            *(("principal", p) for p in self._core.identities.party(who.id)),
            *(("group", g.id) for g in roles.groups_of(who)),
            *dict.fromkeys(("role", r.id) for _, r in roles.live_roles(who)),
        ]

    # -- showing --------------------------------------------------------------

    def _title(self, who: Principal, task: Task) -> tuple[str, str | None]:
        """A task's title, and the i18n key it stands for when it is not a title. A task
        from a conversation holds none: a member sees the message's first line, anyone else
        only that it comes from a conversation (ADR 0015 decision 12)."""
        source = None if task.title else self.store.source(task.number)
        if source is None:
            return task.title, None
        shown = self._core.links.show(who, *source)
        if shown["available"]:
            return shown["title"], None
        return translate(FROM_CONVERSATION, "en"), FROM_CONVERSATION

    def _shower(self, who: Principal) -> Callable[..., dict[str, Any]]:
        """Shows tasks as JSON to ``who``; names and board rights are looked up once per
        answer."""
        core = self._core

        @functools.cache
        def principal(ref: str) -> str:
            found = core.identities.get(ref)
            return found.name if found else ref

        @functools.cache
        def owner(kind: str, ref: str, board: str) -> dict[str, Any]:
            if kind == "principal":
                name = principal(ref)
            else:
                named = core.roles.role(ref) if kind == "role" else core.roles.group(ref)
                name = named.name if named else ref
            return {
                "kind": kind,
                "id": ref,
                "name": name,
                "can_read": self.owner_reads(kind, ref, board),
            }

        def show(task: Task, *, full: bool = True) -> dict[str, Any]:
            title, label = self._title(who, task)
            out: dict[str, Any] = {
                "id": task.id,
                "board": task.board,
                "title": title,
                "title_label": label,
                "status": task.status,
                "outcome": task.outcome,
                "note": task.note,
                "waiting_on": task.waiting_on,
                "owner": (
                    owner(task.owner_kind, task.owner, task.board)
                    if task.owner_kind and task.owner
                    else None
                ),
                "due": task.due,
                "priority": task.priority,
                "labels": task.labels,
                "links": task.links,
                "created_at": task.created_at,
                "created_by": {"id": task.created_by, "name": principal(task.created_by)},
                "created_role": task.created_role,
                "updated_at": task.updated_at,
                "closed_at": task.closed_at,
                "version": task.version,
            }
            if full:
                out["text"] = task.text
            return out

        return show

    def show(self, who: Principal, task: Task) -> dict[str, Any]:
        return self._shower(who)(task)

    # -- reading --------------------------------------------------------------

    def boards(self, who: Principal) -> list[dict[str, Any]]:
        self._require_some(who)
        return [
            {**b.to_json(), "may": self.may(who, b.name)}
            for b in self.store.boards()
            if self._reads(who, b.name)
        ]

    def may(self, who: Principal, board: str) -> list[str]:
        """The changes the caller may make on a board, by the last word of their action, so
        a page offers no button that is always refused."""
        allowed = self._core.permissions.allowed
        verbs = (CREATE, UPDATE, MOVE, CLOSE, COMMENT)
        return [a.rpartition(".")[2] for a in verbs if allowed(who, a, board_scope(board))]

    def owners(self, who: Principal, board: object) -> list[dict[str, Any]]:
        """The people and agents who can own a task on a board, each once, as what to give as
        ``owner``: for who may set one there. A connection is not a choice of its own: it
        stands in ``connections`` of its agent. Roles and groups are not in the list either,
        though they can own a task. When each change of the caller first waits for approval,
        only the caller: the list of names is for who works on the board, not for who asks
        to."""
        found = self._visible_board(who, board).name
        if not {"create", "update"} & set(self.may(who, found)):
            self._perform(who, UPDATE, lambda: None, scope=board_scope(found))
        core = self._core
        modes = (core.permissions.mode(who, a, board_scope(found)) for a in (CREATE, UPDATE))
        known = any(mode in (Mode.FREE, Mode.REPORT) for mode in modes)
        party = core.identities.party
        mine = party(who.id)[0]
        everyone = {p.id: p for p in core.identities.all()}
        scope = board_scope(found)
        return [
            {
                "kind": p.kind.value,
                "name": p.name,
                "owner": p.id,
                "connections": [
                    c
                    for c in party(p.id)[1:]
                    if everyone[c].active and reads(core, everyone[c], scope)
                ],
            }
            for p in everyone.values()
            if party(p.id)[0] == p.id
            and (known or p.id == mine)
            and self.owner_reads("principal", p.id, found)
        ]

    def find(
        self,
        who: Principal,
        *,
        board: object = None,
        owner: object = None,
        status: object = None,
        label: object = None,
        due_before: object = None,
        query: object = None,
        link: object = None,
        old: bool = False,
        limit: int = LIST_LIMIT,
    ) -> list[dict[str, Any]]:
        """``owner``: ``me`` (with my roles and groups), ``nobody``, an owner, or None for
        everyone's."""
        self._require_some(who)
        if board is None:
            boards = [b.name for b in self.store.boards() if self._reads(who, b.name)]
        else:
            boards = [self._visible_board(who, board).name]
        owners: list[tuple[str, str]] | None = None
        if owner == "me":
            owners = self.mine(who)
        elif owner is not None and owner != "nobody":
            try:
                kind, ref = self._owner(who, owner)
            except UnknownOwner:
                return []
            owners = [(kind, ref)] if kind and ref else None
        found = self.store.find(
            boards,
            owners=owners,
            unowned=owner == "nobody",
            status=None if status is None else check_choice(status, "status", STATUSES),
            label=None if label is None else clean(label, "a label", MAX_TITLE),
            due_before=check_due(due_before),
            query=None if not query else clean(query, "query", MAX_TITLE),
            link=None if link is None else check_link_filter(link),
            old=old,
            limit=limit,
        )
        show = self._shower(who)
        return [show(t, full=False) for t in found]

    def read(self, who: Principal, task_id: object) -> dict[str, Any]:
        task = self._visible(who, task_id)
        show = self._core.links.show
        return {
            "task": self.show(who, task),
            # What the links point at, as far as the caller may see it (decision 4).
            "links": [show(who, link["kind"], link["ref"]) for link in task.links],
            "files": self.files(who, task),
            "may": self.may(who, task.board),
            "comments": self.comments(who, task),
            "versions": self.versions(who, task),
        }

    def comments(self, who: Principal, task: Task) -> list[dict[str, Any]]:
        """The comments; the words of one written while the task was on a board the caller
        may not read are left out."""
        found = self.store.comments(task.number)
        for comment in found:
            if not self._reads(who, comment.pop("board")):
                comment["text"] = None
        return found

    def versions(self, who: Principal, task: Task) -> list[dict[str, Any]]:
        """The last versions. What the task held while it was on a board the caller may not
        read is left out: only that there was a version, who made it and when."""
        found = self.store.versions(task.number)
        for version in found:
            if not self._reads(who, version["task"]["board"]):
                version["task"] = None
                version["fields"] = []
        return found

    # -- changing -------------------------------------------------------------

    def create(self, who: Principal, title: object, **given: Any) -> dict[str, Any]:
        board = check_board_name(given.get("board") or ESTATE)
        fields: dict[str, Any] = {
            "title": clean(title, "the title", MAX_TITLE, lines=False),
            "text": clean(given.get("text") or "", "the text", MAX_TEXT, empty=True),
            "due": check_due(given.get("due")),
            "priority": check_choice(given.get("priority") or "normal", "priority", PRIORITIES),
            "labels": check_labels(given.get("labels") or []),
            "links": check_links(given.get("links") or []),
        }
        files = check_ids(given.get("files") or ())

        def run() -> Task:
            self.store.board(board)
            kind, ref = self._owner(who, given.get("owner"))
            self._check_owner(kind, ref, board)
            made = self.store.add(who, board, {**fields, "owner_kind": kind, "owner": ref})
            self._core.files.attach(who, files, FILE_KIND, made.id)
            changed(self._core, who, None, made)
            return made

        task = self._do(
            who,
            [(CREATE, board_scope(board))],
            run,
            f"len={len(fields['title'])}+{len(fields['text'])}",
            lambda t: f"task={t.id}{in_audit(files)}",
        )
        return self.show(who, task)

    # -- files (ADR 0020) -----------------------------------------------------

    def files(self, who: Principal, task: Task) -> list[dict[str, Any]]:
        """The files of a task that the caller may read. Files, their names as well, are not for
        work done within another one's rights: that is the AI inside MVD (ADR 0023)."""
        if who.within is not None:
            return []
        return self._core.files.of(who, FILE_KIND, [task.id]).get(task.id, [])

    def add_files(self, who: Principal, task_id: object, ids: object) -> list[dict[str, Any]]:
        """Attach files to a task: part of changing it. It makes no new version, as a file
        never changes and its removal leaves a line of its own."""
        task = self._visible(who, task_id)
        files = check_ids(ids)
        if not files:
            raise TaskError("name at least one file")

        def run() -> None:
            # The right was judged on the board of the task as it was read.
            if self.store.get(parse_id(task.id)).board != task.board:
                raise Conflict("the task changed meanwhile")
            self._core.files.attach(who, files, FILE_KIND, task.id)

        self._do(
            who,
            [(UPDATE, task.scope)],
            run,
            f"task={task.id}{in_audit(files)}",
        )
        return self.files(who, task)

    def file_scope(self, _: Principal, ref: str) -> str | None:
        """The scope of the board a task is on now."""
        try:
            return self.store.get(parse_id(ref)).scope
        except TaskError:
            return None

    def update(
        self, who: Principal, task_id: object, version: object, given: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Change what a task says. ``version`` is the one the change builds on."""
        task = self._visible(who, task_id)
        if not isinstance(version, int) or isinstance(version, bool):
            raise TaskError("version is the version you read")
        unknown = set(given) - set(UPDATABLE)
        if unknown or not given:
            raise TaskError(f"fields are {', '.join(UPDATABLE)}")
        fields: dict[str, Any] = {}
        checks: dict[str, Callable[[object], Any]] = {
            "title": lambda v: clean(v, "the title", MAX_TITLE, lines=False),
            "text": lambda v: clean(v, "the text", MAX_TEXT, empty=True),
            "due": check_due,
            "priority": lambda v: check_choice(v, "priority", PRIORITIES),
            "labels": check_labels,
            "links": check_links,
            "board": check_board_name,
        }
        for name, value in given.items():
            if name != "owner":
                fields[name] = checks[name](value)
        shown = {self._title(who, task)[0], *(translate(FROM_CONVERSATION, x) for x in LANGUAGES)}
        if not task.title and fields.get("title") in shown:
            # Sent back as it was shown: a message's words must not end up on the board.
            del fields["title"]
        needs = [(UPDATE, task.scope)]
        if fields.get("board", task.board) != task.board:
            needs.append((UPDATE, board_scope(fields["board"])))
        return self._change(
            who, task, needs, fields, "updated", version=version, owner=given.get("owner", _KEEP)
        )

    def move(
        self,
        who: Principal,
        task_id: object,
        to: object,
        *,
        waiting_on: object = None,
        before: object = None,
        version: int | None = None,
    ) -> dict[str, Any]:
        """To ``todo``, ``doing`` or ``waiting``, and above ``before`` in that column."""
        task = self._visible(who, task_id)
        target = check_choice(to, "status", OPEN)
        if task.status == "done":
            raise Conflict("the task is closed: reopen it first")
        above = None if before is None else parse_id(before)
        reason = clean(waiting_on or "", "waiting on", MAX_WAITING, empty=True, lines=False)
        if reason and target != "waiting":
            raise TaskError("only a waiting task waits on something")
        fields: dict[str, Any] = {"status": target}
        if target != "waiting" or waiting_on is not None:
            fields["waiting_on"] = reason

        def run() -> Task:
            now = self.store.get(task.number)
            moved = self.store.change(who, task, fields, "moved", version=version)
            changed(self._core, who, now, moved)
            if above is not None:
                self.store.place(moved.number, above)
            return self.store.get(moved.number)

        done = self._do(who, [(MOVE, task.scope)], run, f"task={task.id} {task.status}->{target}")
        return self.show(who, done)

    def close(
        self,
        who: Principal,
        task_id: object,
        outcome: object,
        note: object = "",
        version: int | None = None,
    ) -> dict[str, Any]:
        task = self._visible(who, task_id)
        if task.status == "done":
            raise Conflict("the task is closed already")
        fields = {
            "status": "done",
            "outcome": check_choice(outcome, "outcome", OUTCOMES),
            "note": clean(note or "", "the note", MAX_NOTE, empty=True),
            "waiting_on": "",
        }
        return self._change(who, task, [(CLOSE, task.scope)], fields, "closed", version=version)

    def reopen(self, who: Principal, task_id: object, version: int | None = None) -> dict[str, Any]:
        task = self._visible(who, task_id)
        if task.status != "done":
            raise Conflict("the task is open")
        fields = {"status": "todo", "outcome": None, "note": ""}
        return self._change(who, task, [(CLOSE, task.scope)], fields, "reopened", version=version)

    def undo(self, who: Principal, task_id: object, to_version: object) -> dict[str, Any]:
        """Put an earlier version back as a new one. It needs every right that making the
        same change by hand needs."""
        task = self._visible(who, task_id)
        old = self.store.snapshot(task.number, to_version)
        now = task.snapshot()
        differ = {k for k in old if old[k] != now[k]}
        # What was on a board the caller may not read stays unseen, also through an undo.
        if not self._reads(who, old["board"]):
            raise TaskError("this version was on a board you cannot read")
        needs: list[tuple[str, str]] = []
        if differ & {*CONTENT, "board"}:
            needs.append((UPDATE, task.scope))
        if "board" in differ:
            needs.append((UPDATE, board_scope(old["board"])))
        if differ & set(STATE):
            done = "done" in (old["status"], now["status"])
            needs.append((CLOSE if done else MOVE, task.scope))
        if not needs:
            return self.show(who, task)
        fields = {k: old[k] for k in differ}
        return self._change(who, task, needs, fields, f"undo to {to_version}", version=task.version)

    def comment(self, who: Principal, task_id: object, text: object) -> dict[str, Any]:
        task = self._visible(who, task_id)
        size = len(text) if isinstance(text, str) else 0

        def run() -> dict[str, Any]:
            made = self.store.comment(who, task, text)
            made.pop("board")
            return made

        result: dict[str, Any] = self._do(
            who,
            [(COMMENT, task.scope)],
            run,
            f"task={task.id} len={size}",
            lambda c: f"comment={c['id']}",
        )
        return result

    def _change(
        self,
        who: Principal,
        task: Task,
        needs: Sequence[tuple[str, str]],
        fields: Mapping[str, Any],
        change: str,
        version: int | None = None,
        owner: object = _KEEP,
    ) -> dict[str, Any]:
        def run() -> Task:
            put = dict(fields)
            if owner is not _KEEP:
                # Looked up only now: whether a name exists is for who may change the owner.
                put["owner_kind"], put["owner"] = self._owner(who, owner)
            board = put.get("board", task.board)
            if "owner" in put or "owner_kind" in put or board != task.board:
                self._check_owner(
                    put.get("owner_kind", task.owner_kind),
                    put.get("owner", task.owner),
                    board,
                )
            if board != task.board:
                self.store.board(board)
            before = self.store.get(task.number)
            after = self.store.change(who, task, put, change, version=version)
            changed(self._core, who, before, after)
            return after

        named = ",".join(sorted({*fields, *(() if owner is _KEEP else ("owner",))}))
        done = self._do(
            who, needs, run, f"task={task.id} {change} fields={named}", lambda t: f"v{t.version}"
        )
        return self.show(who, done)

    # -- boards ---------------------------------------------------------------

    def add_board(
        self, who: Principal, name: object, title: object, labels: object = None
    ) -> dict[str, Any]:
        board = check_board_name(name)
        made: Board = self._do(
            who,
            [(BOARD_MANAGE, board_scope(board))],
            lambda: self.store.add_board(who, board, title, labels),
            "added",
        )
        return made.to_json()

    def change_board(
        self, who: Principal, name: object, given: Mapping[str, Any]
    ) -> dict[str, Any]:
        board = self._visible_board(who, name)
        changed: Board = self._do(
            who,
            [(BOARD_MANAGE, board.scope)],
            lambda: self.store.change_board(board.name, **given),
            f"changed fields={','.join(sorted(given))}",
        )
        return changed.to_json()


# -- HTTP ---------------------------------------------------------------------


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinkBody(Strict):
    kind: str = Field(max_length=20)
    ref: str = Field(max_length=MAX_REF)


class Create(Strict):
    title: str = Field(max_length=MAX_TITLE)
    board: str | None = Field(default=None, max_length=40)
    text: str = Field(default="", max_length=MAX_TEXT)
    owner: str | None = Field(default=None, max_length=200)
    due: str | None = Field(default=None, max_length=10)
    priority: str = Field(default="normal", max_length=10)
    labels: list[str] = Field(default_factory=list, max_length=MAX_LABELS)
    links: list[LinkBody] = Field(default_factory=list, max_length=MAX_LINKS)
    files: list[str] = Field(default_factory=list, max_length=50)


class AddFiles(Strict):
    files: list[str] = Field(min_length=1, max_length=50)


class Update(Strict):
    version: int
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    text: str | None = Field(default=None, max_length=MAX_TEXT)
    owner: str | None = Field(default=None, max_length=200)
    due: str | None = Field(default=None, max_length=10)
    priority: str | None = Field(default=None, max_length=10)
    labels: list[str] | None = Field(default=None, max_length=MAX_LABELS)
    links: list[LinkBody] | None = Field(default=None, max_length=MAX_LINKS)
    board: str | None = Field(default=None, max_length=40)


class Move(Strict):
    status: str = Field(max_length=10)
    waiting_on: str | None = Field(default=None, max_length=MAX_WAITING)
    before: str | None = Field(default=None, max_length=20)
    version: int | None = None


class Close(Strict):
    outcome: str = Field(max_length=10)
    note: str = Field(default="", max_length=MAX_NOTE)
    version: int | None = None


class Reopen(Strict):
    version: int | None = None


class Undo(Strict):
    to_version: int


class CommentBody(Strict):
    text: str = Field(max_length=MAX_COMMENT)


class NewBoard(Strict):
    name: str = Field(max_length=40)
    title: str = Field(max_length=MAX_TITLE)
    labels: dict[str, str] = Field(default_factory=dict)


class ChangeBoard(Strict):
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    labels: dict[str, str] | None = None
    archived: bool | None = None


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except Full as exc:
        problem = {"code": "full", "message": str(exc)}
        raise HTTPException(status.HTTP_409_CONFLICT, problem) from None
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except TaskError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


def router(core: Core) -> APIRouter:
    api = APIRouter()
    service = Service(core, functools.partial(web_perform, core))

    @api.get("/boards")
    def boards(who: CallerDep) -> dict[str, Any]:
        return {"boards": service.boards(who)}

    @api.post("/boards", status_code=201)
    def add_board(body: NewBoard, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"board": service.add_board(who, body.name, body.title, body.labels)}

    @api.patch("/boards/{name}")
    def change_board(name: str, body: ChangeBoard, who: CallerDep) -> dict[str, Any]:
        with _errors():
            given = body.model_dump(exclude_unset=True)
            return {"board": service.change_board(who, name, given)}

    @api.get("/boards/{name}/owners")
    def owners(name: str, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"owners": service.owners(who, name)}

    @api.get("/tasks")
    def find(
        who: CallerDep,
        board: str | None = None,
        owner: str | None = None,
        state: str | None = Query(default=None, alias="status"),
        label: str | None = None,
        due_before: str | None = None,
        query: str | None = None,
        link: str | None = Query(default=None, max_length=MAX_REF),
        old: bool = False,
        limit: int = Query(default=LIST_LIMIT, ge=1, le=LIST_LIMIT),
    ) -> dict[str, Any]:
        """The tasks the caller may read; ``owner=me`` includes its roles and groups."""
        with _errors():
            found = service.find(
                who,
                board=board,
                owner=owner,
                status=state,
                label=label,
                due_before=due_before,
                query=query,
                link=link,
                old=old,
                limit=limit,
            )
        return {"tasks": found}

    @api.post("/tasks", status_code=201)
    def create(body: Create, who: CallerDep) -> dict[str, Any]:
        with _errors(), attaching():
            return {"task": service.create(who, **body.model_dump())}

    @api.get("/tasks/{task_id}")
    def read(task_id: str, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return service.read(who, task_id)

    @api.patch("/tasks/{task_id}")
    def update(task_id: str, body: Update, who: CallerDep) -> dict[str, Any]:
        with _errors():
            given = body.model_dump(exclude_unset=True, exclude={"version"})
            return {"task": service.update(who, task_id, body.version, given)}

    @api.post("/tasks/{task_id}/move")
    def move(task_id: str, body: Move, who: CallerDep) -> dict[str, Any]:
        with _errors():
            moved = service.move(
                who,
                task_id,
                body.status,
                waiting_on=body.waiting_on,
                before=body.before,
                version=body.version,
            )
        return {"task": moved}

    @api.post("/tasks/{task_id}/close")
    def close(task_id: str, body: Close, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"task": service.close(who, task_id, body.outcome, body.note, body.version)}

    @api.post("/tasks/{task_id}/reopen")
    def reopen(task_id: str, body: Reopen, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"task": service.reopen(who, task_id, body.version)}

    @api.post("/tasks/{task_id}/undo")
    def undo(task_id: str, body: Undo, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"task": service.undo(who, task_id, body.to_version)}

    @api.post("/tasks/{task_id}/comments", status_code=201)
    def comment(task_id: str, body: CommentBody, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"comment": service.comment(who, task_id, body.text)}

    @api.post("/tasks/{task_id}/files")
    def add_files(task_id: str, body: AddFiles, who: CallerDep) -> dict[str, Any]:
        with _errors(), attaching():
            return {"files": service.add_files(who, task_id, body.files)}

    return api


def tools(core: Core) -> list[Tool]:
    api = router(core)
    boards = [
        route_tool(
            api,
            "add_board",
            "board_create",
            "Make a board for tasks. labels: a name for each colour, or none.",
            action=BOARD_MANAGE,
            read_only=False,
        ),
        route_tool(
            api,
            "change_board",
            "board_change",
            "Change the title or the labels of a board, or archive it (archived: true) and take"
            " that back.",
            action=BOARD_MANAGE,
            read_only=False,
        ),
    ]
    return boards + task_tools(
        Service(core, core.perform),
        {
            "read": READ,
            "create": CREATE,
            "update": UPDATE,
            "move": MOVE,
            "close": CLOSE,
            "comment": COMMENT,
        },
        files_schema(core),
    )


def health(core: Core) -> Health:
    """The tables answer."""
    Tasks(core.store).boards()
    return Health(Status.OK)


def sources(core: Core) -> list[Source]:
    return [tasks_source(core, READ)]


def file_hosts(core: Core) -> list[FileHost]:
    """Files go with a task: its board decides who reads, adds and removes them."""
    scope = Service(core, core.perform).file_scope
    return [FileHost(FILE_KIND, (CREATE, UPDATE), READ, UPDATE, BOARD_MANAGE, scope)]


def leaving(core: Core) -> Leaving:
    """Tasks stay as they are when an agent is removed; the overview says how many are still
    open on its name, so somebody can take them over."""

    def stays(agent: str) -> dict[str, int]:
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM task WHERE owner_kind = 'principal' AND owner = ?"
                " AND closed_at IS NULL",
                (agent,),
            ).fetchone()
        return {"open_tasks": int(row[0])}

    return Leaving(stays=stays)


PACKAGES = (
    Part(
        "tasks",
        places=("board",),
        look=("tasks.task.read",),
        work=(
            "tasks.task.create",
            "tasks.task.update",
            "tasks.task.move",
            "tasks.task.close",
            "tasks.task.comment",
        ),
        manage=("tasks.board.manage",),
    ),
)


DOMAIN = Domain(
    name="tasks",
    label="domain.tasks",
    icon="circle-check",
    actions=ACTIONS,
    packages=PACKAGES,
    roles=ROLES,
    schemas=(SCHEMA,),
    nav=(NavItem("/tasks", "domain.tasks", "circle-check", READ, group="ai"),),
    router=router,
    health=health,
    tools=tools,
    search=sources,
    file_hosts=file_hosts,
    task_port=Port,
    leaving=leaving,
    order=25,
)
