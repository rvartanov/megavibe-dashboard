"""The details of a vault item (ADR 0026), under ``/api/security`` and over MCP.

- ``POST /secrets/details`` gives them to whoever may see the item's name, and says whether
  there are notes.
- ``PUT /secrets/details`` changes the fields that are sent, with the right to write the value.

The notes themselves are read like a value (``POST /secrets/notes`` in :mod:`mvd.security.web`).
The audit log says which fields were changed, never what is in them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ConfigDict, Field

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.web import CallerDep, perform
from mvd.security import actions
from mvd.security.details import MAX_ABOUT, MAX_ADDRESS, MAX_NOTES, MAX_USER, check, check_notes
from mvd.security.places import InBin, Place, Places
from mvd.security.removing import IN_BIN, Item
from mvd.security.secrets import RESERVED_MESSAGE, reserved
from mvd.security.vault import check_folder


class Details(Item):
    """What is not sent stays as it is; an empty text clears it."""

    model_config = ConfigDict(extra="forbid")

    kind: str | None = Field(default=None, max_length=32, description="login, key, file or note")
    user: str | None = Field(
        default=None, max_length=MAX_USER, description="the user name; only for a login"
    )
    address: str | None = Field(
        default=None, max_length=MAX_ADDRESS, description="where it is used, without any secret"
    )
    about: str | None = Field(
        default=None, max_length=MAX_ABOUT, description="what it is for, without any secret"
    )
    expires: str | None = Field(
        default=None, max_length=32, description="the day it ends: YYYY-MM-DD"
    )
    # Named ``secret_`` so an approval for this request masks it, as with a value.
    secret_notes: str | None = Field(
        default=None,
        max_length=MAX_NOTES,
        description="read only by whoever may read the value",
    )


def _open(core: Core, who: Principal, action: str, folder: str) -> None:
    check_folder(folder)
    if reserved(folder):
        core.audit.append(who.actor, action, "reserved folder", "denied")
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "reserved_folder", "message": RESERVED_MESSAGE}
        )


def read_details(
    core: Core, who: Principal, places: Places, folder: str, name: str
) -> dict[str, Any]:
    _open(core, who, actions.FOLDER_READ, folder)

    def step(place: Place) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            places.arrive(who, place)
            facts, notes = places.vault.details(*place.address)
            return {"folder": place.folder, "name": place.name, **asdict(facts), "notes": notes}

        return perform(core, who, actions.FOLDER_READ, run, place.scope, detail="details")

    return places.at(folder, name, step, HTTPException, needs=False)


def describe(core: Core, who: Principal, places: Places, wanted: Details) -> dict[str, bool]:
    _open(core, who, actions.SECRET_WRITE, wanted.folder)
    sent = wanted.model_dump(exclude={"folder", "name"}, exclude_none=True)
    if not sent:
        raise ValueError("nothing to change")
    notes = sent.pop("secret_notes", None)
    # Before anything is asked: an approver never reads what is refused after the yes.
    changes = check(sent)
    if notes is not None:
        check_notes(notes)
    # With what goes along: another kind than a login empties the user name.
    fields = {*changes, *([] if notes is None else ["secret_notes"])}
    what = f"details {','.join(sorted(fields))}"

    def step(place: Place) -> None:
        def run() -> None:
            places.arrive(who, place)
            places.vault.describe(place.folder, place.name, changes, notes)

        perform(core, who, actions.SECRET_WRITE, run, place.scope, detail=what)

    try:
        places.at(wanted.folder, wanted.name, step, HTTPException, needs=False)
    except InBin:
        raise HTTPException(status.HTTP_409_CONFLICT, IN_BIN) from None
    return {"saved": True}


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.post("/secrets/details")
    def details(body: Item, who: CallerDep) -> dict[str, Any]:
        with errors():
            return read_details(core, who, places(), body.folder, body.name)

    @api.put("/secrets/details")
    def change_details(body: Details, who: CallerDep, request: Request) -> dict[str, bool]:
        confirm(request, who)
        with errors():
            return describe(core, who, places(), body)
