"""A place for each vault item in the layout by role (ADR 0012, ADR 0026), under ``/api/security``.

``GET /arrange`` proposes, and changes nothing: moving is ``POST /secrets/move``, which a person
does per group on the Vault page. The proposal comes from who read an item in the last 30 days:

- by one role: ``roles/<role>``;
- by several roles: ``shared/<the folder it is in now>``;
- by somebody without a role that reaches it, or by nobody: no place, only the group of items with
  the same readers. A person says where those go.

What is in ``roles/``, ``shared/`` or ``people/`` already has its place.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import HolderGrant
from mvd.core.roles import Role
from mvd.core.web import CallerDep, audit_refusal, perform
from mvd.security import actions
from mvd.security.actions import item_scope
from mvd.security.looking import visible
from mvd.security.moving import PRINCIPAL_READ, ROLE_READ
from mvd.security.places import Places
from mvd.security.reads import HISTORY_DAYS, HOUR

PLACES = ("roles", "shared", "people")
LONGEST = 128  # of a folder or item name
HIDDEN = ""


def _slug(name: str) -> str:
    return re.sub(r"[\s/*]+", "-", name.strip().lower()).strip("-.")


class _Roles:
    """Which roles somebody reads an item for."""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._filled: dict[str, list[Role]] = {}
        self._grants: dict[str, list[HolderGrant]] = {}

    def of(self, key: str, scope: str) -> list[Role]:
        if key not in self._filled:
            who = self._core.identities.get(key)
            self._filled[key] = [r for _, r in self._core.roles.live_roles(who)] if who else []
        return [r for r in self._filled[key] if self._reads(r, scope)]

    def _reads(self, role: Role, scope: str) -> bool:
        perms = self._core.permissions
        if role.id not in self._grants:
            self._grants[role.id] = list(perms.holder_grants(role.holder))
        return perms.grants_mode(self._grants[role.id], actions.SECRET_READ, scope) is not None


def _readers(core: Core, now: datetime) -> dict[str, list[str]]:
    """Per mark of an item who read it lately."""
    found: dict[str, list[str]] = {}
    with core.store.reading() as conn:
        for item, principal in conn.execute(
            "SELECT DISTINCT item, principal FROM vault_read_hour WHERE hour > ?"
            " ORDER BY principal",
            (int(now.timestamp() // HOUR) - HISTORY_DAYS * 24,),
        ):
            found.setdefault(str(item), []).append(str(principal))
    return found


def _proposed(folder: str, read_for: list[list[Role]]) -> str | None:
    """``read_for`` has the roles of each reader."""
    if not read_for or not all(read_for):
        return None
    found = {role.id: role for one in read_for for role in one}
    place = f"shared/{folder}"
    if len(found) == 1:
        place = f"roles/{_slug(found.popitem()[1].name)}"
    return place if len(place) <= LONGEST and not place.endswith("/") else None


def _free(folder: str, name: str, held: set[str]) -> str:
    """Its own name, or when that is taken one with its old folder in front, or a number."""
    parts = folder.split("/")
    tries = [name, *("-".join([*parts[-n:], name]) for n in range(1, len(parts) + 1))]
    for one in tries:
        if len(one) <= LONGEST and one not in held:
            return one
    number = 2
    while (one := f"{name[: LONGEST - 8].strip()}-{number}") in held:
        number += 1
    return one


def arrange(core: Core, who: Principal, places: Places, now: datetime) -> dict[str, Any]:
    items = visible(places, who)
    taken: dict[str, set[str]] = {}
    for folder, name in items:
        taken.setdefault(folder, set()).add(name)
    for old in places.aliases():  # those still work, so nothing else can have them
        if places.sees(who, old["now"]["folder"], old["now"]["name"]):
            taken.setdefault(old["folder"], set()).add(old["name"])
    readers, roles = _readers(core, now), _Roles(core)
    named = core.permissions.allowed(who, PRINCIPAL_READ, None)
    names: dict[str, str | None] = {HIDDEN: None}
    apart: dict[tuple[str, ...], set[str]] = {}
    groups: dict[tuple[str | None, tuple[str, ...]], list[dict[str, Any]]] = {}
    arranged = 0
    for folder, name in items:
        if folder.split("/")[0] in PLACES:
            arranged += 1
            continue
        mark = places.vault.item_mark(folder, name)
        scope = item_scope(folder, mark)
        if not core.permissions.allowed(who, actions.SECRET_MOVE, scope):
            continue
        by = readers.get(mark, [])
        for key in by:
            if key not in names:
                found = core.identities.get(key) if named else None
                names[key] = found.name if found else None
        read_for = [roles.of(key, scope) for key in by]
        to = _proposed(folder, read_for)
        # With a place the items of one place stand together, without one those of one reader. Who
        # may not see who reads, does not see either which items have a reader in common.
        together = () if to else tuple(by if named else by[:1] and [HIDDEN])
        held = taken.setdefault(to, set()) if to else apart.setdefault(together, set())
        new = _free(folder, name, held)
        held.add(new)
        groups.setdefault((to, together), []).append(
            {
                "folder": folder,
                "name": name,
                "to_name": new,
                "roles": sorted({role.name for one in read_for for role in one}),
            }
        )
    # Places first, then what somebody reads, last what nobody read; the largest first.
    order = sorted(
        groups.items(), key=lambda g: (g[0][0] is None, not g[0][1], g[0][0] or "", -len(g[1]))
    )
    found_groups = [
        {
            "to": to,
            "readers": [names[key] for key in by],
            "items": sorted(rows, key=lambda r: (r["folder"], r["name"])),
        }
        for (to, by), rows in order
    ]
    return {"groups": found_groups, "arranged": arranged, "days": HISTORY_DAYS}


def routes(
    api: APIRouter, core: Core, places: Callable[[], Places], errors: Callable[[], Any]
) -> None:
    """``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.get("/arrange")
    def proposal(who: CallerDep, request: Request) -> dict[str, Any]:
        if who.kind is not Kind.PERSON or request.headers.get("authorization") is not None:
            audit_refusal(core, who, actions.SECRET_MOVE, "a proposal to arrange")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "person_only", "message": "this proposal is for a person in the browser"},
            )
        with errors():
            return perform(
                core, who, ROLE_READ, lambda: arrange(core, who, places(), datetime.now(UTC))
            )
