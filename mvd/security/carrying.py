"""The vault as an encrypted file for a person to keep (ADR 0026), under ``/api/security``.

``POST /export`` gives a KeePass file (:mod:`mvd.security.kdbx`), sealed with a passphrase of the
person's choice that is stored nowhere. It has a right of its own, ``security.vault.export``, and
takes only items whose value the person may read freely as well; the answer says how many of the
ones they see are not in it. Earlier values, the bin and the folder ``mvd/`` never are. Each item
in it is a line in the audit log.

There is no route to import: the page reads the file of a password manager itself and adds the
items that were chosen one by one (``mvd/ui/static/vault_carry.js``), so that file never leaves
the browser.
"""

from __future__ import annotations

import base64
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.web import CallerDep, audit_refusal, perform
from mvd.security import actions, kdbx
from mvd.security.actions import item_scope
from mvd.security.looking import visible
from mvd.security.places import Places
from mvd.security.vault import VaultError, VaultNotFound

SHORTEST = 16  # characters of the passphrase: the file can be guessed at for years
LONGEST = 256


def usable(body: object) -> str:
    passphrase = body.get("passphrase") if isinstance(body, dict) else None
    if (
        not isinstance(passphrase, str)
        or not SHORTEST <= len(passphrase) <= LONGEST
        or any("\ud800" <= c <= "\udfff" for c in passphrase)
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            {
                "code": "passphrase",
                "message": f"the passphrase is a text of {SHORTEST} to {LONGEST} characters",
            },
        )
    return passphrase


def export(
    core: Core, who: Principal, places: Places, passphrase: str, now: datetime
) -> dict[str, Any]:
    seen = visible(places, who)
    chosen = []
    for folder, name in seen:
        scope = item_scope(folder, places.vault.item_mark(folder, name))
        # Not where a read asks first or is reported: that is about one item, not all at once.
        if all(
            core.permissions.mode(who, action, scope) is Mode.FREE
            for action in (actions.VAULT_EXPORT, actions.SECRET_READ)
        ):
            chosen.append((folder, name, scope))
    if not chosen:
        audit_refusal(core, who, actions.VAULT_EXPORT, "nothing to export")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "nothing_to_export", "message": "there is no item that you may export"},
        )

    def entry(folder: str, name: str) -> kdbx.Entry:
        facts, _ = places.vault.details(folder, name)
        value, notes = places.vault.get(folder, name), places.vault.notes(folder, name)
        return kdbx.Entry(folder, name, value, facts, notes)

    entries, unreadable = [], []
    for folder, name, scope in chosen:
        step = partial(entry, folder, name)
        try:
            entries.append(perform(core, who, actions.VAULT_EXPORT, step, scope, detail="export"))
        except (
            VaultError,
            VaultNotFound,
        ):  # damaged, or moved a moment ago: the others still come along
            unreadable.append({"folder": folder, "name": name})
    if not entries:
        raise VaultError("no item can be read")
    day = now.date().isoformat()
    return {
        "file": base64.b64encode(kdbx.seal(entries, passphrase, f"MVD {day}", now)).decode("ascii"),
        "name": f"vault-{day}.kdbx",
        "items": len(entries),
        "left_out": len(seen) - len(chosen),
        "unreadable": unreadable,
    }


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`."""
    one_at_a_time = threading.Lock()  # sealing takes memory on purpose

    @api.post("/export")
    def export_vault(
        # Any form: the framework's own refusal of another one repeats what was sent.
        body: Annotated[Any, Body()],
        who: CallerDep,
        request: Request,
    ) -> dict[str, Any]:
        if who.kind is not Kind.PERSON or request.headers.get("authorization") is not None:
            audit_refusal(core, who, actions.VAULT_EXPORT, "the vault as a file")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "person_only", "message": "this file is for a person in the browser"},
            )
        confirm(request, who)
        passphrase = usable(body)
        if not one_at_a_time.acquire(blocking=False):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "another export is being made",
                headers={"Retry-After": "30"},
            )
        try:
            with errors():
                return export(core, who, places(), passphrase, datetime.now(UTC))
        finally:
            one_at_a_time.release()
