"""Mail to a person: ``POST /api/core/mail/send`` and the MCP tool ``mail_person``.

The registered action is ``core.mail.send`` on scope ``principal:<id>``; an urgent mail (past
the quiet hours) also needs ``core.push.urgent``, exactly as a push message does. The audit
has ids and the length, never the subject, the text, the link or the address.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from mvd.core.context import Core, Forbidden
from mvd.core.identity import Principal
from mvd.core.outbox import (
    MAX_LINK,
    MAX_SUBJECT,
    MAX_TEXT,
    SEND,
    MailRefused,
    TooManyMails,
    clean,
)
from mvd.core.permissions import Mode
from mvd.core.push import PushError
from mvd.core.web import CallerDep, perform
from mvd.core.web_push import plan


class Mail(BaseModel):
    to: str = Field(min_length=1, max_length=200)
    subject: str = Field(min_length=1, max_length=MAX_SUBJECT)
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    link: str = Field(default="", max_length=MAX_LINK)
    urgent: bool = False


def _send(core: Core, who: Principal, mail: Mail) -> dict[str, str]:
    person = core.push.recipient(mail.to)
    clean(mail.subject, mail.text, mail.link)
    scope = f"principal:{person.id}"
    action, floor = plan(core, who, scope, mail.urgent, SEND)
    works = core.credentials.mail
    held = core.permissions.mode(who, action, scope)
    if held is not None and Mode.APPROVE in (held, floor):
        core.outbox.check(person, works)  # nobody is asked to approve what cannot go

    def run() -> dict[str, str]:
        core.outbox.check(person, works)
        return core.outbox.send(who, person, mail.subject, mail.text, mail.link, mail.urgent)

    return perform(
        core,
        who,
        action,
        run,
        scope=scope,
        detail=f"mail urgent={int(mail.urgent)} length={len(mail.text)}",
        outcome_detail=lambda r: f"message={r['id']}",
        at_least=floor,
    )


def send_mail_to(core: Core, who: Principal, mail: Mail) -> dict[str, str]:
    """Check and queue one mail, for the route and the MCP tool; a refusal is an
    HTTPException, which the MCP server turns into a tool error."""
    try:
        return _send(core, who, mail)
    except TooManyMails as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from None
    except (MailRefused, PushError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except Forbidden as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {exc.action}") from None


def routes(api: APIRouter, core: Core) -> None:
    @api.post("/mail/send", status_code=202)
    def send(body: Mail, who: CallerDep) -> dict[str, str]:
        return send_mail_to(core, who, body)
