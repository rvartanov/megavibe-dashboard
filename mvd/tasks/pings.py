"""Telling an owner about a task (ADR 0015 decision 17): once when it becomes theirs and once
at 08:00 on the day it is due.

A person is told as they chose for tasks (:meth:`mvd.core.push.Push.event`); an agent is
woken, through its connections too (:mod:`mvd.core.wake`); a role reaches everyone who fills
it; a group gets nothing, its members see the task under Mine. The message holds the task's
number and a link only: what the task says shows after sign-in.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.settings import TIMEZONE
from mvd.tasks.store import Task, Tasks

log = logging.getLogger(__name__)

READ = "tasks.task.read"
DUE_AT = time(8)


def local_now(core: Core, now: datetime | None = None) -> datetime:
    """Now in the server's time zone (Settings, General)."""
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(core.settings.text(TIMEZONE) or "UTC"))


def reads(core: Core, who: Principal, scope: str) -> bool:
    """Whether someone reads a board: with their own or their groups' rights, or through a
    role they fill right now."""
    return core.permissions.allowed(who, READ, scope) or any(
        core.permissions.holder_allowed(role.holder, READ, scope)
        for _, role in core.roles.live_roles(who)
    )


def _owners(core: Core, task: Task) -> list[Principal]:
    if task.owner is None:
        return []
    if task.owner_kind == "principal":
        # An agent is also reached through its connections that work on the board: the waker
        # can be on any of them.
        party = [p for ref in core.identities.party(task.owner) if (p := core.identities.get(ref))]
        return [p for p in party if p.active and (p.id == task.owner or reads(core, p, task.scope))]
    if task.owner_kind == "role":
        return [
            p
            for p in core.identities.all()
            if p.active and any(r.id == task.owner for _, r in core.roles.live_roles(p))
        ]
    return []


def _page(core: Core, person: Principal, task: Task) -> str:
    """Where a person sees the task: on its board, or in the conversation it was given in
    when the board is not theirs to read (ADR 0015 decision 12)."""
    source = Tasks(core.store).source(task.number)
    if source is not None and not core.permissions.allowed(person, READ, task.scope):
        shown = core.links.show(person, *source)
        if shown["available"]:
            return str(shown["href"])
    return f"#/tasks?id={task.id}"


def ping(core: Core, task: Task, key: str, ref: str, *, but: str | None = None) -> None:
    """Tell the owner, except principal ``but`` (nobody is told of their own change; an agent
    and its connections count as one). ``ref`` names the occasion: a person hears about it
    once."""
    own = core.identities.party(but) if but is not None else []
    owners = [p for p in _owners(core, task) if p.id not in own]
    core.wakes.wake(p.id for p in owners if p.kind is Kind.AGENT)
    for person in owners:
        if person.kind is not Kind.PERSON:
            continue
        try:
            link = _page(core, person, task)
            core.push.event(person, "task", key, link, task.id, ref=f"task:{task.id}:{ref}")
        except Exception as exc:  # noqa: BLE001 (a message never stops the change it is about)
            log.warning("task ping not queued: %s", type(exc).__name__)


def assigned(core: Core, who: Principal, before: Task | None, task: Task) -> None:
    """After a change, in its transaction: tells a new owner, and settles the due ping of a
    task that is made due today when the moment for it has passed."""
    owner = (task.owner_kind, task.owner)
    if task.status != "done" and owner != ((before.owner_kind, before.owner) if before else None):
        ping(core, task, "push.event.task", f"v{task.version}", but=who.id)
    if task.due is not None and task.due != (before.due if before else None):
        now = local_now(core)
        if task.due == now.date().isoformat() and now.time() >= DUE_AT:
            Tasks(core.store).due_told(task.number, task.due)


def ping_due(core: Core, now: datetime | None = None) -> int:
    """Tell the owners of the open tasks that are due today, from 08:00 on, once per task
    and due date. The server's loop and ``mvd wake send`` both run it; a day on which
    neither ran is not made up for later."""
    local = local_now(core, now)
    if local.time() < DUE_AT:
        return 0
    store = Tasks(core.store)
    day = local.date().isoformat()
    told = 0
    for number in store.due_untold(day):
        try:
            with core.store.unit():
                if store.due_told(number, day):
                    ping(core, store.get(number), "tasks.push.due", f"due:{day}")
                    told += 1
        except Exception:  # a fault with one task must not keep the others untold
            log.exception("telling the owner of a due task failed")
    return told
