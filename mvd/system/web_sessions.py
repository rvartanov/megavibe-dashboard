"""Sessions on machines under ``/api/system`` (ADR 0016 step 4).

A role: ``POST /machines/{name}/sessions`` (``system.machine.ssh`` or ``system.machine.root``),
and for its own session ``POST /machine-sessions/{id}/commands`` and
``POST /machine-sessions/{id}/close``. A command is an order: its result is at ``/orders/{id}``.
The log: ``GET /machines/{name}/sessions`` (``system.session.read``).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, status
from pydantic import Field, StrictInt

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode
from mvd.core.web import CallerDep, perform, strong_sign_in
from mvd.system import actions
from mvd.system.errors import RouteError
from mvd.system.machine_sessions import MAX_COMMAND, MAX_MINUTES, MAX_SECONDS, RIGHTS, Sessions
from mvd.system.machines import machine_name, scope
from mvd.system.orders import MAX_REASON, SECRET_VALUE, Orders
from mvd.system.web_orders import Strict


class NewSession(Strict):
    right: Literal["ssh", "root"]
    minutes: StrictInt = Field(default=30, ge=1, le=MAX_MINUTES)
    reason: str = Field(min_length=1, max_length=MAX_REASON)


class NewCommand(Strict):
    command: str = Field(min_length=1, max_length=MAX_COMMAND)
    seconds: StrictInt = Field(default=600, ge=1, le=MAX_SECONDS)


def open_session(
    core: Core, sessions: Sessions, who: Principal, name: str, body: NewSession
) -> dict[str, Any]:
    """Open a session, for the page and the MCP tool alike."""
    on = scope(machine_name(name))
    right = RIGHTS[body.right]
    if core.permissions.mode(who, right, on) is Mode.APPROVE:
        # Nobody is asked to approve what could not be opened anyway.
        sessions.check(who, name, body.right, body.minutes)
        if SECRET_VALUE.search(body.reason):
            raise RouteError("order_hidden_parameter")
    made = perform(
        core,
        who,
        right,
        lambda: sessions.open(who, name, body.right, body.minutes, body.reason),
        scope=on,
        detail=f"session minutes={body.minutes}",
        outcome_detail=lambda row: f"session={row['id']}",
    )
    return sessions.shown(made)


def run_command(
    core: Core, sessions: Sessions, orders: Orders, who: Principal, session: str, body: NewCommand
) -> dict[str, Any]:
    """Give a command in an own session."""
    found = sessions.own(who, session)
    if who.lapsed:
        raise strong_sign_in()
    return perform(
        core,
        who,
        actions.MACHINE_READ,
        lambda: orders.shown(sessions.run(who, session, body.command, body.seconds)),
        scope=scope(found["machine"]),
    )


def routes(api: APIRouter, core: Core, errors: Any, orders: Orders) -> None:
    sessions = Sessions(core, orders)

    @api.post("/machines/{name}/sessions", status_code=status.HTTP_201_CREATED)
    def opened(name: str, body: NewSession, who: CallerDep) -> dict[str, Any]:
        with errors():
            return open_session(core, sessions, who, name, body)

    @api.post("/machine-sessions/{session}/commands", status_code=status.HTTP_201_CREATED)
    def command(session: str, body: NewCommand, who: CallerDep) -> dict[str, Any]:
        with errors():
            return run_command(core, sessions, orders, who, session, body)

    @api.post("/machine-sessions/{session}/close")
    def close(session: str, who: CallerDep) -> dict[str, Any]:
        """Whoever opened a session may always end it."""
        with errors():
            return sessions.shown(sessions.close(who, session))

    @api.get("/machines/{name}/sessions")
    def log(
        name: str,
        who: CallerDep,
        before: Annotated[str | None, Query(max_length=40)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[dict[str, Any]]:
        with errors():
            return perform(
                core,
                who,
                actions.SESSION_READ,
                lambda: sessions.log(name, before, limit),
                scope=scope(machine_name(name)),
            )
