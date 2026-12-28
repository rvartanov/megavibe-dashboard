"""The list of items that the Vault page opens on (ADR 0026), under ``/api/security``.

``GET /items`` gives every item whose name the caller may see, with the details that go with a
name, and ``read``: whether the caller may do something with its value, so the page offers Copy
only there. Never a value, and of notes nothing at all. For a person in the browser: a program
knows its items by address.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Request

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.web import CallerDep
from mvd.security import actions
from mvd.security.actions import item_scope
from mvd.security.details import Facts
from mvd.security.looking import person_only, visible
from mvd.security.places import LOOKS, Places
from mvd.security.vault import VaultError


def items(core: Core, who: Principal, places: Places) -> list[dict[str, Any]]:
    """The names and the details are from between two moves, so none lands on another item."""
    for _ in range(LOOKS):
        before = places.moves()
        found = visible(places, who)
        noted = places.vault.all_details()
        if places.moves() == before:
            break
    else:
        raise VaultError("items keep moving")
    may = core.permissions.answers(who)  # its rights once, not once per item
    listed = []
    for folder, name in found:
        mark = places.vault.item_mark(folder, name)
        if mark in before[1]:
            continue  # on its way: it shows when it has arrived
        read = may(actions.SECRET_READ, item_scope(folder, mark)).mode is not None
        facts = noted.get((folder, name), Facts())
        listed.append({"folder": folder, "name": name, **asdict(facts), "read": read})
    return sorted(listed, key=lambda one: (one["name"].casefold(), one["folder"].casefold()))


def routes(
    api: APIRouter, core: Core, places: Callable[[], Places], errors: Callable[[], Any]
) -> None:
    """``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.get("/items")
    def list_all(who: CallerDep, request: Request) -> dict[str, Any]:
        person_only(core, request, who, actions.FOLDER_READ)
        with errors():
            return {"items": items(core, who, places())}
