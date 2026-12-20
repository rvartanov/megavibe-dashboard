"""A person's own password and authenticator under ``/api/core/account`` (ADR 0010).

Only the person, in a fresh full browser session, changes them; every change is audited
without secrets and ends the person's other password sessions. Signing in with them lives
next to the other sign-in calls in :mod:`mvd.core.web`.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.credentials import PASSWORD_MAX, CredentialError
from mvd.core.sessions import COOKIE
from mvd.core.web import BrowserDep, CallerDep


class NewPassword(BaseModel):
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class Code(BaseModel):
    code: str = Field(min_length=1, max_length=20)


def _refused(exc: CredentialError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


def routes(api: APIRouter, core: Core) -> None:
    def done(who: Any, action: str, detail: str = "") -> None:
        core.audit.append(who.actor, action, f"principal:{who.id}{detail}", "ok")

    @api.get("/account/sign-in")
    def sign_in_methods(who: CallerDep) -> dict[str, Any]:
        try:
            found = core.credentials.status(who)
        except CredentialError as exc:
            raise _refused(exc) from None
        return {"password": found.password, "totp": found.totp, "totp_setup": found.totp_setup}

    @api.put("/account/password")
    def set_password(body: NewPassword, who: BrowserDep, request: Request) -> dict[str, bool]:
        try:
            core.credentials.set_password(who, body.password, request.cookies.get(COOKIE))
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.password.set")
        return {"set": True}

    @api.delete("/account/password")
    def remove_password(who: BrowserDep, request: Request) -> dict[str, bool]:
        try:
            core.credentials.remove_password(who, request.cookies.get(COOKIE))
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.password.remove")
        return {"removed": True}

    @api.post("/account/totp")
    def begin_totp(who: BrowserDep) -> dict[str, str]:
        try:
            secret, uri = core.credentials.totp_begin(who)
        except CredentialError as exc:
            raise _refused(exc) from None
        return {"secret": secret, "uri": uri}

    @api.post("/account/totp/confirm")
    def confirm_totp(body: Code, who: BrowserDep, request: Request) -> dict[str, bool]:
        try:
            core.credentials.totp_confirm(who, body.code, request.cookies.get(COOKIE))
        except CredentialError as exc:
            core.audit.append(who.actor, "core.totp.add", f"principal:{who.id}", "failed")
            raise _refused(exc) from None
        done(who, "core.totp.add")
        return {"confirmed": True}

    @api.delete("/account/totp")
    def remove_totp(who: BrowserDep, request: Request) -> dict[str, bool]:
        try:
            core.credentials.totp_remove(who, request.cookies.get(COOKIE))
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.totp.remove")
        return {"removed": True}
