"""``/api/core/account/devices``: where a person is signed in now, and ending it there.

Only for the person themselves, in a browser session that came from a passkey, a password with
a second step or a one-time link, of any age: a lost phone must be put out at once, also from
a device that was only remembered. A pasted token does not see or end the others.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.sessions import COOKIE, Method
from mvd.core.web import STRONGER_SIGN_IN, core_of
from mvd.core.web_push import person_in_browser

END = "core.session.end"


def _owner(request: Request) -> Principal:
    who = person_in_browser(request)
    live = core_of(request).sessions.lookup(request.cookies.get(COOKIE) or "")
    if live is None or (live.method is Method.SECRET and not live.by_link):
        raise HTTPException(status.HTTP_403_FORBIDDEN, STRONGER_SIGN_IN)
    return who


OwnerDep = Annotated[Principal, Depends(_owner)]


def routes(api: APIRouter, core: Core) -> None:
    @api.get("/account/devices")
    def devices(who: OwnerDep, request: Request) -> dict[str, Any]:
        found = core.sessions.devices(who, request.cookies.get(COOKIE) or "")
        return {
            "devices": [
                {
                    "id": d.ref,
                    "device": d.name,
                    "started_at": d.started_at,
                    "last_seen_at": d.last_seen_at,
                    "expires_at": d.expires_at,
                    "remembered": d.remembered,
                    "current": d.current,
                }
                for d in found
            ]
        }

    @api.delete("/account/devices/{ref}")
    def end_device(ref: str, who: OwnerDep) -> dict[str, bool]:
        """Sign out one device. Your own current one too; its cookie then no longer works."""
        ended = core.sessions.end_device(who, ref)
        if not ended:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such device")
        core.audit.append(who.actor, END, "one device", "ok")
        return {"ended": True}

    @api.delete("/account/devices")
    def end_others(who: OwnerDep, request: Request) -> dict[str, int]:
        """Sign out everywhere except here."""
        ended = core.sessions.end_others(who, request.cookies.get(COOKIE) or "")
        core.audit.append(who.actor, END, f"other devices count={ended}", "ok")
        return {"ended": ended}
