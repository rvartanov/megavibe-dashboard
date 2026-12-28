"""Push under ``/api/core/push`` (ADR 0014): a person's own devices and quiet hours, and
sending a message to a person.

A device is added from a signed-in browser of the person themselves (same origin); an agent
or a token never adds one. Sending is the registered action ``core.push.send`` on scope
``principal:<id>``; an urgent message (past the quiet hours) also needs ``core.push.urgent``.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.push import SEND, URGENT, PushError
from mvd.core.sessions import COOKIE
from mvd.core.web import (
    SIGN_IN_AGAIN,
    UNSAFE_METHODS,
    CallerDep,
    audit_refusal,
    core_of,
    page_person,
    perform,
    require_same_origin,
    strong_sign_in,
)


def person_in_browser(request: Request) -> Principal:
    """A person in their own browser session (any age, unlike the fresh session that
    sign-in changes need): never a bearer header, a restricted token or an agent."""
    core = core_of(request)
    if request.headers.get("authorization") is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, SIGN_IN_AGAIN)
    page_person(request)
    sid = request.cookies.get(COOKIE)
    live = core.sessions.lookup(sid) if sid else None
    if live is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign-in required")
    if request.method in UNSAFE_METHODS:
        require_same_origin(request)
    who = live.principal
    if who.restriction is not None or who.assignment is not None or who.kind is not Kind.PERSON:
        raise HTTPException(status.HTTP_403_FORBIDDEN, SIGN_IN_AGAIN)
    return who


PersonDep = Annotated[Principal, Depends(person_in_browser)]


class Keys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=200)
    auth: str = Field(min_length=1, max_length=50)


class NewDevice(BaseModel):
    endpoint: str = Field(min_length=1, max_length=1000)
    keys: Keys
    name: str = Field(default="", max_length=60)
    time_zone: str | None = Field(default=None, max_length=64)


class Quiet(BaseModel):
    quiet_from: str | None = Field(default=None, alias="from", max_length=5)
    quiet_to: str | None = Field(default=None, alias="to", max_length=5)
    time_zone: str = Field(min_length=1, max_length=64)


class Choice(BaseModel):
    event: str = Field(min_length=1, max_length=40)
    way: str = Field(min_length=1, max_length=10)


class Message(BaseModel):
    to: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=1000)
    link: str = Field(default="", max_length=300)
    urgent: bool = False


def _refused(exc: PushError) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


def plan(
    core: Core, who: Principal, scope: str, urgent: bool, send: str = SEND
) -> tuple[str, Mode]:
    """The one action a send is recorded under, and the mode it runs in (``send`` is the
    right to send at all: a push message, or a mail in :mod:`mvd.core.web_mail`).

    An urgent message needs both rights; it is one operation, recorded under
    ``core.push.urgent`` with the stricter mode of the two, so one approval covers it.
    """
    if not urgent:
        return send, Mode.FREE
    base = core.permissions.mode(who, send, scope)
    if base is None:
        core.audit.append(who.actor, send, f"{scope} urgent=1", "denied")
        raise Forbidden(send, scope)
    return URGENT, base


def send_message(
    core: Core, who: Principal, to: str, title: str, text: str, link: str, urgent: bool
) -> dict[str, str]:
    """Check and queue one message (also for the MCP tool). Raises PushError for a bad
    message and :class:`~mvd.core.context.Forbidden` when refused."""
    person = core.push.recipient(to)
    scope = f"principal:{person.id}"
    action, floor = plan(core, who, scope, urgent)
    return core.perform(
        who,
        action,
        lambda: core.push.send(who, person, title, text, link, urgent),
        scope=scope,
        detail=f"urgent={int(urgent)}",
        outcome_detail=lambda r: f"message={r['id'] or '-'} outcome={r['outcome']}",
        at_least=floor,
    )


def routes(api: APIRouter, core: Core) -> None:
    @api.get("/push")
    def push_state(who: CallerDep) -> dict[str, Any]:
        """Whether push works here and the key a browser subscribes with."""
        return {"enabled": core.push.enabled, "public_key": core.push.public_key}

    @api.get("/push/devices")
    def own_devices(who: PersonDep) -> list[dict[str, Any]]:
        return [d.json() for d in core.push.devices(who)]

    @api.post("/push/devices", status_code=201)
    def add_device(body: NewDevice, who: PersonDep, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        if who.lapsed:
            # A device keeps getting messages after this session ended.
            audit_refusal(core, who, "core.push.device", f"principal:{who.id} add")
            raise strong_sign_in()
        try:
            device = core.push.add_device(
                who, body.endpoint, body.keys.p256dh, body.keys.auth, body.name, body.time_zone
            )
        except PushError as exc:
            raise _refused(exc) from None
        core.audit.append(
            who.actor, "core.push.device", f"principal:{who.id} add={device.id}", "ok"
        )
        return device.json()

    @api.delete("/push/devices/{device_id}")
    def remove_device(device_id: str, who: PersonDep, request: Request) -> dict[str, bool]:
        require_same_origin(request)
        removed = core.push.remove_device(who, device_id)
        if removed:
            core.audit.append(
                who.actor, "core.push.device", f"principal:{who.id} remove={device_id}", "ok"
            )
        return {"removed": removed}

    @api.post("/push/devices/{device_id}/test")
    def test_device(device_id: str, who: PersonDep, request: Request) -> dict[str, bool]:
        require_same_origin(request)
        try:
            return {"delivered": core.push.test(who, device_id)}
        except PushError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None

    @api.get("/push/quiet")
    def get_quiet(who: PersonDep) -> dict[str, Any]:
        return core.push.quiet(who)

    @api.put("/push/quiet")
    def put_quiet(body: Quiet, who: PersonDep, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        try:
            return core.push.set_quiet(who, body.quiet_from, body.quiet_to, body.time_zone)
        except PushError as exc:
            raise _refused(exc) from None

    @api.get("/push/choices")
    def get_choices(who: PersonDep) -> list[dict[str, str]]:
        """Per kind of event: push, mail, both or none."""
        return core.push.choices(who)

    @api.put("/push/choices")
    def put_choice(body: Choice, who: PersonDep, request: Request) -> list[dict[str, str]]:
        require_same_origin(request)
        try:
            core.push.set_choice(who, body.event, body.way)
        except PushError as exc:
            raise _refused(exc) from None
        return core.push.choices(who)

    @api.post("/push/send", status_code=202)
    def send(body: Message, who: CallerDep) -> dict[str, str]:
        try:
            person = core.push.recipient(body.to)
        except PushError as exc:
            raise _refused(exc) from None
        scope = f"principal:{person.id}"
        try:
            action, floor = plan(core, who, scope, body.urgent)
        except Forbidden:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {SEND}") from None
        try:
            return perform(
                core,
                who,
                action,
                lambda: core.push.send(who, person, body.title, body.text, body.link, body.urgent),
                scope=scope,
                detail=f"urgent={int(body.urgent)}",
                outcome_detail=lambda r: f"message={r['id'] or '-'} outcome={r['outcome']}",
                at_least=floor,
            )
        except PushError as exc:
            raise _refused(exc) from None
