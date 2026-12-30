"""Earlier values of a vault item (ADR 0026), under ``/api/security``.

- ``POST /secrets/versions`` lists them, for whoever may see the item's name: when each was
  replaced and until when it is kept.
- ``POST /secrets/versions/read`` gives one, with the right to read the value.
- ``POST /secrets/versions/restore`` makes one the value again, with the right to write it.
- ``POST /secrets/versions/erase`` erases one at once, with the right to erase.

All of it only for a person in the browser, with a recent passkey sign-in to see, restore or erase
one: a program always gets the current value and does not hear that there was another.

:func:`erase_earlier` is what an agent can do (the tool ``vault_erase_earlier``): ask for the
earlier values of an item to go. A person approves it in MVD, always.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import Field

from mvd.core.approvals import Approval, current
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.proposals import Proposal
from mvd.core.web import CallerDep, audit_refusal, perform, person_strong
from mvd.security import actions
from mvd.security.places import Place, Places
from mvd.security.removing import Item
from mvd.security.secrets import RESERVED_MESSAGE, reserved
from mvd.security.vault import VaultNotFound, check_folder


class OneVersion(Item):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")


def _open(core: Core, request: Request, who: Principal, action: str, folder: str) -> None:
    if who.kind is not Kind.PERSON or request.headers.get("authorization") is not None:
        audit_refusal(core, who, action, "earlier values")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "person_only", "message": "earlier values are for a person in the browser"},
        )
    _not_ours(core, who, action, folder)


def _not_ours(core: Core, who: Principal, action: str, folder: str) -> None:
    check_folder(folder)
    if reserved(folder):
        core.audit.append(who.actor, action, "reserved folder", "denied")
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "reserved_folder", "message": RESERVED_MESSAGE}
        )


def _iso(moment: int) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def _asked_at(core: Core, who: Principal, scope: str) -> int:
    """The second in which the question was asked that a person said yes to. What is replaced from
    then on was not part of it. ``perform`` has just used that question up; a call may name another
    one next to it, so of those that fit the oldest counts."""
    context = current()
    named: list[Approval | Proposal | None] = []
    if context is not None:
        named = [
            core.approvals.get(context.approval or ""),
            core.proposals.get(context.proposal or ""),
        ]
    asked = [
        datetime.fromisoformat(one.created_at)
        for one in named
        if one is not None
        and (one.status, one.principal, one.action, one.scope)
        == ("used", who.id, actions.SECRET_ERASE, scope)
    ]
    if not asked:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "a person approves this in MVD first")
    return int(min(asked).timestamp())


def erase_earlier(
    core: Core, who: Principal, places: Places, folder: str, name: str
) -> dict[str, int]:
    """Erase the earlier values of an item for an agent, once a person approved exactly this in
    MVD. Without the right to erase it can only ask (a proposal); an agent cannot approve one, as
    the action is a person's to decide. Only for whoever may replace the value; it hears whether
    there were earlier ones after the yes, not before."""
    action = actions.SECRET_ERASE
    if who.kind is Kind.PERSON and who.via is None:
        audit_refusal(core, who, action, "earlier values")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "in_the_browser", "message": "a person erases one on the page of the item"},
        )
    _not_ours(core, who, action, folder)

    def step(place: Place) -> tuple[int, int]:
        if not core.permissions.allowed(who, actions.SECRET_WRITE, place.scope):
            core.audit.append(who.actor, action, f"{place.scope} earlier values", "denied")
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {actions.SECRET_WRITE}")
        if place.name not in places.vault.names(place.folder):
            raise VaultNotFound("item")

        def run() -> tuple[int, int]:
            places.arrive(who, place)
            return places.vault.erase_versions(*place.address, _asked_at(core, who, place.scope))

        return perform(
            core,
            who,
            action,
            run,
            place.scope,
            detail="erase earlier values",
            outcome_detail=lambda done: f"erased={done[0]} left={done[1]}",
        )

    erased, left = places.at(folder, name, step, HTTPException, needs=False)
    return {"erased": erased, "left": left}


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    reveal: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`; ``reveal`` is
    ``confirm`` that also counts against the values a person may see in a minute."""

    def at(
        who: Principal, body: Item, action: str, detail: str, do: Callable[[Places, Place], Any]
    ) -> Any:
        found = places()

        def step(place: Place) -> Any:
            def run() -> Any:
                found.arrive(who, place)
                return do(found, place)

            return perform(core, who, action, run, place.scope, detail=detail)

        return found.at(body.folder, body.name, step, HTTPException, needs=False)

    @api.post("/secrets/versions")
    def versions(body: Item, who: CallerDep, request: Request) -> dict[str, Any]:
        with errors():
            _open(core, request, who, actions.FOLDER_READ, body.folder)
            kept = at(
                who,
                body,
                actions.FOLDER_READ,
                "earlier values",
                lambda p, one: p.vault.versions(*one.address),
            )
            return {
                "versions": [
                    {"id": v.id, "replaced_at": _iso(v.replaced_at), "until": _iso(v.until)}
                    for v in kept
                ]
            }

    @api.post("/secrets/versions/read")
    def read_version(body: OneVersion, who: CallerDep, request: Request) -> dict[str, str]:
        with errors():
            _open(core, request, who, actions.SECRET_READ, body.folder)
            reveal(request, who)
            value = at(
                who,
                body,
                actions.SECRET_READ,
                f"read earlier value {body.id}",
                lambda p, one: p.vault.version(*one.address, body.id),
            )
            return {"value": value}

    @api.post("/secrets/versions/restore")
    def restore_version(body: OneVersion, who: CallerDep, request: Request) -> dict[str, bool]:
        with errors():
            _open(core, request, who, actions.SECRET_WRITE, body.folder)
            confirm(request, who)
            at(
                who,
                body,
                actions.SECRET_WRITE,
                f"restore earlier value {body.id}",
                lambda p, one: p.vault.bring_back(*one.address, body.id),
            )
            return {"restored": True}

    @api.post("/secrets/versions/erase")
    def erase_version(body: OneVersion, who: CallerDep, request: Request) -> dict[str, bool]:
        with errors():
            _open(core, request, who, actions.SECRET_ERASE, body.folder)
            person_strong(request, who, actions.SECRET_ERASE, "earlier values")
            confirm(request, who)
            place = places().find(body.folder, body.name)
            if not core.permissions.allowed(who, actions.SECRET_ERASE, place.scope):
                # Never as a proposal: it could not show which value it is about.
                audit_refusal(core, who, actions.SECRET_ERASE, "earlier values")
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, f"not allowed: {actions.SECRET_ERASE}"
                )
            at(
                who,
                body,
                actions.SECRET_ERASE,
                f"erase earlier value {body.id}",
                lambda p, one: p.vault.erase_version(*one.address, body.id),
            )
            return {"erased": True}
