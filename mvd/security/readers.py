"""What one person or agent does with the vault (#344), under ``/api/security``.

``GET /readers/{principal}`` lists the items whose value they read in the last 30 days, and the
ones they can read but did not, so a right that nobody uses shows. For whoever may see people,
agents and roles, and only of the items whose name the caller may see; the rest is a number.
Reads are kept per hour and only of a credential: what a person looked at on the page is in the
audit log.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, status

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.may import ways_of
from mvd.core.web import CallerDep, perform
from mvd.security import actions
from mvd.security.actions import item_scope
from mvd.security.looking import visible
from mvd.security.moving import PRINCIPAL_READ, ROLE_READ
from mvd.security.places import Places
from mvd.security.reads import HISTORY_DAYS, HOUR, MISS


def reads_of(core: Core, target: Principal, now: datetime) -> dict[str, tuple[int, int]]:
    """Per mark of an item the last hour it was read, and how often."""
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT item, MAX(hour), SUM(reads) FROM vault_read_hour"
            " WHERE principal = ? AND item <> ? AND hour > ? GROUP BY item",
            (target.id, MISS, int(now.timestamp() // HOUR) - HISTORY_DAYS * 24),
        ).fetchall()
    return {str(item): (int(hour), int(reads)) for item, hour, reads in rows}


def reader(
    core: Core, who: Principal, places: Places, target: Principal, now: datetime
) -> dict[str, Any]:
    """``may``: whether at least one way in reads the value now, freely or after a yes."""
    items = visible(places, who)
    reads = reads_of(core, target, now)
    ways = [core.permissions.answers(one) for *_, one in ways_of(core).get(target.id, [])]
    found = []
    for folder, name in items:
        mark = places.vault.item_mark(folder, name)
        scope = item_scope(folder, mark)
        may = any(answer(actions.SECRET_READ, scope).mode is not None for answer in ways)
        last = reads.pop(mark, None)
        if not may and last is None:
            continue
        found.append(
            {
                "folder": folder,
                "name": name,
                "may": may,
                "last": datetime.fromtimestamp(last[0] * HOUR, UTC).isoformat() if last else None,
                "reads": last[1] if last else 0,
            }
        )
    # Erased, or not for the eyes of the caller.
    return {"items": found, "hidden": len(reads), "days": HISTORY_DAYS}


def routes(
    api: APIRouter, core: Core, places: Callable[[], Places], errors: Callable[[], Any]
) -> None:
    """``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.get("/readers/{principal_id}")
    def reads(principal_id: str, who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            if not core.permissions.allowed(who, ROLE_READ):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "not allowed")
            target = core.identities.get(principal_id)
            if target is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
            return reader(core, who, places(), target, datetime.now(UTC))

        with errors():
            return perform(core, who, PRINCIPAL_READ, run, scope=f"principal:{principal_id}")
