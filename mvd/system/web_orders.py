"""Orders for machines under ``/api/system`` (ADR 0016 step 2).

A role: ``GET /machines/{name}/access`` (what the machine allows), ``POST /machines/{name}/orders``
(``system.machine.actions`` or ``system.machine.sudo``, as the machine's action file says),
``GET /orders/{id}`` and ``POST /orders/{id}/stop`` for its own orders. The log:
``GET /machines/{name}/orders`` (``system.session.read``). Everyone who sees the machines:
``POST /stop-all``; starting again (``DELETE /stop-all``) is a person's decision.

The agent, with its own token and for its own machine: ``POST /agent/access``,
``POST /agent/journal`` (once a day),
``POST /agent/orders/claim`` (waits up to 25 seconds), ``POST /agent/orders/{number}/taken`` and
``POST /agent/orders/{number}/result``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import timedelta
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError

from mvd.core.approvals import SECRET_KEY
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Grant, HolderGrant, Mode
from mvd.core.web import CallerDep, caller, perform, person_strong
from mvd.system import actions
from mvd.system.errors import RouteError, StateError
from mvd.system.machines import Machines, machine_name, scope
from mvd.system.orders import (
    LOST,
    MAX_REASON,
    RUNNING,
    SECRET_VALUE,
    WAITING,
    Orders,
    Result,
    iso,
)

DIGEST = "^[0-9a-f]{64}$"
SMALL_NAME = "^[a-z][a-z0-9_-]{0,62}$"
MAX_OUTPUT = 256 * 1024
MAX_RESULT_BYTES = 400 * 1024
# The courier takes 1 MiB from the runner, and the piece of 64 KiB it was reading.
MAX_ACCESS_BYTES = 1100 * 1024
MAX_JOURNAL_BYTES = 128 * 1024  # 5000 numbers of 16 digits
AGENT_WAIT = 25
RESULT_WAIT = 50
LOOK_EVERY = 1.0
JOURNAL_AGE = 2 * 3600  # seconds; the machine makes the list every five minutes


Shape = TypeVar("Shape", bound=BaseModel)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewOrder(Strict):
    action: str = Field(pattern=SMALL_NAME)
    parameters: dict[str, StrictStr] = Field(default_factory=dict, max_length=64)
    reason: str = Field(min_length=1, max_length=MAX_REASON)


class RoleThere(Strict):
    allow: list[Literal["actions", "ssh", "sudo", "root"]] = Field(max_length=4)
    max_minutes: StrictInt = Field(ge=1, le=60)
    # Every agent with this role has its own folder there, and this many commands at once.
    at_once: StrictInt | None = Field(default=None, ge=1, le=8)


class ParameterThere(Strict):
    values: list[Annotated[str, Field(max_length=200)]] | None = Field(default=None, max_length=200)
    characters: str | None = Field(default=None, max_length=200)
    max_length: StrictInt | None = Field(default=None, ge=1, le=200)


class ActionThere(Strict):
    name: str = Field(pattern=SMALL_NAME)
    digest: str = Field(pattern=DIGEST)
    right: Literal["actions", "sudo"]
    seconds: StrictInt = Field(ge=1, le=3600)
    parameters: dict[Annotated[str, Field(pattern=SMALL_NAME)], ParameterThere] = Field(
        max_length=64
    )


class Access(Strict):
    policy: str = Field(pattern=DIGEST)
    roles: dict[Annotated[str, Field(pattern="^[a-z0-9][a-z0-9-]{0,62}$")], RoleThere] = Field(
        max_length=50
    )
    actions: list[ActionThere] = Field(max_length=200)


class AccessReport(Strict):
    access: Access | None  # None: this machine has no runner (any more)


class ResultReport(Strict):
    status: Literal["done", "refused", "failed", "timeout", "stopped"]
    code: str | None = Field(default=None, pattern="^[a-z_]{1,40}$")
    exit_code: StrictInt | None = Field(default=None, ge=-255, le=255)
    output: str = Field(default="", max_length=(MAX_OUTPUT * 4) // 3 + 4)  # base64
    truncated: StrictBool = False
    output_size: StrictInt = Field(default=0, ge=0, le=2**53)
    output_digest: str | None = Field(default=None, pattern=DIGEST)


class JournalReport(Strict):
    since: StrictInt = Field(ge=0, le=2**40)
    until: StrictInt = Field(ge=0, le=2**40)
    now: StrictInt = Field(ge=0, le=2**40)  # by the clock of the machine
    numbers: list[Annotated[StrictInt, Field(ge=1, le=2**53)]] = Field(max_length=5000)


def _invalid() -> HTTPException:
    return HTTPException(
        status.HTTP_400_BAD_REQUEST,
        {"code": "report_invalid", "message": "report has an unknown shape", "reason": ""},
    )


async def _body(request: Request, limit: int = MAX_RESULT_BYTES) -> bytes:
    """The body, read no further than the limit."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > limit:
            raise _invalid()
    return bytes(raw)


def _report(shape: type[Shape], limit: int) -> Callable[[Request], Awaitable[Shape]]:
    """The body as ``shape``, read no further than the limit."""

    async def read(request: Request) -> Shape:
        try:
            return shape.model_validate_json(await _body(request, limit))
        except ValueError:
            raise _invalid() from None

    return read


AccessBody = Annotated[AccessReport, Depends(_report(AccessReport, MAX_ACCESS_BYTES))]
JournalBody = Annotated[JournalReport, Depends(_report(JournalReport, MAX_JOURNAL_BYTES))]


def give(core: Core, held: Orders, who: Principal, name: str, body: NewOrder) -> dict[str, Any]:
    """Put an order in line, for the page and the MCP tool alike."""
    on = scope(machine_name(name))
    # Which right it takes is the machine's to say; only who sees the machine learns it.
    right = perform(
        core, who, actions.MACHINE_READ, lambda: held.right_of(name, body.action), scope=on
    )
    if core.permissions.mode(who, right, on) is Mode.APPROVE:
        # Nobody is asked to approve what could not be ordered anyway.
        held.check(who, name, body.action, body.parameters, right)
        if any(SECRET_KEY.search(p) for p in body.parameters) or any(
            SECRET_VALUE.search(v) for v in (body.reason, *body.parameters.values())
        ):
            # Masked for the approver, or a secret shown to them.
            raise RouteError("order_hidden_parameter")
    made = perform(
        core,
        who,
        right,
        lambda: held.ask(who, name, body.action, body.parameters, body.reason, right),
        scope=on,
        detail=f"asked action={body.action}",
        outcome_detail=lambda row: f"order={row['id']}",
    )
    return held.shown(made)


def stop_own(core: Core, held: Orders, who: Principal, order: str) -> dict[str, Any]:
    """Whoever gave an order may always stop it, also when the right has ended since."""
    row = held.own(who, order)
    with core.store.atomic():
        held.stop(row)
        core.audit.append(
            who.actor,
            actions.MACHINE_STOP,
            f"{scope(row['machine'])} order={row['id']}",
            "ok",
        )
    return held.shown(held.own(who, order))


def _by_name(grants: Iterable[Grant | HolderGrant]) -> bool:
    # For all machines: one for a single machine says nothing about the others.
    return any(g.pattern == actions.MACHINE_STOP and g.scope is None for g in grants)


def may_stop(core: Core, who: Principal, right: str, on: str | None) -> bool:
    """For the pages about rights: whether :func:`stop_every` lets ``who`` go on. ``who`` can be
    somebody made up who has one role."""
    if who.via or who.standing:
        return False
    grants = core.permissions.effective_grants(who)
    role = core.roles.role_by_name(who.role) if who.role else None
    if role is not None:
        grants += core.permissions.holder_grants(role.holder)
    # It stops every machine, so a right for one of them does nothing.
    everywhere = core.permissions.grants_mode(grants, right, None) is not None
    return everywhere and (who.kind is Kind.PERSON or _by_name(grants))


def stop_every(core: Core, held: Orders, who: Principal) -> dict[str, int]:
    """Stop all orders on all machines; nothing new until a person starts again."""

    def run() -> dict[str, int]:
        # The role templates give this to every person who sees the machines. An assistant
        # needs it by name: only a person can start everything again (ADR 0016 decision 11).
        # An agent that acts for a person is not that person here.
        by_name = _by_name(core.permissions.effective_grants(who))
        if who.via or who.standing or (who.kind is not Kind.PERSON and not by_name):
            raise StateError("stop_by_person")
        return held.stop_all(who)

    done = perform(
        core,
        who,
        actions.MACHINE_STOP,
        run,
        detail="all",
        outcome_detail=lambda n: f"waiting={n['waiting']} running={n['running']}",
    )
    core.events.publish("system.machines.stopped", who.actor, dict(done))
    return done


def routes(api: APIRouter, core: Core, errors: Any, orders: Orders | None = None) -> None:
    """Add the order routes to the system router."""
    held = orders or Orders(core)
    machines = Machines(core)

    def own_machine(who: Principal) -> str:
        name = machines.by_principal(who.id)
        if name is None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "not_a_machine", "message": "not a machine agent", "reason": ""},
            )
        return name

    # -- a role ---------------------------------------------------------------------------

    @api.get("/machines/{name}/access")
    def access(name: str, who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            machines.get(name)
            return {"access": held.access(name), "stopped": held.stopped() is not None}

        with errors():
            return perform(core, who, actions.MACHINE_READ, run, scope=scope(machine_name(name)))

    @api.post("/machines/{name}/orders", status_code=status.HTTP_201_CREATED)
    def order(name: str, body: NewOrder, who: CallerDep) -> dict[str, Any]:
        with errors():
            return give(core, held, who, name, body)

    @api.get("/orders/{order_id}")
    async def follow(
        order_id: str,
        who: CallerDep,
        request: Request,
        wait: Annotated[int, Query(ge=0, le=RESULT_WAIT)] = 0,
    ) -> dict[str, Any]:
        """The caller's own order; ``wait`` holds the answer until it has ended."""

        def look() -> dict[str, Any]:
            with errors():
                return held.own(who, order_id)

        until = time.monotonic() + wait
        row = await run_in_threadpool(look)
        while row["status"] in (WAITING, RUNNING) and time.monotonic() < until:
            await asyncio.sleep(LOOK_EVERY)
            row = await run_in_threadpool(look)
        # The right to look is checked at the end: it may have ended during the wait.
        live = await run_in_threadpool(caller, request)

        def answer() -> dict[str, Any]:
            with errors():
                return perform(
                    core,
                    live,
                    actions.MACHINE_READ,
                    lambda: held.shown(held.own(live, order_id), output=True),
                    scope=scope(row["machine"]),
                )

        return await run_in_threadpool(answer)

    @api.post("/orders/{order_id}/stop")
    def stop_one(order_id: str, who: CallerDep) -> dict[str, Any]:
        with errors():
            return stop_own(core, held, who, order_id)

    @api.get("/machines/{name}/orders")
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
                lambda: held.log(name, before, limit),
                scope=scope(machine_name(name)),
            )

    # -- everyone -------------------------------------------------------------------------

    @api.get("/stop-all")
    def stopped(who: CallerDep) -> dict[str, Any]:
        return perform(core, who, actions.MACHINE_READ, lambda: {"stopped": held.stopped()})

    @api.post("/stop-all")
    def stop_all(who: CallerDep) -> dict[str, int]:
        with errors():
            return stop_every(core, held, who)

    @api.delete("/stop-all")
    def start_again(request: Request, who: CallerDep) -> dict[str, bool]:
        person_strong(request, who, actions.MACHINE_RESUME, "all")
        done = perform(
            core, who, actions.MACHINE_RESUME, lambda: {"resumed": held.resume()}, detail="all"
        )
        core.events.publish("system.machines.resumed", who.actor, {})
        return done

    @api.get("/order-key")
    def order_key(who: CallerDep) -> dict[str, str]:
        """The public half, for ``/etc/mvd-agent/order-key.pub`` on a machine."""
        with errors():
            return perform(core, who, actions.MACHINE_READ, lambda: {"key": held.key.public()})

    # -- the agent ------------------------------------------------------------------------

    @api.post("/agent/access")
    def report_access(who: CallerDep, body: AccessBody) -> dict[str, bool]:
        name = own_machine(who)
        found = None if body.access is None else body.access.model_dump(exclude_none=True)
        with errors():
            if held.same_access(name, found):
                return perform(
                    core, who, actions.AGENT_POLL, lambda: {"changed": False}, scope=scope(name)
                )

            def run() -> dict[str, bool]:
                held.save_access(name, found)
                return {"changed": True}

            count = 0 if found is None else len(found["actions"])
            return perform(
                core,
                who,
                actions.AGENT_REPORT,
                run,
                scope=scope(name),
                detail=f"access runner={found is not None} actions={count}",
            )

    @api.post("/agent/journal")
    def journal(who: CallerDep, body: JournalBody) -> dict[str, int]:
        """The orders that ran, by the machine's own journal, compared with the log here."""
        name = own_machine(who)
        if not body.since <= body.until <= body.now or body.now - body.until > JOURNAL_AGE:
            raise _invalid()
        # In the time of this server, which the log is kept in.
        now = held.now()
        try:
            since, until = (
                now - timedelta(seconds=body.now - at) for at in (body.since, body.until)
            )
        except OverflowError:  # a clock that is centuries off
            raise _invalid() from None
        found = perform(
            core,
            who,
            actions.AGENT_REPORT,
            lambda: held.compare(name, since, until, body.numbers)._asdict(),
            scope=scope(name),
            detail=f"journal orders={len(body.numbers)} since={iso(since)}",
            outcome_detail=lambda n: " ".join(f"{name}={len(n[name])}" for name in n),
        )
        counts = {kind: len(numbers) for kind, numbers in found.items()}
        core.events.publish("system.orders.compared", who.actor, {"machine": name})
        held.tell_differences(core, who.actor)
        return counts

    @api.post("/agent/orders/claim")
    async def claim(
        request: Request,
        who: CallerDep,
        wait: Annotated[int, Query(ge=0, le=AGENT_WAIT)] = AGENT_WAIT,
        full: bool = False,
    ) -> dict[str, Any]:
        """The next order, signed, and the numbers of orders to stop. ``full``: only the
        latter, from a machine that has no room for another order now."""
        name = await run_in_threadpool(own_machine, who)
        until = time.monotonic() + wait
        while not await run_in_threadpool(held.pending, name, full=full):
            if time.monotonic() >= until:
                break
            await asyncio.sleep(LOOK_EVERY)
        # Whether anybody still listens cannot be seen here (the app's middleware hides it), so
        # an order counts as delivered only after ``taken``.

        def run() -> dict[str, Any]:
            # The token again: it may have been taken back during the wait.
            live = caller(request)
            with errors():
                key = held.key.load()  # no key, no claim
                payload, stop = perform(
                    core,
                    live,
                    actions.AGENT_POLL,
                    lambda: held.claim(name, full=full),
                    scope=scope(name),
                )
                # Recorded and committed; only now is there something a machine would obey.
                signed = None if payload is None else held.key.sign(key, payload)
            return {"order": signed, "stop": stop}

        return await run_in_threadpool(run)

    @api.post("/agent/orders/{number}/taken")
    def taken(number: Annotated[int, PathParam(ge=1, le=2**53)], who: CallerDep) -> dict[str, bool]:
        """The agent has the order; without this it is offered again."""
        name = own_machine(who)
        with errors():
            return perform(
                core,
                who,
                actions.AGENT_POLL,
                lambda: {"taken": held.taken(name, number)},
                scope=scope(name),
            )

    @api.post("/agent/orders/{number}/result")
    async def result(
        number: Annotated[int, PathParam(ge=1, le=2**53)], request: Request, who: CallerDep
    ) -> dict[str, bool]:
        raw = await _body(request)
        try:
            body = ResultReport.model_validate_json(raw)
            output = base64.b64decode(body.output, validate=True)
        except (ValidationError, binascii.Error, ValueError):
            raise _invalid() from None
        if len(output) > MAX_OUTPUT:
            raise _invalid()
        found = Result(
            status=body.status,
            code=body.code,
            exit_code=body.exit_code,
            output=output,
            truncated=body.truncated,
            output_size=body.output_size,
            output_digest=body.output_digest,
        )

        def run() -> dict[str, bool]:
            name = own_machine(who)
            with errors():
                order = held.numbered(name, number)
                repeated = body.status == "refused" and body.code == "order_repeated"
                if repeated or order["status"] not in (RUNNING, LOST):
                    # The runner saw this number before (an offer that did arrive), or the
                    # result is known: nothing to record.
                    def known() -> dict[str, bool]:
                        held.taken(name, number)
                        return {"stored": False}

                    return perform(core, who, actions.AGENT_POLL, known, scope=scope(name))
                return perform(
                    core,
                    who,
                    actions.AGENT_REPORT,
                    lambda: {"stored": held.finish(name, number, found)},
                    scope=scope(name),
                    detail=f"order={order['id']} {body.status} exit={body.exit_code}",
                )

        return await run_in_threadpool(run)
