"""Who is on a problem, by the tasks that link to it (:mod:`mvd.core.care`).

An open task with an owner says that someone is on it; every change and comment is a sign of life.
A task on waiting with a due date is quiet until that day has passed.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.care import Act, Care, merge
from mvd.tasks.store import Task, Tasks


def _by(entry: dict[str, Any]) -> str:
    """The name of who really wrote it: an agent that acts for a person is not that person."""
    return str(entry["via"] or entry["author_name"]).removeprefix("agent:")


def _one(tasks: Tasks, task: Task, fixed: Callable[[str], bool], words: bool) -> Care:
    acts = [
        Act(
            datetime.fromisoformat(c["at"]),
            _by(c),
            c["text"] if words else "",
            did=True,
        )
        for c in tasks.comments(task.number)
        if not fixed(c["text"])
    ]
    changed = datetime.fromisoformat(task.updated_at)
    if task.closed_at is not None:
        (last,) = tasks.versions(task.number, 1)
        closed = datetime.fromisoformat(task.closed_at)
        text = (task.note or task.title) if words else ""
        word = Act(closed, _by(last), text, did=task.outcome == "done", final=True)
        # Refused or dropped is not done, and without a word nobody can say what was.
        done = word if word.did and task.note.strip() else None
        return Care(left_at=closed, acts=(*acts, word), done=done)
    if task.owner is None:
        return Care(acts=tuple(acts), open_task=True)
    quiet = None
    if task.status == "waiting" and task.due is not None:
        quiet = datetime.fromisoformat(task.due).replace(tzinfo=UTC) + timedelta(days=1)
    seen = max([changed, *(a.at for a in acts)])
    return Care(taken_at=seen, quiet_until=quiet, acts=tuple(acts), open_task=True)


def care(
    tasks: Tasks,
    links: Collection[tuple[str, str]],
    fixed: Callable[[str], bool],
    may_read: Callable[[Task], bool],
) -> Care:
    """``fixed`` knows the texts that MVD writes itself; ``may_read`` whether whoever gets the
    words may read the task. What they may not read still counts, without its words."""
    return merge(_one(tasks, t, fixed, may_read(t)) for t in tasks.linked(links))
