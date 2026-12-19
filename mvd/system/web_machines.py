"""Machines and their agents under ``/api/system`` (ADR 0006).

People: ``GET /machines``, ``GET /machines/{name}`` (``system.machine.read``);
``POST /machines``, ``POST /machines/{name}/code``, ``DELETE /machines/{name}``
(``system.machine.manage``, risky). The agent: ``POST /agent/enrol`` with a one-time code (no
token yet), then with its token ``GET /agent/desired`` (``system.agent.poll``) and
``POST /agent/report`` (``system.agent.report``), both scoped to its own machine.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.web import CallerDep, perform
from mvd.system import actions
from mvd.system.errors import SystemProblem
from mvd.system.machines import Machines, counts, machine_name, principal_name, scope

MAX_REPORT_BYTES = 256 * 1024
MAX_ITEMS = 500
Text = Field(max_length=253)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewMachine(Strict):
    name: str = Field(max_length=31)


class Enrol(Strict):
    machine: str = Field(max_length=31)
    code: str = Field(max_length=128)
    version: str = Field(max_length=40)


class Site(Strict):
    host: str = Text
    managed: StrictBool = False
    upstreams: list[str] = Field(default_factory=list, max_length=20)


class Caddy(Strict):
    version: str | None = Field(default=None, max_length=80)
    sites: list[Site] = Field(default_factory=list, max_length=MAX_ITEMS)


class Listener(Strict):
    bind: str = Field(max_length=64)
    port: StrictInt = Field(ge=1, le=65535)
    process: str | None = Field(default=None, max_length=64)


class Certificate(Strict):
    host: str = Text
    issuer: str | None = Field(default=None, max_length=200)
    not_after: str | None = Field(default=None, max_length=40)


class Serve(Strict):
    port: StrictInt = Field(ge=1, le=65535)
    target: str = Field(max_length=200)
    funnel: StrictBool = False


class Report(Strict):
    version: str = Field(max_length=40)
    caddy: Caddy | None = None
    listeners: list[Listener] = Field(default_factory=list, max_length=MAX_ITEMS)
    certificates: list[Certificate] = Field(default_factory=list, max_length=MAX_ITEMS)
    tailscale: list[Serve] = Field(default_factory=list, max_length=MAX_ITEMS)


def routes(api: APIRouter, core: Core, errors: Any) -> None:
    """Add the machine routes to the system router; ``errors`` turns problems into HTTP."""
    machines = Machines(core)

    def own_machine(who: Principal) -> str:
        name = machines.by_principal(who.id)
        if name is None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "not_a_machine", "message": "not a machine agent", "reason": ""},
            )
        return name

    @api.get("/machines")
    def list_machines(who: CallerDep) -> list[dict[str, Any]]:
        with errors():
            return perform(core, who, actions.MACHINE_READ, machines.all)

    @api.get("/machines/{name}")
    def read_machine(name: str, who: CallerDep) -> dict[str, Any]:
        with errors():
            return perform(core, who, actions.MACHINE_READ, lambda: machines.get(name))

    @api.post("/machines", status_code=status.HTTP_201_CREATED)
    def create_machine(body: NewMachine, who: CallerDep) -> dict[str, str]:
        with errors():
            return perform(
                core,
                who,
                actions.MACHINE_MANAGE,
                lambda: machines.create(body.name, who),
                detail="create",
                outcome_detail=lambda made: f"machine={made['machine']}",
            )

    @api.post("/machines/{name}/code")
    def new_code(name: str, who: CallerDep) -> dict[str, str]:
        with errors():
            return perform(
                core,
                who,
                actions.MACHINE_MANAGE,
                lambda: machines.new_code(name),
                detail="code",
                outcome_detail=lambda made: f"machine={made['machine']}",
            )

    @api.delete("/machines/{name}")
    def remove_machine(name: str, who: CallerDep) -> dict[str, bool]:
        def run() -> dict[str, bool]:
            machines.remove(name)
            return {"removed": True}

        with errors():
            valid = machine_name(name)  # checked before it goes into the audit entry
            return perform(
                core,
                who,
                actions.MACHINE_MANAGE,
                run,
                detail="remove",
                outcome_detail=lambda _: f"machine={valid}",
            )

    @api.post("/agent/enrol")
    def enrol(body: Enrol) -> dict[str, Any]:
        try:
            # The code, the token, the revocation of earlier tokens and the audit entry
            # commit together or not at all.
            with core.store.atomic():
                machine, token, revoked = machines.enrol(body.machine, body.code, body.version)
                agent = core.identities.by_name(principal_name(machine))
                actor = agent.actor if agent is not None else principal_name(machine)
                core.audit.append(actor, "system.machine.enrol", f"revoked={revoked}", "ok")
        except SystemProblem as exc:
            # One answer for a wrong, used or expired code and an unknown machine.
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                {"code": exc.code, "message": str(exc), "reason": ""},
            ) from None
        return {"machine": machine, "token": token, "scope": scope(machine)}

    @api.get("/agent/desired")
    def desired(who: CallerDep, version: str | None = None) -> dict[str, Any]:
        name = own_machine(who)
        if version is not None and len(version) > 40:
            version = None

        def run() -> dict[str, Any]:
            machines.seen(name, version)
            # Managed routes per machine come with the next step of ADR 0006.
            return {"machine": name, "revision": 0, "routes": []}

        with errors():
            return perform(core, who, actions.AGENT_POLL, run, scope=scope(name))

    @api.post("/agent/report")
    async def report(request: Request, who: CallerDep) -> dict[str, Any]:
        name = own_machine(who)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_REPORT_BYTES:
            raise _invalid()
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_REPORT_BYTES:
                raise _invalid()  # stop reading at the limit, also for a streamed body
        try:
            body = Report.model_validate_json(bytes(raw))
        except ValueError:
            raise _invalid() from None
        data = body.model_dump()
        seen = counts(data)
        if machines.unchanged(name, data):
            # The same as last time: a sign of life, not a change, so it is not audited.
            def alive() -> dict[str, Any]:
                machines.seen(name, data["version"])
                return {"stored": True, "changed": False}

            with errors():
                return perform(core, who, actions.AGENT_POLL, alive, scope=scope(name))

        def run() -> dict[str, Any]:
            changed = machines.report(name, data)
            return {"stored": True, "changed": changed}

        with errors():
            return perform(
                core,
                who,
                actions.AGENT_REPORT,
                run,
                scope=scope(name),
                detail=" ".join(f"{k}={v}" for k, v in seen.items()),
                outcome_detail=lambda done: f"changed={done['changed']}",
            )


def _invalid() -> HTTPException:
    return HTTPException(
        status.HTTP_400_BAD_REQUEST,
        {"code": "report_invalid", "message": "report has an unknown shape", "reason": ""},
    )
