"""A person's own password, authenticator and mail address under ``/api/core/account``
(ADR 0010).

Only the person, in a fresh full browser session, changes them; every change is audited
without secrets, ends the person's other password sessions and sends a security notice to
the confirmed mail address (and to the old one when the address changes), plus a push when
the person has a device for it. Signing in with
them lives next to the other sign-in calls in :mod:`mvd.core.web`.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.credentials import (
    PASSWORD_MAX,
    CredentialError,
    LastMethodError,
    LastSecondStepError,
)
from mvd.core.language import set_language
from mvd.core.sessions import COOKIE
from mvd.core.web import LANGUAGE_SET, CallerDep, MethodDep, method_notice, send_mail
from mvd.core.web_push import PersonDep


class NewPassword(BaseModel):
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class Code(BaseModel):
    code: str = Field(min_length=1, max_length=20)


class Address(BaseModel):
    address: str = Field(min_length=3, max_length=254)


class Language(BaseModel):
    # None: follow the browser.
    language: Literal["nl", "en"] | None


def _refused(exc: CredentialError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


def routes(api: APIRouter, core: Core) -> None:
    def done(
        who: Any, action: str, background: BackgroundTasks, also: str = "", detail: str = ""
    ) -> None:
        core.audit.append(who.actor, action, f"principal:{who.id}{detail}", "ok")
        method_notice(core, who, action, background, also)

    def denied(who: Any, action: str, why: str) -> None:
        """A method that has to stay: refused, so no notice, but it is in the audit log."""
        core.audit.append(who.actor, action, f"principal:{who.id} {why}", "denied")

    @api.get("/account/sign-in")
    def sign_in_methods(who: CallerDep) -> dict[str, Any]:
        try:
            found = core.credentials.status(who)
        except CredentialError as exc:
            raise _refused(exc) from None
        return {
            "passkeys": core.credentials.methods(who.id)["passkeys"],
            "password": found.password,
            "password_last": found.password_last,
            "totp": found.totp,
            "totp_setup": found.totp_setup,
            "email": found.email,
            "email_pending": found.email_pending,
            "mail": core.credentials.mail,
        }

    @api.put("/account/language")
    def put_language(body: Language, who: PersonDep) -> dict[str, str | None]:
        """A preference, not a sign-in method: any browser session of the person will do."""
        with core.store.atomic():
            set_language(core.store, who, body.language)
            chosen = body.language or "browser"
            core.audit.append(who.actor, LANGUAGE_SET, f"principal:{who.id} {chosen}", "ok")
        return {"language": body.language}

    @api.put("/account/password")
    def set_password(
        body: NewPassword, who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            core.credentials.set_password(who, body.password, request.cookies.get(COOKIE))
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.password.set", background)
        return {"set": True}

    @api.delete("/account/password")
    def remove_password(
        who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            core.credentials.remove_password(who, request.cookies.get(COOKIE))
        except LastMethodError as exc:
            denied(who, "core.password.remove", "last-method")
            raise _refused(exc) from None
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.password.remove", background)
        return {"removed": True}

    @api.post("/account/totp")
    def begin_totp(who: MethodDep) -> dict[str, str]:
        try:
            secret, uri = core.credentials.totp_begin(who)
        except CredentialError as exc:
            raise _refused(exc) from None
        return {"secret": secret, "uri": uri}

    @api.post("/account/totp/confirm")
    def confirm_totp(
        body: Code, who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            replaced = core.credentials.totp_confirm(who, body.code, request.cookies.get(COOKIE))
        except CredentialError as exc:
            action = "core.totp.replace" if core.credentials.status(who).totp else "core.totp.add"
            core.audit.append(who.actor, action, f"principal:{who.id}", "failed")
            raise _refused(exc) from None
        done(who, "core.totp.replace" if replaced else "core.totp.add", background)
        return {"confirmed": True}

    @api.delete("/account/totp")
    def remove_totp(
        who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            core.credentials.totp_remove(who, request.cookies.get(COOKIE))
        except LastSecondStepError as exc:
            denied(who, "core.totp.remove", "last-second-step")
            raise _refused(exc) from None
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.totp.remove", background)
        return {"removed": True}

    @api.put("/account/email", status_code=202)
    def begin_email(body: Address, who: MethodDep, background: BackgroundTasks) -> dict[str, bool]:
        try:
            address, code = core.credentials.email_begin(who, body.address)
        except CredentialError as exc:
            raise _refused(exc) from None
        background.add_task(send_mail, core, address, "mail.confirm", code=code)
        return {"sent": True}

    @api.post("/account/email/confirm")
    def confirm_email(
        body: Code, who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            old = core.credentials.email_confirm(who, body.code, request.cookies.get(COOKIE))
        except CredentialError as exc:
            core.audit.append(who.actor, "core.email.set", f"principal:{who.id}", "failed")
            raise _refused(exc) from None
        done(who, "core.email.set", background, also=old)
        return {"confirmed": True}

    @api.delete("/account/email")
    def remove_email(
        who: MethodDep, request: Request, background: BackgroundTasks
    ) -> dict[str, bool]:
        try:
            old = core.credentials.email_remove(who, request.cookies.get(COOKIE))
        except LastSecondStepError as exc:
            denied(who, "core.email.remove", "last-second-step")
            raise _refused(exc) from None
        except CredentialError as exc:
            raise _refused(exc) from None
        done(who, "core.email.remove", background, also=old)
        return {"removed": True}
