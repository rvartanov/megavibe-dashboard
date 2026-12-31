"""Machines and their agents under ``/api/system`` (ADR 0006).

People: ``GET /machines``, ``GET /machines/{name}`` (``system.machine.read``);
``POST /machines``, ``POST /machines/{name}/code``, ``DELETE /machines/{name}``
(``system.machine.manage``, risky). The agent: ``POST /agent/enrol`` with a one-time code (no
token yet), then with its token ``GET /agent/desired`` (``system.agent.poll``) and
``POST /agent/report`` (``system.agent.report``), both scoped to its own machine.
``GET /agent/desired`` also lists the checks the agent measures for monitoring, and
``POST /agent/checks`` takes their results (through ``Core.machine_checks``). ``POST /agent/visits``
takes the visitor totals of the public sites this machine serves (through ``Core.visits``).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.machine_checks import Recorded
from mvd.core.permissions import Mode, strictest
from mvd.core.web import CallerDep, perform, person_strong, require
from mvd.system import actions, inventory, model
from mvd.system.errors import StateError, SystemProblem
from mvd.system.machine_routes import MachineRoutes
from mvd.system.machines import Machines, counts, machine_name, principal_name, scope

MAX_REPORT_BYTES = 256 * 1024
MAX_SMALL_BYTES = 4 * 1024  # a code or a result of a few fields, whatever is escaped in it
MAX_ITEMS = 500
MAX_AHEAD = 10
# What may be announced: a name as the machine reports it, short enough that all of them fit in
# the audit log. A port from 32768 up is known by its program only, so that would cover too much.
AHEAD_NAMES = {
    "service": re.compile(r"(?=.{1,64}\Z)[A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.service"),
    "timer": re.compile(r"(?=.{1,64}\Z)[A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.timer"),
    "container": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"),
    "port": re.compile(r"[1-9][0-9]{0,4}"),
}
MAX_LATE_SECONDS = 7 * 24 * 3600
MAX_TIME = 253_402_300_799  # the last second of the year 9999
Text = Field(max_length=253)
Shape = TypeVar("Shape", bound=BaseModel)


MAX_AWAY_DAYS = 365


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewMachine(Strict):
    name: str = Field(max_length=31)


class Away(Strict):
    days: StrictInt = Field(ge=0, le=MAX_AWAY_DAYS)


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
    not_before: str | None = Field(default=None, max_length=40)
    not_after: str | None = Field(default=None, max_length=40)
    verified: StrictBool | None = None  # against the machine's trust store


class Serve(Strict):
    port: StrictInt = Field(ge=1, le=65535)
    target: str = Field(max_length=200)
    funnel: StrictBool = False


class Running(Strict):
    name: str = Text
    state: str = Field(max_length=40)


class Container(Running):
    image: str = Field(max_length=200)


class App(Strict):
    name: str = Field(max_length=63)
    version: str | None = Field(default=None, max_length=64)


class Inventory(Strict):
    """Names, states and versions; None for a part the agent could not read."""

    services: list[Running] | None = Field(default=None, max_length=MAX_ITEMS)
    timers: list[Running] | None = Field(default=None, max_length=MAX_ITEMS)
    containers: list[Container] | None = Field(default=None, max_length=MAX_ITEMS)
    apps: list[App] = Field(default_factory=list, max_length=MAX_ITEMS)


class ErrorKind(Strict):
    """A kind of error: a fingerprint, never the text."""

    id: str = Field(pattern=r"^([0-9a-f]{12}|other)$")
    first: StrictInt = Field(ge=0, le=MAX_TIME)
    last: StrictInt = Field(ge=0, le=MAX_TIME)
    count: StrictInt = Field(ge=0)


class Errors(Strict):
    service: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,130}$")
    day: StrictInt = Field(ge=0)
    week: StrictInt = Field(ge=0)
    jump_at: StrictInt | None = Field(default=None, ge=0, le=MAX_TIME)
    kinds: list[ErrorKind] = Field(default_factory=list, max_length=50)


class Seen(Strict):
    kind: str = Field(pattern=r"^(service|timer|container|port|error)$")
    name: str = Field(min_length=1, max_length=253)


def _may_announce(item: Seen) -> bool:
    pattern = AHEAD_NAMES.get(item.kind)
    if pattern is None or not pattern.fullmatch(item.name):
        return False
    return item.kind != "port" or int(item.name) < inventory.CHANCE_PORTS


class Expected(Strict):
    items: list[Seen] = Field(min_length=1, max_length=MAX_ITEMS)
    ahead: StrictBool = False  # they are not there yet, and may come within a day

    @model_validator(mode="after")
    def _announced(self) -> Expected:
        """An announcement is short and exact: it is about what somebody is about to start."""
        if self.ahead and (
            len(self.items) > MAX_AHEAD or not all(_may_announce(i) for i in self.items)
        ):
            raise ValueError(f"ahead takes at most {MAX_AHEAD} exact names, and no errors")
        return self


class Report(Strict):
    version: str = Field(max_length=40)
    caddy: Caddy | None = None
    # None: could not be read. An older agent sends an empty list then.
    listeners: list[Listener] | None = Field(default=None, max_length=MAX_ITEMS)
    listeners_own_only: StrictBool = False
    certificates: list[Certificate] = Field(default_factory=list, max_length=MAX_ITEMS)
    tailscale: list[Serve] = Field(default_factory=list, max_length=MAX_ITEMS)
    inventory: Inventory | None = None  # an older agent does not send it
    errors: list[Errors] | None = Field(default=None, max_length=MAX_ITEMS)


class RouteFields(Strict):
    id: str | None = Field(default=None, max_length=32)
    domain: str = Text
    path: str = Field(default="/", max_length=600)
    port: StrictInt
    transport: str = Field(default="http", max_length=10)
    access: str = Field(max_length=20)
    edge_port: StrictInt | None = None


class MachineChange(Strict):
    action: str = Field(pattern="^(save_route|remove_route|rollback)$")
    route: RouteFields | None = None
    route_id: str | None = Field(default=None, max_length=32)
    revision: StrictInt = Field(ge=0)


class MachineApply(MachineChange):
    plan_id: str = Field(max_length=64)
    acknowledge_public: StrictBool = False
    acknowledge_handwritten: StrictBool = False
    acknowledge_wildcard: StrictBool = False


class Applied(Strict):
    revision: StrictInt = Field(ge=0)
    ok: StrictBool
    code: str | None = Field(default=None, pattern="^[a-z_]{1,40}$")


class CheckResult(Strict):
    check: str = Field(max_length=63)
    status: str = Field(pattern="^(healthy|degraded|failed|unknown)$")
    summary_en: str = Field(max_length=500)
    summary_nl: str = Field(max_length=500)
    metrics: dict[str, float] = Field(default_factory=dict, max_length=50)
    facts: dict[str, StrictBool | StrictInt | float | str] = Field(
        default_factory=dict, max_length=50
    )


class CheckResults(Strict):
    results: list[CheckResult] = Field(min_length=1, max_length=100)


class LateResult(CheckResult):
    age_seconds: StrictInt = Field(ge=0, le=MAX_LATE_SECONDS)


class LateResults(Strict):
    results: list[LateResult] = Field(min_length=1, max_length=100)


Count = Annotated[StrictInt, Field(ge=0, le=10**9)]
TopKind = Literal["page", "referrer", "search", "country", "device", "browser", "download", "error"]
TopName = Annotated[str, Field(min_length=1, max_length=130)]


class SiteDay(Strict):
    """The totals of one site on one day; nothing about one visitor."""

    site: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{2,251}[a-z0-9]$")
    visitors: Count
    views: Count
    downloads: Count
    bots: Count
    own: Count
    tops: dict[TopKind, Annotated[list[tuple[TopName, Count]], Field(max_length=100)]]


class VisitDay(Strict):
    day: date
    sites: list[SiteDay] = Field(min_length=1, max_length=20)


class HomeDevice(Strict):
    mac: str = Field(pattern=r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
    address: str = Field(max_length=15)
    ago: StrictInt = Field(ge=0, le=10**9)
    name: str | None = Field(default=None, min_length=1, max_length=80)


class HomeDevices(Strict):
    devices: list[HomeDevice] = Field(max_length=300)


def _change(body: MachineChange) -> model.Change:
    route = None if body.route is None else body.route.model_dump()
    return model.Change(body.action, route, body.route_id)


def mark_expected(
    core: Core, errors: Any, who: Principal, name: str, body: Expected
) -> dict[str, Any]:
    """Say that something new on a machine belongs there, for the page and the tool alike."""
    with errors():
        valid = machine_name(name)
        items = [(item.kind, item.name) for item in body.items]
        done: dict[str, Any] = perform(
            core,
            who,
            actions.INVENTORY_EXPECT,
            lambda: inventory.Inventory(core).expect(
                Machines(core).get(valid)["name"], items, ahead=body.ahead
            ),
            scope=scope(valid),
            detail=f"machine={valid} items={len(items)}" + (" ahead" if body.ahead else ""),
            outcome_detail=lambda d: (
                f"machine={valid} marked={d['marked']}"
                # By name: what was announced shows nowhere else.
                + (f" announced={', '.join(d['announced'])}" if d["announced"] else "")
            ),
        )
    for topic in done.pop("settled"):
        core.events.publish(f"system.{topic}.settled", who.actor, {"machine": valid})
    return done


def routes(api: APIRouter, core: Core, errors: Any) -> None:
    """Add the machine routes to the system router; ``errors`` turns problems into HTTP."""
    machines = Machines(core)
    wanted = MachineRoutes(core)
    seen_before = inventory.Inventory(core)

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
        """The machines the caller may see: a role can hold the right on some of them only."""
        with errors():
            seen = [
                m
                for m in machines.all()
                if core.permissions.allowed(who, actions.MACHINE_READ, scope(m["name"]))
            ]
            if not seen and actions.MACHINE_READ not in core.permissions.allowed_actions(who):
                # Refused and audited.
                perform(core, who, actions.MACHINE_READ, lambda: None)
            return seen

    @api.get("/machines/{name}")
    def read_machine(name: str, who: CallerDep) -> dict[str, Any]:
        with errors():
            valid = machine_name(name)
            return perform(
                core,
                who,
                actions.MACHINE_READ,
                lambda: {**machines.get(valid), "new": seen_before.new(valid)},
                scope=scope(valid),
            )

    @api.post("/machines/{name}/expected")
    def expect(name: str, body: Expected, request: Request, who: CallerDep) -> dict[str, Any]:
        with errors():
            person_strong(request, who, actions.INVENTORY_EXPECT, f"expected {machine_name(name)}")
        return mark_expected(core, errors, who, name, body)

    @api.post("/machines", status_code=status.HTTP_201_CREATED)
    def create_machine(body: NewMachine, who: CallerDep, request: Request) -> dict[str, str]:
        person_strong(request, who, actions.MACHINE_MANAGE, "create")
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
    def new_code(name: str, who: CallerDep, request: Request) -> dict[str, str]:
        person_strong(request, who, actions.MACHINE_MANAGE, f"code {name}")
        with errors():
            return perform(
                core,
                who,
                actions.MACHINE_MANAGE,
                lambda: machines.new_code(name),
                detail="code",
                outcome_detail=lambda made: f"machine={made['machine']}",
            )

    @api.put("/machines/{name}/away")
    def set_away(name: str, body: Away, who: CallerDep) -> dict[str, int]:
        with errors():
            valid = machine_name(name)
            perform(
                core,
                who,
                actions.MACHINE_MANAGE,
                lambda: machines.set_away(valid, body.days),
                detail=f"machine={valid} away_days={body.days}",
            )
        return {"away_days": body.days}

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
    def enrol(body: EnrolBody) -> dict[str, Any]:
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
            found = wanted.desired(name)
            checks = core.machine_checks
            home = core.home_devices
            return {
                **found,
                "checks": checks.wanted(name) if checks else [],
                "devices": home.ask(name) if home else [],
            }

        with errors():
            return perform(core, who, actions.AGENT_POLL, run, scope=scope(name))

    @api.post("/agent/applied")
    def agent_applied(who: CallerDep, body: AppliedBody) -> dict[str, Any]:
        name = own_machine(who)
        with errors():
            done: dict[str, Any] = perform(
                core,
                who,
                actions.AGENT_REPORT,
                lambda: wanted.applied(name, body.revision, body.ok, body.code),
                scope=scope(name),
                detail=f"applied revision={body.revision} ok={body.ok}",
            )
        if done["changed"]:
            # For whoever watches the estate (the Concierge's cases, ADR 0009).
            event = "system.routes.applied" if body.ok else "system.routes.apply_failed"
            data = {"machine": name, "revision": body.revision, "code": done["code"]}
            core.events.publish(event, who.actor, data)
        return done

    @api.get("/machines/{name}/routes")
    def machine_routes(name: str, who: CallerDep) -> dict[str, Any]:
        with errors():
            valid = machine_name(name)
            return perform(
                core, who, actions.ROUTE_READ, lambda: wanted.read(valid), scope=scope(valid)
            )

    @api.post("/machines/{name}/routes/preview")
    def preview_machine(name: str, body: MachineChange, who: CallerDep) -> dict[str, Any]:
        with errors():
            valid = machine_name(name)
            return perform(
                core,
                who,
                actions.ROUTE_PREVIEW,
                lambda: wanted.plan(valid, _change(body), body.revision),
                scope=scope(valid),
            )

    @api.post("/machines/{name}/routes/apply")
    def apply_machine(name: str, body: MachineApply, who: CallerDep) -> dict[str, Any]:
        with errors():
            valid = machine_name(name)
            base = actions.ROUTE_ROLLBACK if body.action == "rollback" else actions.ROUTE_APPLY
            if not core.permissions.allowed(who, base, scope(valid)):
                # Refused and audited before anything about the machine is read.
                perform(core, who, base, lambda: None, scope=scope(valid))
            found = wanted.plan(valid, _change(body), body.revision)
            if found["handwritten"] and not body.acknowledge_handwritten:
                raise StateError("acknowledge_handwritten")
            if found["wildcards"] and not body.acknowledge_wildcard:
                raise StateError("acknowledge_wildcard")
            action, floor = base, Mode.FREE
            if found["public"]:
                if not body.acknowledge_public:
                    raise StateError("acknowledge_public")
                # One change, one decision (as for the built-in routes): a public change is
                # recorded under publish with the stricter mode of both, so one approval by
                # someone who holds publish covers it. The base action must be held too.
                action = actions.ROUTE_PUBLISH
                modes = (core.permissions.mode(who, m, scope(valid)) for m in (base, action))
                floor = strictest([m for m in modes if m is not None])
            return perform(
                core,
                who,
                action,
                lambda: wanted.apply(valid, _change(body), body.revision, body.plan_id, who.actor),
                scope=scope(valid),
                at_least=floor,
                detail=f"revision={body.revision}",
                outcome_detail=lambda done: f"revision={done['revision']}",
            )

    @api.post("/machines/{name}/routes/resume")
    def resume_machine(name: str, request: Request, who: CallerDep) -> dict[str, Any]:
        with errors():
            valid = machine_name(name)
            person_strong(request, who, actions.ROUTE_APPLY, f"resume {valid}")
            done: dict[str, Any] = perform(
                core,
                who,
                actions.ROUTE_APPLY,
                lambda: wanted.resume(valid),
                scope=scope(valid),
                detail="resume",
            )
        core.events.publish("system.routes.resumed", who.actor, {"machine": valid})
        return done

    def store_checks(who: Principal, name: str, body: CheckResults) -> dict[str, Any]:
        port = core.machine_checks
        if port is None:
            return {"answers": {r.check: "unknown_check" for r in body.results}}
        results = [r.model_dump() for r in body.results]

        def run() -> Recorded:
            with core.store.unit():
                machines.seen(name, None)
                return port.record(name, results)

        with errors():
            if port.news(name, results):
                bad = sum(1 for r in body.results if r.status != "healthy")
                done = perform(
                    core,
                    who,
                    actions.AGENT_REPORT,
                    run,
                    scope=scope(name),
                    detail=f"checks={len(results)} not_healthy={bad}",
                    outcome_detail=_stored,
                )
            else:
                # The same as last time: stored, but not a change, so it is not audited.
                done = perform(core, who, actions.AGENT_POLL, run, scope=scope(name))
        done.after(who.actor)  # events, after the commit
        return {"answers": done.answers}

    @api.post("/agent/checks")
    async def agent_checks(request: Request, who: CallerDep) -> dict[str, Any]:
        name = own_machine(who)
        try:
            body = CheckResults.model_validate_json(await _limited(request))
        except ValueError:
            raise _invalid() from None
        # In a worker thread: event handlers may take a moment.
        return await run_in_threadpool(store_checks, who, name, body)

    @api.post("/agent/checks/late")
    async def late_checks(request: Request, who: CallerDep) -> dict[str, int]:
        """What the agent measured while MVD could not be reached: history, no incidents."""
        name = own_machine(who)
        try:
            body = LateResults.model_validate_json(await _limited(request))
        except ValueError:
            raise _invalid() from None

        def run() -> int:
            port = core.machine_checks
            if port is None:
                return 0
            with core.store.unit():
                return port.record_late(name, [r.model_dump() for r in body.results])

        def store_late() -> int:
            with errors():
                stored: int = perform(
                    core,
                    who,
                    actions.AGENT_REPORT,
                    run,
                    scope=scope(name),
                    detail=f"late_checks={len(body.results)}",
                    outcome_detail=lambda stored: f"stored={stored}",
                )
                return stored

        return {"stored": await run_in_threadpool(store_late)}

    @api.post("/agent/visits")
    async def visits(request: Request, who: CallerDep) -> dict[str, int]:
        """Totals per site and day; sent again whenever they grew, so this is not audited."""
        name = own_machine(who)
        try:
            body = VisitDay.model_validate_json(await _limited(request))
        except ValueError:
            raise _invalid() from None
        port = core.visits
        if port is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "nobody keeps visitor counts here")

        def store() -> int:
            with errors():
                require(core, who, actions.AGENT_REPORT, scope(name))
                sites = [s.model_dump() for s in body.sites]
                try:
                    stored: int = perform(
                        core,
                        who,
                        actions.AGENT_POLL,
                        lambda: port.record(name, body.day, sites),
                        scope=scope(name),
                    )
                except ValueError:
                    raise _invalid() from None
                return stored

        return {"stored": await run_in_threadpool(store)}

    @api.post("/agent/devices")
    async def home_devices(request: Request, who: CallerDep) -> dict[str, int]:
        """What is on the machine's own network. Not audited: a line would say when somebody's
        phone was at home."""
        name = own_machine(who)
        try:
            body = HomeDevices.model_validate_json(await _limited(request))
        except ValueError:
            raise _invalid() from None
        port = core.home_devices
        if port is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "nobody keeps a list of devices here")

        def store() -> int:
            with errors():
                require(core, who, actions.AGENT_REPORT, scope(name))
                found = [d.model_dump() for d in body.devices]
                try:
                    stored: int = perform(
                        core,
                        who,
                        actions.AGENT_POLL,
                        lambda: port.record(name, found),
                        scope=scope(name),
                    )
                except ValueError:
                    raise _invalid() from None
                return stored

        return {"stored": await run_in_threadpool(store)}

    @api.post("/agent/report")
    async def report(request: Request, who: CallerDep) -> dict[str, Any]:
        name = own_machine(who)
        raw = await _limited(request)
        try:
            body = Report.model_validate_json(raw)
        except ValueError:
            raise _invalid() from None
        data = body.model_dump()
        seen = counts(data)
        found: dict[str, dict[str, Any]] = {}

        def alive() -> dict[str, Any]:
            if not machines.only_alive(name, data):
                return {**store(), "changed": False}
            # Quiet, or every open page would read its lists again for each sign of life.
            with core.store.unit(), core.store.quiet():
                return {**store(), "changed": False}

        def store() -> dict[str, Any]:
            changed = machines.report(name, data)
            found.update(seen_before.update(name, data))
            return {"stored": True, "changed": changed}

        with errors():
            if machines.unchanged(name, data):
                # Nothing but counts and states differ: a sign of life, so it is not audited.
                # It needs the right to report all the same.
                require(core, who, actions.AGENT_REPORT, scope(name))
                done: dict[str, Any] = perform(
                    core,
                    who,
                    actions.AGENT_POLL,
                    alive,
                    scope=scope(name),
                )
            else:
                done = perform(
                    core,
                    who,
                    actions.AGENT_REPORT,
                    store,
                    scope=scope(name),
                    detail=" ".join(f"{k}={v}" for k, v in seen.items()),
                    outcome_detail=lambda done: f"changed={done['changed']}",
                )
        # For whoever watches the estate (the Concierge's cases, ADR 0009).
        for topic, part in found.items():
            if part["untold"]:
                news = {"machine": name, **part["untold"][0], "count": part["new"]}
                if not core.events.publish(f"system.{topic}.new", who.actor, news).failed:
                    seen_before.told(name, part["untold"])  # otherwise with the next report
            elif part["cleared"]:
                core.events.publish(f"system.{topic}.settled", who.actor, {"machine": name})
        return done


def _stored(done: Recorded) -> str:
    """For the audit: how many results were refused, and what happened to incidents."""
    refused = sum(1 for answer in done.answers.values() if answer != "ok")
    return f"refused={refused} events={','.join(done.events)}"


async def _limited(request: Request, limit: int = MAX_REPORT_BYTES) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _invalid()
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > limit:
            raise _invalid()  # stop reading at the limit, also for a streamed body
    return bytes(raw)


def _invalid() -> HTTPException:
    return HTTPException(
        status.HTTP_400_BAD_REQUEST,
        {"code": "report_invalid", "message": "report has an unknown shape", "reason": ""},
    )


def _small(shape: type[Shape]) -> Callable[[Request], Awaitable[Shape]]:
    """The body as ``shape``, read no further than a small limit."""

    async def read(request: Request) -> Shape:
        try:
            return shape.model_validate_json(await _limited(request, MAX_SMALL_BYTES))
        except ValueError:
            raise _invalid() from None

    return read


EnrolBody = Annotated[Enrol, Depends(_small(Enrol))]
AppliedBody = Annotated[Applied, Depends(_small(Applied))]
