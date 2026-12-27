"""What to look at in the vault (ADR 0026), under ``/api/security``.

- ``GET /look`` lists the items that ended or end soon, whose value is old, or that no program
  read lately, of those the caller may see the name of.
- ``POST /look/same`` says which items hold the same value, only of those whose value the caller
  may read, and only after a recent passkey sign-in: that two are the same says something
  about both.

For a person in the browser. How old a value is comes from the audit log, which has every write and
every move by the mark of the item; nothing extra is stored. Where the log says nothing about an
item, its value was there when the vault was first used here: the answer says so (``exact`` is
false).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.storage import utc_now
from mvd.core.web import CallerDep, audit_refusal
from mvd.security import actions
from mvd.security.actions import item_scope, split_scope
from mvd.security.details import Facts
from mvd.security.places import LOOKS, Places
from mvd.security.reads import HISTORY_DAYS, HOUR
from mvd.security.secrets import reserved
from mvd.security.vault import VaultError

OLD_DAYS = 180
SOON_DAYS = 30
# What people use themselves: that no program reads it says nothing.
BY_HAND = ("login", "note")
_MOVED = re.compile(r"(\S+) to (\S+)")


class Ages:
    """Since when each item has its value, as far as the audit log tells."""

    def __init__(self, core: Core) -> None:
        with core.store.reading() as conn:
            first = conn.execute(
                "SELECT time FROM audit_log WHERE outcome = 'ok'"
                " AND substr(target, 1, 6) = 'vault:' ORDER BY seq LIMIT 1"
            ).fetchone()
            brought = conn.execute(
                "SELECT time FROM audit_log WHERE outcome = 'ok' AND action = ?"
                " AND substr(target, 1, 20) = 'vault import tokens=' ORDER BY seq DESC LIMIT 1",
                (actions.TOKEN_MANAGE,),
            ).fetchone()
        # Of what happened to the vault before this nothing is known: not before it was first
        # used here, and not before it was brought over from the Secrets Service.
        known = [str(row[0]) for row in (first, brought) if row]
        self.start = max(known) if known else utc_now()
        self._changed: dict[str, tuple[str, bool]] = {}
        # When each value was last replaced, also by an older one.
        self.replaced: dict[str, str] = {}
        # A write that was recorded for a folder only: it can have been any item in it.
        self._folder: dict[str, str] = {}
        rows = [
            entry
            for action in (actions.SECRET_WRITE, actions.SECRET_MOVE)
            for entry in core.audit.search(-1, action=action)  # -1: all of them
            if entry.outcome == "ok" and entry.action == action
        ]
        for entry in sorted(rows, key=lambda e: e.seq):
            if entry.action == actions.SECRET_MOVE:
                self._move(entry.target)
            else:
                self._write(entry.target, entry.time)

    def _write(self, target: str, time: str) -> None:
        scope, _, what = target.partition(" ")
        place = split_scope(scope)
        if place is None or what.startswith(("details ", "folder create ")):
            return  # not a value
        folder, mark = place
        if mark is not None:
            self.replaced[mark] = time
        if mark is not None and what.startswith("restore earlier value "):
            # Older than the value it replaced.
            self._changed[mark] = (self.of(folder, mark)[0], False)
        elif mark is None:
            self._folder[folder] = time
        else:
            self._changed[mark] = (time, True)

    def _move(self, target: str) -> None:
        found = _MOVED.match(target)
        old, new = (split_scope(s) for s in found.groups()) if found else (None, None)
        if old and new and old[1] and new[1]:
            self._changed[new[1]] = self.of(old[0], old[1])
            self._changed.pop(old[1], None)
            self.replaced.pop(new[1], None)
            if old[1] in self.replaced:
                self.replaced[new[1]] = self.replaced.pop(old[1])

    def of(self, folder: str, mark: str) -> tuple[str, bool]:
        """The moment, and whether it is that of the last change or only the earliest known."""
        time, exact = self._changed.get(mark, (self.start, False))
        whole = self._folder.get(folder, "")
        return (whole, False) if whole > time else (time, exact)


def value_reads(core: Core, since: str) -> list[tuple[str, str, str]]:
    """Every read of a value from this moment on, from the audit log: when, the mark of the item
    and who, as named there. Notes and earlier values are not the value."""
    found = []
    for entry in core.audit.search(-1, action=actions.SECRET_READ, since=since):
        scope, _, what = entry.target.partition(" ")
        place = split_scope(scope)
        if (
            entry.outcome == "ok"
            and place is not None
            and place[1] is not None
            and what.split(" ")[0] == "read"
            and not what.startswith(("read notes", "read earlier value "))
        ):
            found.append((entry.time, place[1], entry.actor))
    return found


def _used(core: Core, since: datetime) -> set[str]:
    """The marks of the items that were read with a credential since then."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT DISTINCT item FROM vault_read_hour WHERE hour >= ?",
            (int(since.timestamp() // HOUR),),
        ).fetchall()
    return {str(row[0]) for row in rows}


def visible(places: Places, who: Principal) -> list[tuple[str, str]]:
    places.settle()
    folders = [f for f in places.vault.folders() if not reserved(f)]
    return [(folder, name) for folder in folders for name in places.items(who, folder)]


def _known(
    core: Core, who: Principal, places: Places, since: datetime
) -> tuple[list[tuple[str, str, str]], Ages, set[str]]:
    """The items with their marks, their ages and what was read, all from between two moves: an
    item that moves meanwhile would be one that the log knows nothing of."""
    for _ in range(LOOKS):
        before = places.moves()
        marked = [(f, n, places.vault.item_mark(f, n)) for f, n in visible(places, who)]
        ages, used = Ages(core), _used(core, since)
        if places.moves() == before:
            return [one for one in marked if one[2] not in before[1]], ages, used
    raise VaultError("items keep moving")


def look(core: Core, who: Principal, places: Places, now: datetime) -> dict[str, Any]:
    since = now - timedelta(days=HISTORY_DAYS)
    items, ages, used = _known(core, who, places, since)
    noted = places.vault.all_details()
    today, soon = now.date().isoformat(), (now + timedelta(days=SOON_DAYS)).date().isoformat()
    old = now - timedelta(days=OLD_DAYS)
    found = []
    for folder, name, mark in items:
        facts = noted.get((folder, name), Facts())
        time, exact = ages.of(folder, mark)
        changed = datetime.fromisoformat(time)
        why = []
        if facts.expires and facts.expires <= soon:
            why.append("expired" if facts.expires < today else "soon")
        if facts.kind != "note" and changed <= old:
            why.append("old")
        # Not of a value that is younger than the days that are looked at.
        if facts.kind not in BY_HAND and changed <= since and mark not in used:
            why.append("unused")
        if why:
            found.append(
                {
                    "folder": folder,
                    "name": name,
                    "why": why,
                    "expires": facts.expires,
                    "changed": time,
                    "exact": exact,
                }
            )
    return {"items": found, "days": HISTORY_DAYS, "since": ages.start}


def readable(core: Core, who: Principal, places: Places) -> list[tuple[str, str]]:
    """The items whose value ``who`` may read freely: not where a read asks first or is
    reported."""

    def free(folder: str, name: str) -> bool:
        scope = item_scope(folder, places.vault.item_mark(folder, name))
        return core.permissions.mode(who, actions.SECRET_READ, scope) is Mode.FREE

    return [one for one in visible(places, who) if free(*one)]


def same(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    """The groups of items with one value, of those that ``who`` may read freely."""
    items = readable(core, who, places)
    groups = places.vault.alike(items)
    core.audit.append(
        who.actor, actions.SECRET_READ, f"compared {len(items)} values with each other", "ok"
    )
    return {
        "groups": [[{"folder": f, "name": n} for f, n in group] for group in groups],
        "compared": len(items),
    }


def person_only(core: Core, request: Request, who: Principal, action: str) -> None:
    if who.kind is not Kind.PERSON or request.headers.get("authorization") is not None:
        audit_refusal(core, who, action, "what to look at")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "person_only", "message": "this list is for a person in the browser"},
        )


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.get("/look")
    def what_to_look_at(who: CallerDep, request: Request) -> dict[str, Any]:
        person_only(core, request, who, actions.FOLDER_READ)
        with errors():
            return look(core, who, places(), datetime.now(UTC))

    @api.post("/look/same")
    def same_values(who: CallerDep, request: Request) -> dict[str, Any]:
        person_only(core, request, who, actions.SECRET_READ)
        confirm(request, who)
        with errors():
            return same(core, who, places())
