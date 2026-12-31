"""The API under ``/api/system``. Every route goes through ``perform``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.paths import InsecurePathError
from mvd.core.permissions import Mode, strictest
from mvd.core.tools import Tool
from mvd.core.web import CallerDep, perform, require
from mvd.system import (
    actions,
    certificates,
    machine_tools,
    page_tools,
    web_dns,
    web_machines,
    web_orders,
    web_sessions,
)
from mvd.system.dns import SharedDns
from mvd.system.errors import RouteError, RuntimeFailure, StateError, SystemProblem
from mvd.system.machines import scope as machine_scope
from mvd.system.model import Change
from mvd.system.orders import SharedOrders
from mvd.system.service import Applied, Hooks, Plan, Service, Settings, SharedService, route_effects

# How a problem code is told over HTTP. Input problems are 400, the rest of the known ones 409.
STATUS = {
    "runtime_down": 503,
    "restore_failed": 503,
    "settings_invalid": 503,
    "caddy_rejected": 400,
    "public_not_enabled": 400,
    "domain_unknown": 404,
    "route_unknown": 404,
    "machine_unknown": 404,
    "order_key_unusable": 503,
    "order_role_only": 403,
    "order_not_allowed_there": 403,
    "order_hidden_parameter": 400,
    "stop_by_person": 403,
    "order_unknown": 404,
    "order_action_unknown": 404,
    "order_parameters_invalid": 400,
    "dns_unavailable": 502,
    "dns_settings_invalid": 503,
    "dns_unknown_zone": 404,
    "dns_apply_incomplete": 502,
    "dns_outcome_unknown": 502,
    "dns_lock_unusable": 503,
    "dns_not_configured": 409,
}


def problem(exc: SystemProblem) -> HTTPException:
    code = STATUS.get(exc.code, 400 if isinstance(exc, RouteError) else 409)
    return HTTPException(code, {"code": exc.code, "message": str(exc), "reason": exc.detail})


@contextmanager
def _errors() -> Iterator[None]:
    """Domain problems as HTTP answers with a code the interface translates."""
    try:
        yield
    except SystemProblem as exc:
        raise problem(exc) from None
    except (OSError, InsecurePathError):
        # The system directory or a socket cannot be used: the runtime is not available.
        raise problem(RuntimeFailure("runtime_down")) from None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RouteBody(Strict):
    id: str | None = Field(default=None, max_length=32)
    domain: str = Field(max_length=253)
    path: str = Field(default="/", max_length=255)
    port: StrictInt
    transport: str = Field(default="http", max_length=8)
    access: str = Field(max_length=16)
    edge_port: StrictInt | None = None


class PreviewBody(Strict):
    action: Literal["save_route", "remove_route", "rollback"]
    revision: StrictInt
    route: RouteBody | None = None
    route_id: str | None = Field(default=None, max_length=32)


class ApplyBody(Strict):
    action: Literal["save_route", "remove_route"]
    revision: StrictInt
    route: RouteBody | None = None
    route_id: str | None = Field(default=None, max_length=32)
    plan_id: str | None = Field(default=None, max_length=64)
    acknowledge_public: bool = False


class RollbackBody(Strict):
    revision: StrictInt
    plan_id: str | None = Field(default=None, max_length=64)
    acknowledge_public: bool = False


class AbandonBody(Strict):
    acknowledge: bool = False


class DomainBody(Strict):
    domain: str = Field(max_length=253)
    mode: Literal["existing", "new"]


def _change(action: str, route: RouteBody | None, route_id: str | None) -> Change:
    values = route.model_dump() if route else None
    return Change(action, values, route_id)


def _need(core: Core, who: Principal, action: str) -> None:
    """Refuse (and record the refusal) when the caller does not hold ``action``, and apply
    its mode (approval or report) before anything changes, whatever action the later
    steps are recorded under."""
    require(core, who, action)


def router(
    core: Core,
    settings: Settings | None = None,
    shared: SharedService | None = None,
    dns: SharedDns | None = None,
    orders: SharedOrders | None = None,
) -> APIRouter:
    api = APIRouter()
    held = shared or SharedService(settings)

    def service() -> Service:
        return held.get(core)

    def hooks(who: Principal, base: str, acknowledge: bool = True) -> Hooks:
        def authorize(plan: Plan) -> None:
            # One change, one decision: a public change is recorded under publish and
            # carries the stricter mode of the base action and publish, so one approval
            # (by someone who holds publish) or one report covers it.
            if plan.public and not acknowledge:
                # The service asks for the confirmation next; only refuse what is not allowed.
                if not core.permissions.allowed(who, actions.ROUTE_PUBLISH):
                    perform(core, who, actions.ROUTE_PUBLISH, lambda: None)
                return
            action = actions.ROUTE_PUBLISH if plan.public else base
            own = core.permissions.mode(who, action)
            floor = strictest([m for m in (core.permissions.mode(who, base), own) if m is not None])
            # The started and result steps report under ``action`` by themselves; only an
            # approval, or a report that ``action`` would not make, needs a step here.
            if floor is Mode.APPROVE or (floor is Mode.REPORT and own is Mode.FREE):
                require(
                    core,
                    who,
                    action,
                    at_least=floor,
                    detail=f"revision={plan.old.revision} authorized" + route_effects(plan)[:600],
                )

        def audited(plan: Plan, run: Callable[[], Applied]) -> Applied:
            action = actions.ROUTE_PUBLISH if plan.public else base
            return perform(
                core,
                who,
                action,
                run,
                detail=f"revision={plan.old.revision}",
                outcome_detail=lambda done: (
                    f"revision={done.revision} routes={done.routes} public={done.public}".lower()
                    + route_effects(plan)
                ),
            )

        def started(plan: Plan, record: Callable[[], None]) -> None:
            # The intent and its audit entry commit together, before anything outside changes
            # (the same two-step pattern as a started monitoring run).
            action = actions.ROUTE_PUBLISH if plan.public else base
            perform(
                core,
                who,
                action,
                record,
                detail=f"revision={plan.old.revision} started" + route_effects(plan)[:800],
            )

        def failed(plan: Plan, code: str) -> None:
            action = actions.ROUTE_PUBLISH if plan.public else base
            core.audit.append(
                who.actor, action, f"system revision={plan.old.revision} {code}", "failed"
            )

        return Hooks(authorize, started, audited, failed)

    def applied(
        who: Principal,
        base: str,
        change: Change,
        revision: int,
        plan_id: str | None,
        acknowledge: bool,
    ) -> dict[str, Any]:
        if not core.permissions.allowed(who, base):
            perform(core, who, base, lambda: None)  # records the refusal and answers 403
        with _errors():
            done = service().apply(
                change,
                revision,
                plan=plan_id,
                acknowledge=acknowledge,
                actor=who.actor,
                hooks=hooks(who, base, acknowledge),
            )
        return {"revision": done.revision, "routes": done.routes, "public": done.public}

    def looked(who: Principal, look: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """The gate and its line in the log first: ``look`` asks Caddy, Tailscale or the kernel,
        which may take long, and nothing outside MVD ever holds the store."""
        perform(core, who, actions.ROUTE_PREVIEW, lambda: None, detail="started")
        try:
            return look()
        except Exception:
            core.audit.append(who.actor, actions.ROUTE_PREVIEW, "system", "failed")
            raise

    @api.get("/status")
    def read_status(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.ROUTE_READ, service().status)

    @api.get("/routes")
    def read_routes(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.ROUTE_READ, service().routes)

    @api.get("/discovery")
    def read_discovery(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return looked(who, service().discovery)

    @api.post("/routes/preview")
    def preview(body: PreviewBody, who: CallerDep) -> dict[str, Any]:
        change = _change(body.action, body.route, body.route_id)

        def run() -> dict[str, Any]:
            return service().plan(change, body.revision).to_json()

        with _errors():
            return looked(who, run)

    @api.post("/routes/apply")
    def apply(body: ApplyBody, who: CallerDep) -> dict[str, Any]:
        change = _change(body.action, body.route, body.route_id)
        return applied(
            who, actions.ROUTE_APPLY, change, body.revision, body.plan_id, body.acknowledge_public
        )

    @api.post("/routes/rollback")
    def rollback(body: RollbackBody, who: CallerDep) -> dict[str, Any]:
        return applied(
            who,
            actions.ROUTE_ROLLBACK,
            Change("rollback"),
            body.revision,
            body.plan_id,
            body.acknowledge_public,
        )

    @api.post("/recheck")
    def recheck(who: CallerDep) -> dict[str, Any]:
        _need(core, who, actions.ROUTE_RECHECK)
        # Audited before anything outside changes (the same two steps as an apply).
        perform(core, who, actions.ROUTE_RECHECK, lambda: None, detail="started")
        with _errors():
            try:
                done = service().recheck()
            except SystemProblem as exc:
                core.audit.append(
                    who.actor, actions.ROUTE_RECHECK, f"system recheck {exc.code}", "failed"
                )
                raise
        return perform(
            core,
            who,
            actions.ROUTE_RECHECK,
            lambda: done,
            outcome_detail=lambda d: f"paused={d['paused']}",
        )

    @api.post("/intents/{intent_id}/abandon")
    def abandon(intent_id: int, body: AbandonBody, who: CallerDep) -> dict[str, Any]:
        _need(core, who, actions.INTENT_ABANDON)
        if not body.acknowledge:
            raise problem(StateError("acknowledge_abandon"))

        def audit(detail: str, mark: Callable[[], None]) -> None:
            perform(core, who, actions.INTENT_ABANDON, mark, detail=detail)

        with _errors():
            return service().abandon(intent_id, audit)

    @api.get("/domains")
    def read_domains(who: CallerDep) -> list[dict[str, str]]:
        with _errors():
            return perform(core, who, actions.DOMAIN_READ, service().domains)

    @api.post("/domains")
    def save_domain(body: DomainBody, who: CallerDep) -> dict[str, str]:
        with _errors():
            return perform(
                core,
                who,
                actions.DOMAIN_MANAGE,
                lambda: service().save_domain(body.domain, body.mode),
                detail="save",
                outcome_detail=lambda done: f"mode={done['mode']}",
            )

    @api.delete("/domains/{name}")
    def remove_domain(name: str, who: CallerDep) -> dict[str, bool]:
        def run() -> dict[str, bool]:
            service().remove_domain(name)
            return {"removed": True}

        with _errors():
            return perform(core, who, actions.DOMAIN_MANAGE, run, detail="remove")

    @api.get("/certificates")
    def read_certificates(who: CallerDep) -> list[dict[str, Any]]:
        with _errors():
            # What a machine serves shows only to who may read that machine.
            def seen(machine: str) -> bool:
                return core.permissions.allowed(who, actions.MACHINE_READ, machine_scope(machine))

            def run() -> list[dict[str, Any]]:
                own = [{**c, "machine": None} for c in service().certificates()]
                reported = [
                    c
                    for c in certificates.of_machines(core.store, datetime.now(UTC))
                    if seen(c["machine"])
                ]
                return certificates.soonest_first([*own, *reported])

            return perform(core, who, actions.CERTIFICATE_READ, run)

    web_dns.routes(api, core, _errors, dns or SharedDns())
    web_machines.routes(api, core, _errors)
    given = (orders or SharedOrders()).get(core)
    web_orders.routes(api, core, _errors, given)
    web_sessions.routes(api, core, _errors, given)
    return api


def tools(core: Core, dns: SharedDns, orders: SharedOrders, api: APIRouter) -> list[Tool]:
    """The domain's MCP tools: DNS changes for the Concierge (ADR 0006 decision 6), orders for
    machines (ADR 0016 decision 9), and what the pages do through ``api``."""
    return [
        *web_dns.tools(core, _errors, dns),
        *machine_tools.tools(core, _errors, orders.get(core)),
        *page_tools.tools(core, _errors, api),
    ]
