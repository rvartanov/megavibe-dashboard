"""Removing vault items, the bin and empty folders (#328), under ``/api/security``.

- ``POST /secrets/uses`` says who used items last and which old addresses they have: what the
  page shows before something is removed.
- ``POST /secrets/remove`` puts one item in the bin; ``GET /bin`` lists what is there;
  ``POST /bin/<id>/restore`` puts it back where it was, with the access it had.
- ``DELETE /bin/<id>`` erases it for good: only a person, with a strong and recent sign-in.
- ``DELETE /folders/<folder>`` takes an empty folder away.

No answer, log line or error here holds a value.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.web import CallerDep, perform, person_strong
from mvd.security import actions
from mvd.security.actions import folder_scope
from mvd.security.bin import BinError, Binned
from mvd.security.looking import OLD_DAYS, Ages, value_reads
from mvd.security.moving import PRINCIPAL_READ, describe
from mvd.security.places import InBin, Place, Places
from mvd.security.reads import HISTORY_DAYS, HOUR
from mvd.security.secrets import RESERVED_MESSAGE, reserved
from mvd.security.vault import VaultNotFound, check_folder

VALUE_GONE = {"code": "value_gone", "message": "the value is not in the vault any more"}
IN_BIN = {"code": "in_bin", "message": "this item was removed: restore it from the bin first"}


class Item(BaseModel):
    folder: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)


class Items(BaseModel):
    items: list[Item] = Field(min_length=1, max_length=200)
    replaced: bool = False


def _has_new(core: Core, key: str, actors: set[str]) -> bool:
    """Whether this principal is one of those the audit log names, by its whole name."""
    who = core.identities.get(key)
    if who is None:
        return False
    own = f" {who.kind.value}:{who.name} "
    return any(own in f" {actor.replace(',', ' ')} " for actor in actors)


def _refused(exc: BinError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"code": exc.code, "message": str(exc)})


def _open(core: Core, who: Principal, folder: str) -> None:
    check_folder(folder)
    if reserved(folder):
        core.audit.append(who.actor, actions.SECRET_REMOVE, "reserved folder", "denied")
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "reserved_folder", "message": RESERVED_MESSAGE}
        )


def _named(core: Core, who: Principal, key: str) -> str | None:
    """The name of a person or agent, for whoever may see them, and always one's own."""
    if key != who.id and not core.permissions.allowed(who, PRINCIPAL_READ, None):
        return None
    return str(describe(core, f"principal:{key}")["name"])


def _old_addresses(places: Places) -> dict[tuple[str, str], list[dict[str, str]]]:
    """Per item the addresses it had before a move, which still lead to it."""
    found: dict[tuple[str, str], list[dict[str, str]]] = {}
    for one in places.aliases():
        now = (one["now"]["folder"], one["now"]["name"])
        found.setdefault(now, []).append({"folder": one["folder"], "name": one["name"]})
    return found


def remove_item(
    core: Core, who: Principal, places: Places, folder: str, name: str
) -> dict[str, Any]:
    """Put one item in the bin; the answer has the id to restore it by."""
    _open(core, who, folder)

    def step(place: Place) -> str:
        def run() -> str:
            places.arrive(who, place)
            return places.remove(who, place)

        return perform(
            core,
            who,
            actions.SECRET_REMOVE,
            run,
            place.scope,
            detail="to the bin",
            outcome_detail=lambda item: f"bin={item}",
        )

    try:
        item = places.at(folder, name, step, HTTPException, needs=False)
    except InBin:
        raise HTTPException(status.HTTP_409_CONFLICT, IN_BIN) from None
    except BinError as exc:
        raise _refused(exc) from None
    places.settle()
    return {"id": item, "erase_at": _iso(places.bin.erase_at(places.bin.get(item)))}


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def _held(who: Principal, places: Places, item: str) -> Binned:
    """An item in the bin whose name ``who`` may see; anything else is not there."""
    places.settle()
    one = places.bin.get(item)
    if not places.sees(who, one.folder, one.name):
        raise VaultNotFound("item")
    return one


def restore_item(core: Core, who: Principal, places: Places, item: str) -> dict[str, Any]:
    one = _held(who, places, item)
    perform(
        core,
        who,
        actions.SECRET_REMOVE,
        lambda: places.bin.give_back(item),
        one.scope,
        detail=f"restore bin={item}",
    )
    places.settle()
    if places.bin.known(one.mark):
        # Decided, and done as soon as the vault can be written again.
        return {"restored": False, "folder": one.folder, "name": one.name}
    if one.name not in places.vault.names(one.folder):
        raise HTTPException(status.HTTP_404_NOT_FOUND, VALUE_GONE)
    return {"restored": True, "folder": one.folder, "name": one.name}


def erase_item(core: Core, who: Principal, places: Places, item: str) -> dict[str, bool]:
    one = _held(who, places, item)
    if not core.permissions.allowed(who, actions.SECRET_ERASE, one.scope):
        # Never as a proposal: it could not show which item it is about.
        core.audit.append(who.actor, actions.SECRET_ERASE, f"{one.scope} bin={item}", "denied")
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {actions.SECRET_ERASE}")
    perform(
        core,
        who,
        actions.SECRET_ERASE,
        lambda: places.bin.erase(item),
        one.scope,
        detail=f"bin={item}",
    )
    places.settle()
    return {"erased": True}


def bin_items(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    """What is in the bin, of what the caller may see the names of."""
    places.settle()
    asks, allowed = places.bin.asks(), core.permissions.allowed
    old = _old_addresses(places)
    return {
        "days": places.bin.days(),
        "items": [
            {
                "id": one.id,
                "folder": one.folder,
                "name": one.name,
                "removed_at": one.removed_at,
                "removed_by": _named(core, who, one.removed_by),
                "erase_at": _iso(places.bin.erase_at(one)),
                "asked": [
                    {
                        "name": _named(core, who, a["principal"]),
                        "asks": a["asks"],
                        "at": a["last_at"],
                    }
                    for a in asks.get(one.id, [])
                ],
                "old_addresses": old.get((one.folder, one.name), []),
                "may_restore": allowed(who, actions.SECRET_REMOVE, one.scope),
                "may_erase": allowed(who, actions.SECRET_ERASE, one.scope),
            }
            for one in places.bin.all()
            if places.sees(who, one.folder, one.name)
        ],
    }


def uses(
    core: Core, who: Principal, places: Places, items: list[Item], *, replaced: bool = False
) -> dict[str, Any]:
    """Per item, of those the caller may see: which programs and agents read it in the last 30
    days, to the hour, and its old addresses. What a person looked at on the page is only in
    the audit log. With ``replaced`` also when the value was last replaced, if that is less than
    those days ago, who has read the new one, and since when the value is there (``since``,
    ``exact`` and ``old`` as in :func:`mvd.security.looking.look`)."""
    places.settle()
    now = datetime.now(UTC)
    recent = (now - timedelta(days=HISTORY_DAYS)).isoformat()
    old_since = now - timedelta(days=OLD_DAYS)
    moves = places.moves()
    ages = Ages(core) if replaced else None
    reads = value_reads(core, recent) if replaced else []
    old = _old_addresses(places)
    found = []
    # Once per folder: its names are read and decrypted for it.
    folders = {i.folder for i in items if not reserved(check_folder(i.folder))}
    seen = {folder: set(places.items(who, folder)) for folder in folders}
    for item in items:
        if item.name not in seen.get(item.folder, ()):
            continue
        mark = places.vault.item_mark(item.folder, item.name)
        with core.store.reading() as conn:
            rows = conn.execute(
                "SELECT principal, MAX(hour) FROM vault_read_hour WHERE item = ?"
                " GROUP BY principal ORDER BY MAX(hour) DESC, principal",
                (mark,),
            ).fetchall()
        before = old.get((item.folder, item.name), [])
        used: list[dict[str, Any]] = [
            {
                "name": _named(core, who, p),
                "at": _iso(datetime.fromtimestamp(hour * HOUR, UTC)),
            }
            for p, hour in rows
        ]
        one: dict[str, Any] = {
            "folder": item.folder,
            "name": item.name,
            "used": used,
            "old_addresses": before,
        }
        if ages is not None:
            when = ages.replaced.get(mark, "")
            one["replaced"] = when if when > recent else None
            # Not when an item moved meanwhile: the log that was read says nothing about it here.
            if places.moves() == moves and mark not in moves[1]:
                one["since"], one["exact"] = ages.of(item.folder, mark)
                one["old"] = datetime.fromisoformat(one["since"]) <= old_since
            if one["replaced"]:
                marks = {mark, *(places.vault.item_mark(o["folder"], o["name"]) for o in before)}
                actors = {actor for time, m, actor in reads if m in marks and time > when}
                for shown, (p, _) in zip(used, rows, strict=True):
                    shown["new"] = _has_new(core, p, actors)
        found.append(one)
    return {"items": found, "days": places.bin.days()}


def remove_folder(core: Core, who: Principal, places: Places, folder: str) -> dict[str, bool]:
    _open(core, who, folder)
    places.settle()
    try:
        perform(
            core,
            who,
            actions.SECRET_REMOVE,
            lambda: places.remove_folder(folder),
            folder_scope(folder),
            detail="empty folder",
        )
    except BinError as exc:
        raise _refused(exc) from None
    return {"removed": True}


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.post("/secrets/uses")
    def item_uses(body: Items, who: CallerDep) -> dict[str, Any]:
        with errors():
            return uses(core, who, places(), body.items, replaced=body.replaced)

    @api.post("/secrets/remove")
    def remove(body: Item, who: CallerDep, request: Request) -> dict[str, Any]:
        confirm(request, who)
        with errors():
            return remove_item(core, who, places(), body.folder, body.name)

    @api.get("/bin")
    def in_bin(who: CallerDep) -> dict[str, Any]:
        with errors():
            return bin_items(core, who, places())

    @api.post("/bin/{item}/restore")
    def restore(item: str, who: CallerDep, request: Request) -> dict[str, Any]:
        confirm(request, who)
        with errors():
            return restore_item(core, who, places(), item)

    @api.delete("/bin/{item}")
    def erase(item: str, who: CallerDep, request: Request) -> dict[str, bool]:
        person_strong(request, who, actions.SECRET_ERASE, "bin")
        confirm(request, who)
        with errors():
            return erase_item(core, who, places(), item)

    @api.delete("/folders/{folder:path}")
    def drop_folder(folder: str, who: CallerDep, request: Request) -> dict[str, bool]:
        confirm(request, who)
        with errors():
            return remove_folder(core, who, places(), folder)
