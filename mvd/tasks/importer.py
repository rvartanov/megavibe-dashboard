"""``mvd tasks import`` (ADR 0015 decision 20): the tasks in the imported conversations and
the open entries of the register ``waiting`` get their task here.

It runs after ``mvd hub import`` and only adds rows of this domain: messages and register
entries stay as they are. What has a task already is skipped, so it can run again. Nobody is
told about an imported task. Counts only come out of it, never a text.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.taskport import MESSAGE, WAITING
from mvd.tasks.port import board_for, new_fields
from mvd.tasks.store import ESTATE, MAX_OPEN, Tasks, board_scope

# A message's status as status and outcome of its task (decision 12).
STATUS = {
    "open": ("todo", None),
    "accepted": ("doing", None),
    "done": ("done", "done"),
    "refused": ("done", "refused"),
}


class TasksImportError(ValueError):
    """The import cannot run; nothing was written."""


@dataclass(frozen=True)
class Given:
    """A message of kind ``task``."""

    message: str
    space: str
    author: str
    role: str | None
    assignee: str
    status: str
    created_at: str
    status_at: str | None


@dataclass(frozen=True)
class Waiting:
    """An open entry of the register ``waiting``: ``maker`` is who raised it."""

    key: str
    what: str
    maker: str
    since: str
    page: str | None


@dataclass(frozen=True)
class Report:
    applied: bool
    messages: int = 0
    open_messages: int = 0
    waiting: int = 0
    skipped: int = 0


def run_import(
    core: Core,
    read_given: Callable[[], Sequence[Given]],
    read_waiting: Callable[[], Sequence[Waiting]],
    owner: str,
    *,
    apply: bool,
) -> Report:
    """``owner`` names the person the ``waiting`` entries wait on; from the import on a new
    entry becomes their task too. Both are read inside the import's own transaction."""
    person = core.identities.by_name(owner)
    if person is None or not person.active or person.kind is not Kind.PERSON:
        raise TasksImportError("--waiting-owner is not an active person here")
    store = Tasks(core.store)
    if not core.permissions.allowed(person, "tasks.task.read", board_scope(ESTATE)):
        raise TasksImportError("--waiting-owner may not read the board estate")
    with core.store.atomic() as conn:
        given, waiting = read_given(), read_waiting()
        messages = [g for g in given if store.sourced(MESSAGE, g.message) is None]
        entries = [w for w in waiting if store.sourced(WAITING, w.key) is None]
        report = Report(
            applied=apply,
            messages=len(messages),
            open_messages=sum(1 for g in messages if STATUS[g.status][0] != "done"),
            waiting=len(entries),
            skipped=len(given) + len(waiting) - len(messages) - len(entries),
        )
        if report.open_messages + report.waiting > MAX_OPEN:
            raise TasksImportError(f"more than {MAX_OPEN} open tasks: close some first")
        if not apply:
            return report
        rows: list[tuple[str, dict[str, Any]]] = [
            *((g.created_at, _message(store, g)) for g in messages),
            *((w.since, _entry(w, person.id)) for w in entries),
        ]
        # In the order they came up, so the numbers follow time.
        for _, row in sorted(rows, key=lambda pair: pair[0]):
            _insert(conn, store, row)
        conn.execute(
            "INSERT INTO task_waiting (one, owner) VALUES (1, ?)"
            " ON CONFLICT (one) DO UPDATE SET owner = excluded.owner",
            (person.id,),
        )
        core.audit.append(
            "operator:cli",
            "tasks.import",
            f"tasks messages={report.messages} waiting={report.waiting} skipped={report.skipped}",
            "ok",
        )
    return report


def _message(store: Tasks, given: Given) -> dict[str, Any]:
    status, outcome = STATUS[given.status]
    changed = given.status_at or given.created_at
    return {
        **new_fields(given.assignee, (MESSAGE, given.message)),
        "source": (MESSAGE, given.message),
        "board": board_for(store, given.space),
        "status": status,
        "outcome": outcome,
        "created_at": given.created_at,
        "created_by": given.author,
        "created_role": given.role,
        "updated_at": changed,
        "closed_at": changed if status == "done" else None,
    }


def _entry(entry: Waiting, owner: str) -> dict[str, Any]:
    return {
        **new_fields(owner, ("page", entry.page) if entry.page else None, entry.what),
        "source": (WAITING, entry.key),
        "board": ESTATE,
        "status": "todo",
        "outcome": None,
        "created_at": entry.since,
        "created_by": entry.maker,
        "created_role": None,
        "updated_at": entry.since,
        "closed_at": None,
    }


def _insert(conn: sqlite3.Connection, store: Tasks, row: dict[str, Any]) -> None:
    source = row.pop("source")
    values = {
        **row,
        "labels": json.dumps(row["labels"]),
        "links": json.dumps(row["links"], ensure_ascii=False),
        "position": store.bottom(conn, row["board"], row["status"]),
        "version": 1,
    }
    names = ", ".join(values)
    number = conn.execute(
        f"INSERT INTO task ({names}) VALUES ({', '.join('?' * len(values))})"  # noqa: S608 (fixed column names)
        " RETURNING number",
        tuple(values.values()),
    ).fetchone()[0]
    conn.execute("INSERT INTO task_source (kind, ref, task) VALUES (?, ?, ?)", (*source, number))
    task = store.get(int(number))
    conn.execute(
        "INSERT INTO task_version (task, version, at, author, role, via, change, fields,"
        " snapshot) VALUES (?, 1, ?, ?, ?, NULL, 'imported', '[]', ?)",
        (
            number,
            task.updated_at,
            task.created_by,
            task.created_role,
            json.dumps(task.snapshot(), ensure_ascii=False),
        ),
    )
