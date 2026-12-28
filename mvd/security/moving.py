"""Who reaches what in the vault, and moving an item (ADR 0012), under ``/api/security``.

- ``GET /reach`` says which roles, groups, people and agents reach a folder or an item;
  ``GET /roles/<id>`` what one role reaches; ``GET /places`` the scopes to give a grant on.
- ``POST /secrets/move/plan`` shows what a move would change and changes nothing;
  ``POST /secrets/move`` moves. Whoever would get more is kept out or accepted by name, and
  only a person accepts.
- ``GET /aliases`` lists old addresses with who still uses them; ``DELETE`` ends one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.moves import Carried, Change, Widens, reach
from mvd.core.permissions import Grant, GrantError, Holder, Mode, stricter, strictest
from mvd.core.web import CallerDep, perform, person_strong
from mvd.security import actions
from mvd.security.actions import ITEM_ACTIONS, folder_scope, split_scope
from mvd.security.places import MoveError, Place, Places
from mvd.security.secrets import RESERVED_MESSAGE, reserved
from mvd.security.vault import VaultNotFound, check_folder

ROLE_READ = "core.role.read"
PRINCIPAL_READ = "core.principal.read"
GRANT = "core.grant.manage"
# What the pages and tools call the three things somebody can do with an item.
CAN = {actions.FOLDER_READ: "names", actions.SECRET_READ: "read", actions.SECRET_WRITE: "write"}


class _Planned(Exception):
    """Rolls a plan back."""

    def __init__(self, done: Carried) -> None:
        super().__init__()
        self.done = done


class MovePlan(BaseModel):
    folder: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    to_folder: str = Field(min_length=1, max_length=128)
    to_name: str | None = Field(default=None, min_length=1, max_length=128)
    # Give those who would get more at the new place an exception for this item.
    keep_out: bool = False


class Move(MovePlan):
    # The ``id`` of everybody in the plan's ``changes`` who may.
    accept: list[str] = Field(default_factory=list, max_length=500)
    # Only when it still is where the caller saw it, not through its old address.
    still_here: bool = False


# -- who --------------------------------------------------------------------------------------


def describe(core: Core, key: str) -> dict[str, Any]:
    """The name behind a holder key of :mod:`mvd.core.moves`."""
    kind, _, target = key.partition(":")
    if kind == "role":
        role = core.roles.role(target)
        return {"id": key, "kind": kind, "name": role.name if role else target}
    if kind == "group":
        group = core.roles.group(target)
        return {"id": key, "kind": kind, "name": group.name if group else target}
    if kind == "token":
        info = core.identities.token_info(target)
        owner = core.identities.get(core.identities.token_owner(target) or "")
        return {
            "id": key,
            "kind": kind,
            "name": owner.name if owner else target,
            "label": info["label"] if info else None,
        }
    found = core.identities.get(target)
    return {
        "id": key,
        "kind": found.kind.value if found else "agent",
        "name": found.name if found else target,
    }


def _changes(core: Core, who: Principal, changes: Iterable[Change]) -> list[dict[str, Any]]:
    """One row per holder: what it would get (``gains``) and what would start to need an
    approval or a report (``stricter``). A holder the caller may not see has no id and no
    name, only its kind."""
    see_all = core.permissions.allowed(who, PRINCIPAL_READ, None)
    see_roles = core.permissions.allowed(who, ROLE_READ, None)
    rows: dict[str, dict[str, Any]] = {}
    changes = list(changes)
    ids: dict[str, str | None] = dict(_ids(changes))
    for change in changes:
        if change.holder not in rows:
            one = describe(core, change.holder)
            if not (see_roles if one["kind"] == "role" else see_all):
                one = {"kind": one["kind"], "name": None}
                ids[change.holder] = None
            rows[change.holder] = {**one, "id": ids[change.holder], "gains": [], "stricter": []}
        row = rows[change.holder]
        row["gains" if change.before is None else "stricter"].append(CAN[change.action])
    return list(rows.values())


# -- moving ---------------------------------------------------------------------------------


def _both(core: Core, who: Principal, source: Place, target: Place) -> Mode:
    """The right to move is needed at both places; the strictest mode of the two counts."""
    held = core.permissions.mode(who, actions.SECRET_MOVE, target.scope)
    if held is None:
        perform(core, who, actions.SECRET_MOVE, lambda: None, target.scope)  # records it, 403
    return held or Mode.APPROVE


def _refuse(code: int, name: str, message: str, **more: Any) -> HTTPException:
    return HTTPException(code, {"code": name, "message": message, **more})


def move_item(core: Core, who: Principal, places: Places, body: Move | MovePlan) -> dict[str, Any]:
    """Move one item, or with a plain :class:`MovePlan` only say what would happen."""
    for folder in (body.folder, body.to_folder):
        check_folder(folder)
        if reserved(folder):
            core.audit.append(who.actor, actions.SECRET_MOVE, "reserved folder", "denied")
            raise _refuse(status.HTTP_409_CONFLICT, "reserved_folder", RESERVED_MESSAGE)
    accept = body.accept if isinstance(body, Move) else []
    if accept and not acts_as_self(who):
        raise _refuse(
            status.HTTP_403_FORBIDDEN,
            "a_person_accepts",
            "only a person, acting as themselves, accepts that others reach it",
        )
    source = places.find(body.folder, body.name)
    if isinstance(body, Move) and body.still_here and source.alias is not None:
        raise _refuse(status.HTTP_409_CONFLICT, "moved_meanwhile", "the item was moved already")
    name = body.to_name or source.name
    target = Place(body.to_folder, name, places.vault.item_mark(body.to_folder, name))
    run = _plan if type(body) is MovePlan else _move
    try:
        done = run(core, who, places, source, target, body.keep_out, accept)
    except MoveError as exc:
        raise _refuse(status.HTTP_409_CONFLICT, exc.code, str(exc)) from None
    except GrantError as exc:
        raise _refuse(status.HTTP_409_CONFLICT, "too_many_exceptions", str(exc)) from None
    except Widens as exc:
        changes = _changes(core, who, exc.changes)
        if type(body) is MovePlan:
            return {
                "to": _address(target),
                "done": False,
                "kept": 0,
                "kept_out": 0,
                "changes": changes,
                "may_accept": _covers(may_give(core, who, source), exc.changes)
                and all(c["id"] for c in changes),
            }
        raise _refuse(status.HTTP_409_CONFLICT, "move_widens", str(exc), changes=changes) from None
    return {
        "to": _address(target),
        "done": type(body) is Move and places.arrived(target),
        "kept": done.kept,
        "kept_out": len(done.kept_out),
        "changes": _changes(core, who, done.changes),
    }


def _address(place: Place) -> dict[str, str]:
    return {"folder": place.folder, "name": place.name}


def _plan(
    core: Core,
    who: Principal,
    places: Places,
    source: Place,
    target: Place,
    keep_out: bool,
    accept: Sequence[str],
) -> Carried:
    _both(core, who, source, target)
    if not core.permissions.allowed(who, actions.SECRET_MOVE, source.scope):
        perform(core, who, actions.SECRET_MOVE, lambda: None, source.scope)
    try:
        with core.store.atomic():
            raise _Planned(places.move(source, target, by=who, keep_out=keep_out))
    except _Planned as planned:
        return planned.done


def _move(
    core: Core,
    who: Principal,
    places: Places,
    source: Place,
    target: Place,
    keep_out: bool,
    accept: Sequence[str],
) -> Carried:
    def run() -> Carried:
        if places.find(*source.address).mark != source.mark:
            raise MoveError("moved_meanwhile", "the item was just moved: look again")
        give = may_give(core, who, source)
        holders = {one.partition(" ")[0] for one in accept}
        done = places.move(source, target, by=who, keep_out=keep_out, accept=holders)
        if not set(_ids(done.changes).values()) <= set(accept):
            raise Widens(done.changes)  # they would get something else than the plan showed
        if done.changes and not _covers(give, done.changes):
            raise MoveError(
                "not_yours_to_give",
                "to accept this you need the right to give rights, and what the others would get",
            )
        return done

    done = perform(
        core,
        who,
        actions.SECRET_MOVE,
        run,
        source.scope,
        detail=f"to {target.scope}",
        outcome_detail=_outcome,
        at_least=_both(core, who, source, target),
    )
    # Decided and recorded. The item follows now, or when somebody next asks for it.
    places.settle()
    return done


def _outcome(done: Carried) -> str:
    """For the audit log: who was accepted and which grants got an exception, by id."""
    accepted = sorted(one.replace(" ", ":") for one in _ids(done.changes).values())
    return (
        f"kept={done.kept} kept_out={','.join(done.kept_out) or 0}"
        f" accepted={','.join(accepted) or 0}"
    )


def acts_as_self(who: Principal) -> bool:
    """A person in their own name: not for a role, an instruction or an order, and not with a
    limited token."""
    return (
        who.kind is Kind.PERSON
        and who.assignment is None
        and who.via is None
        and who.restriction is None
        and who.standing is None
    )


def may_give(core: Core, who: Principal, source: Place) -> dict[str, Mode] | None:
    """Accepting that others get the item is giving them a right, so the rules for a grant
    hold: the right to give rights, and nobody gives what they do not hold themselves. What
    ``who`` may give of this item, with the loosest mode; None when nothing may be accepted.
    To be asked before the move changes any grant."""
    perms = core.permissions
    if not acts_as_self(who) or perms.mode(who, GRANT, None) in (None, Mode.APPROVE):
        return None
    found = {}
    for action in ITEM_ACTIONS:
        for mode in (Mode.FREE, Mode.REPORT, Mode.APPROVE):
            if perms.holds_all(who, [Grant("", who.id, None, action, source.scope, mode)]):
                found[action] = mode
                break
    return found


def _covers(give: dict[str, Mode] | None, changes: Iterable[Change]) -> bool:
    return give is not None and all(
        c.action in give and not stricter(give[c.action], c.after)
        for c in changes
        if c.before is None
    )


def _ids(changes: Iterable[Change]) -> dict[str, str]:
    """Per holder the id to accept it by. It says what the holder would do, and
    with ``+`` what it could not do before, so what is
    accepted is what the plan showed."""
    what: dict[str, list[str]] = {}
    for c in changes:
        what.setdefault(c.holder, []).append(
            f"{'+' if c.before is None else ''}{CAN[c.action]}={c.after.value}"
        )
    return {holder: f"{holder} {','.join(sorted(does))}" for holder, does in what.items()}


# -- who reaches what -------------------------------------------------------------------------


def who_reaches(core: Core, who: Principal, scope: str) -> dict[str, Any]:
    """The holders that reach a place, roles first. A role comes with who fills it. People,
    agents and groups that hold it themselves are counted only for a caller who may not see
    them."""
    see_all = core.permissions.allowed(who, PRINCIPAL_READ, None)
    rows, hidden = [], 0
    for key, held in reach(core.permissions, scope, ITEM_ACTIONS).items():
        one = describe(core, key)
        if one["kind"] != "role" and not see_all:
            hidden += 1
            continue
        if one["kind"] == "role":
            role = core.roles.role(key.partition(":")[2])
            one["active"] = role is None or role.active
            one["filled_by"] = _filled_by(core, key.partition(":")[2]) if see_all else []
        elif one["kind"] != "group":
            found = core.identities.get(key.partition(":")[2])
            one["active"] = found is None or found.active
        rows.append(one | {"can": _can(held), "mode": _mode(held), "modes": _modes(held)})
    order: dict[str, int] = {"role": 0, "group": 1, "person": 2, "agent": 3}
    rows.sort(key=lambda r: (order.get(str(r["kind"]), 9), r["name"]))
    return {"holders": rows, "hidden": hidden}


def _can(held: dict[str, Mode]) -> list[str]:
    return [CAN[a] for a in ITEM_ACTIONS if a in held]


def _mode(held: dict[str, Mode]) -> str:
    """Seeing names is always free, so the mode says how values are read and changed."""
    return strictest(m for a, m in held.items() if a != actions.FOLDER_READ).value


def _modes(held: dict[str, Mode]) -> dict[str, str]:
    """The same for each thing apart: reading can be free while a change waits for a yes."""
    return {CAN[a]: held[a].value for a in ITEM_ACTIONS if a in held and a != actions.FOLDER_READ}


def _filled_by(core: Core, role_id: str) -> list[str]:
    """Who has the role now: not who is paused, or whose time in it is over."""
    names = []
    now = datetime.now(UTC)
    for a in core.roles.assignments(role_id):
        if a.ended_at is not None or (a.ends_at and datetime.fromisoformat(a.ends_at) <= now):
            continue
        if a.principal is not None:
            found = core.identities.get(a.principal)
            if found is None or found.active:
                names.append(found.name if found else a.principal)
        elif a.group is not None:
            group = core.roles.group(a.group)
            names.append(group.name if group else a.group)
    return sorted(set(names))


def _place_of(who: Principal, places: Places, scope: str | None) -> dict[str, Any]:
    """A scope as a folder and an item name, as far as the caller may see names. ``folder``
    is None for the whole vault, ``name`` for a whole folder."""
    if scope is None:
        return {"folder": None, "name": None}
    found = split_scope(scope)
    if found is None:
        return {"folder": scope, "name": None}
    folder, mark = found
    if mark is None:
        return {"folder": folder, "name": None}
    for name in places.items(who, folder):
        if places.vault.item_mark(folder, name) == mark:
            return {"folder": folder, "name": name}
    # An item that is gone, or whose name this caller may not see.
    return {"folder": folder, "name": None, "one_item": True}


def role_places(core: Core, who: Principal, places: Places, role_id: str) -> list[dict[str, Any]]:
    """What a role reaches: one row per place, with the grants that give it."""
    rows: dict[tuple[str | None, tuple[str, ...]], tuple[dict[str, Mode], list[str]]] = {}
    for grant in core.permissions.holder_grants(Holder("role", role_id)):
        if grant.scope is not None and not grant.scope.startswith(actions.SCOPE_PREFIX):
            continue
        held = {
            a: mode
            for a in (*ITEM_ACTIONS, actions.FOLDER_CREATE)
            if (mode := core.permissions.grants_mode([grant], a, grant.scope)) is not None
        }
        if not held:
            continue
        cut = tuple(x for x in grant.excluded if x.startswith(actions.SCOPE_PREFIX))
        have, ids = rows.setdefault((grant.scope, cut), ({}, []))
        for action, mode in held.items():
            have[action] = strictest([mode, have.get(action, Mode.FREE)])
        ids.append(grant.id)
    found = [
        {
            **_place_of(who, places, scope),
            "except": [_place_of(who, places, x) for x in cut],
            "can": _can(held),
            "mode": _mode(held),
            "grants": ids,
        }
        for (scope, cut), (held, ids) in rows.items()
    ]
    found.sort(key=lambda r: (r["folder"] is not None, r["folder"] or "", r["name"] or ""))
    return found


# -- routes -----------------------------------------------------------------------------------


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` asks a person in the browser for a recent passkey sign-in, ``errors``
    turns a vault error into an answer."""

    @api.post("/secrets/move/plan")
    def plan_move(body: MovePlan, who: CallerDep) -> dict[str, Any]:
        with errors():
            return move_item(core, who, places(), body)

    @api.post("/secrets/move")
    def move(body: Move, who: CallerDep, request: Request) -> dict[str, Any]:
        if body.accept:
            person_strong(request, who, actions.SECRET_MOVE, "accept")  # access that lasts
        confirm(request, who)
        with errors():
            return move_item(core, who, places(), body)

    @api.get("/reach")
    def reaches(
        who: CallerDep,
        folder: str = Query(min_length=1, max_length=128),
        name: str | None = Query(default=None, min_length=1, max_length=128),
    ) -> dict[str, Any]:
        with errors():
            scope = folder_scope(check_folder(folder))
            at = places()
            if name is not None:
                scope = at.find(folder, name).scope
            perform(core, who, actions.FOLDER_READ, lambda: None, scope)
            return perform(core, who, ROLE_READ, lambda: who_reaches(core, who, scope))

    @api.get("/places")
    def scopes(who: CallerDep, folder: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
        """A folder and its items with the scope each has, to give a grant on."""
        with errors():
            check_folder(folder)
            at = places()
            if folder not in at.vault.folders() or not at.sees_folder(who, folder):
                raise VaultNotFound("folder")
            return {
                "scope": folder_scope(folder),
                "items": [
                    {"name": n, "scope": at.find(folder, n).scope} for n in at.items(who, folder)
                ],
            }

    @api.get("/roles/{role_id}")
    def role_reaches(role_id: str, who: CallerDep) -> dict[str, Any]:
        with errors():
            at = places()
            if core.roles.role(role_id) is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown role")
            return perform(
                core, who, ROLE_READ, lambda: {"places": role_places(core, who, at, role_id)}
            )

    @api.get("/aliases")
    def aliases(who: CallerDep) -> dict[str, Any]:
        """Old addresses of the items the caller may see. Who used one is named only for a
        caller who may see people and agents."""
        named = core.permissions.allowed(who, PRINCIPAL_READ, None)
        with errors():
            at = places()
            found = []
            for one in at.aliases():
                now = one["now"]
                if not at.sees(who, now["folder"], now["name"]):
                    continue
                for use in one["used"]:
                    key = use.pop("principal")
                    use["name"] = describe(core, f"principal:{key}")["name"] if named else None
                found.append(one)
            return {"aliases": found}

    @api.delete("/aliases/{mark}")
    def remove_alias(mark: str, who: CallerDep, request: Request) -> dict[str, bool]:
        person_strong(request, who, actions.ALIAS_REMOVE, "old address")
        confirm(request, who)
        with errors():
            at = places()
            scope, old = next(
                (
                    (
                        at.find(a["now"]["folder"], a["now"]["name"]).scope,
                        actions.item_scope(a["folder"], mark),
                    )
                    for a in at.aliases()
                    if a["id"] == mark
                ),
                (None, ""),
            )
            perform(
                core,
                who,
                actions.ALIAS_REMOVE,
                lambda: at.remove_alias(mark, old),
                scope,
                detail=f"old address={mark}" if scope else "unknown old address",
            )
            return {"removed": True}
