"""The API under ``/api/monitoring``. Every route goes through ``perform``."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.tools import Tool, ToolError
from mvd.core.web import CallerDep, bad_request, browser_session, perform
from mvd.monitoring import actions
from mvd.monitoring.catalog import AlreadyInDatabase, OtherList
from mvd.monitoring.model import MAX_BODY_BYTES, ObservationError
from mvd.monitoring.registry import ID_RE, RegistryError, dump
from mvd.monitoring.runner import Outcome
from mvd.monitoring.service import (
    AlreadyClosed,
    BadTimezone,
    Batch,
    Busy,
    Delivery,
    NotConfigured,
    NotPushCheck,
    Service,
    Settings,
    TooSoon,
    UnknownCheck,
    UnknownIncident,
    UnknownSystem,
)

_CHECK_ID = re.compile(ID_RE.pattern)


class RunBody(BaseModel):
    # One check to run now, even if it is not due; none runs everything that is due.
    check: str | None = Field(default=None, max_length=63)


class CloseBody(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


def _outcome_json(outcome: Outcome) -> dict[str, Any]:
    return {
        "check": outcome.check.id,
        "status": outcome.observation.status.value,
        "summary": {"en": outcome.observation.summary_en, "nl": outcome.observation.summary_nl},
        "events": [e.value for e in outcome.events],
        "notify": outcome.notify,
        "incident": outcome.incident.id if outcome.incident else None,
    }


def _scope(check: str) -> str:
    if not _CHECK_ID.fullmatch(check):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown check")
    return actions.SCOPE_PREFIX + check


async def _small_object(request: Request) -> dict[str, Any]:
    """The JSON object of the request, read with a ceiling: a body over the limit is
    refused (413) before it is parsed."""
    too_big = HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "the request is too large")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise too_big
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BODY_BYTES:
            raise too_big
    try:
        body = json.loads(bytes(data))
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "the body is not an object")
    return body


@contextmanager
def _errors() -> Iterator[None]:
    """Domain errors as HTTP answers."""
    try:
        yield
    except NotConfigured:
        raise HTTPException(status.HTTP_409_CONFLICT, "no registry is configured") from None
    except AlreadyInDatabase as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except OtherList as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "other_list", "message": str(exc)}
        ) from None
    except Busy:
        raise HTTPException(status.HTTP_409_CONFLICT, "a run is already going") from None
    except TooSoon as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    except BadTimezone as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    except RegistryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"registry invalid: {exc}"
        ) from None
    except (UnknownCheck, UnknownIncident, UnknownSystem):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except AlreadyClosed:
        raise HTTPException(status.HTTP_409_CONFLICT, "the incident is closed already") from None
    except (NotPushCheck, ObservationError, ValueError, OverflowError) as exc:
        raise bad_request(exc) from None


def _own_session(core: Core, who: Principal, request: Request) -> None:
    """A person changes what is watched in a fresh browser session, never with a bearer
    token; a refusal is audited. Someone acting for a person, and a role, follow the mode of
    their grant."""
    if who.kind is not Kind.PERSON or who.via is not None or who.standing is not None:
        return
    try:
        if browser_session(request).id != who.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "sign in again")
    except HTTPException:
        core.audit.append(who.actor, actions.REGISTRY_MANAGE, "monitoring session", "denied")
        raise


def router(core: Core, settings: Settings | None = None) -> APIRouter:
    api = APIRouter()

    def service() -> Service:
        return Service(core, settings)

    @api.get("/status")
    def read_status(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.STATUS_READ, service().status)

    @api.get("/systems/{system_id}/history")
    def read_history(system_id: str, who: CallerDep) -> dict[str, Any]:
        if not _CHECK_ID.fullmatch(system_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        with _errors():
            return perform(core, who, actions.STATUS_READ, lambda: service().history(system_id))

    @api.get("/incidents")
    def read_incidents(
        who: CallerDep,
        state: Literal["open", "closed", "all"] = "open",
        limit: int = Query(50, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        with _errors():
            return perform(
                core, who, actions.INCIDENT_READ, lambda: service().incidents(state, limit)
            )

    @api.get("/incidents/{incident_id}")
    def read_incident(incident_id: int, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(
                core, who, actions.INCIDENT_READ, lambda: service().incident(incident_id)
            )

    @api.post("/checks/run")
    def run_checks(who: CallerDep, body: RunBody | None = None) -> dict[str, Any]:
        only = body.check if body else None
        scope = None if only is None else _scope(only)
        svc = service()
        target = scope or core.actions.get(actions.CHECK_RUN).domain
        batch: Batch | None = None
        with _errors():
            # Step 1, audited: the permission check. A refusal is recorded and the network is
            # never touched; an allowed attempt leaves its own entry, whatever follows.
            perform(core, who, actions.CHECK_RUN, lambda: None, scope=scope, detail="started")
            # Step 2, outside any transaction: measure, one pass at a time on the machine.
            applying = False
            try:
                with svc.run_lock():
                    svc.check_environment()
                    batch = svc.measure(only)
                    # Step 3, one atomic step: store the results with the audit of the outcome.
                    applying = True
                    outcomes = perform(
                        core,
                        who,
                        actions.CHECK_RUN,
                        lambda: svc.apply(batch) if batch is not None else [],
                        scope=scope,
                        outcome_detail=lambda done: (
                            f"checks={len(done)} events={sum(len(o.events) for o in done)}"
                        ),
                    )
            except Exception:
                if not applying:  # the apply step audits its own failure
                    core.audit.append(who.actor, actions.CHECK_RUN, target, "failed")
                raise
        delivery = svc.deliver(batch.registry, outcomes, who.actor) if batch else Delivery()
        return {"outcomes": [_outcome_json(o) for o in outcomes], "mail": delivery.mail}

    @api.post("/checks/{check_id}/observations")
    def record_observation(
        check_id: str, who: CallerDep, body: Annotated[dict[str, Any], Depends(_small_object)]
    ) -> dict[str, Any]:
        scope = _scope(check_id)
        svc = service()
        seen: list[Any] = []

        def run() -> Outcome:
            registry, outcome = svc.record(check_id, body)
            seen.append(registry)
            return outcome

        with _errors():
            outcome = perform(
                core,
                who,
                actions.OBSERVATION_RECORD,
                run,
                scope=scope,
                outcome_detail=lambda o: (
                    f"status={o.observation.status.value} events={len(o.events)}"
                ),
            )
        delivery = svc.deliver(seen[0], [outcome], who.actor)
        return {**_outcome_json(outcome), "mail": delivery.mail}

    @api.get("/registry")
    def read_registry(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.REGISTRY_READ, service().registry_state)

    @api.get("/registry/export")
    def export_registry(who: CallerDep) -> Response:
        with _errors():
            # Without sign-ins and keys in addresses: ``*.read`` covers this action. The whole
            # file comes from ``mvd monitoring export`` on the server.
            text = perform(
                core,
                who,
                actions.REGISTRY_READ,
                lambda: dump(service().require_registry(), hide_keys=True),
            )
        return Response(
            text,
            media_type="application/toml",
            headers={"Content-Disposition": 'attachment; filename="monitoring.toml"'},
        )

    @api.post("/registry/import")
    def import_registry(who: CallerDep, request: Request, preview: bool = False) -> dict[str, Any]:
        svc = service()
        with _errors():
            if preview:
                return perform(core, who, actions.REGISTRY_READ, svc.preview_import).to_json()
            _own_session(core, who, request)
            report = perform(
                core,
                who,
                actions.REGISTRY_MANAGE,
                lambda: svc.import_registry(who.actor),
                detail="import",
                outcome_detail=lambda r: f"systems={r.systems} checks={r.checks}",
            )
        return report.to_json()

    @api.post("/incidents/{incident_id}/close")
    def close_incident(incident_id: int, body: CloseBody, who: CallerDep) -> dict[str, Any]:
        svc = service()
        with _errors():
            closed = perform(
                core,
                who,
                actions.INCIDENT_CLOSE,
                lambda: svc.close_incident(incident_id, body.reason, who.actor),
                detail=f"incident={incident_id}",
            )
        svc.incident_closed(closed, who.actor, "manual")
        return closed.to_json()

    return api


def tools(core: Core, settings: Settings | None = None) -> list[Tool]:
    """The monitoring tools on the MCP server: the same service and checks as the routes."""

    def service() -> Service:
        return Service(core, settings)

    def status_read(who: Principal, _: Mapping[str, Any]) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.STATUS_READ, service().status)

    def history_read(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        system_id = args.get("system")
        if not isinstance(system_id, str) or not _CHECK_ID.fullmatch(system_id):
            raise ToolError("system is the id of a system in the registry")
        with _errors():
            return perform(core, who, actions.STATUS_READ, lambda: service().history(system_id))

    def incidents_read(who: Principal, args: Mapping[str, Any]) -> list[dict[str, Any]]:
        state = args.get("state", "open")
        limit = args.get("limit", 50)
        if state not in ("open", "closed", "all"):
            raise ToolError("state is open, closed or all")
        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ToolError("limit is a whole number from 1 to 500")
        with _errors():
            return perform(
                core, who, actions.INCIDENT_READ, lambda: service().incidents(state, limit)
            )

    def incident_close(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        incident_id = args.get("incident")
        reason = args.get("reason")
        if not isinstance(incident_id, int) or isinstance(incident_id, bool):
            raise ToolError("incident is the incident's number")
        if not isinstance(reason, str) or not 1 <= len(reason) <= 500:
            raise ToolError("reason is a text of 1 to 500 characters")
        svc = service()
        with _errors():
            closed = perform(
                core,
                who,
                actions.INCIDENT_CLOSE,
                lambda: svc.close_incident(incident_id, reason, who.actor),
                detail=f"incident={incident_id}",
            )
        svc.incident_closed(closed, who.actor, "manual")
        return closed.to_json()

    return [
        Tool(
            "monitoring_status",
            "The current state of every check: ok, warning or down, with the reason.",
            status_read,
            action=actions.STATUS_READ,
        ),
        Tool(
            "monitoring_history",
            "One system and everything under it: uptime per day over 90 days, a day of"
            " response times and the latest measurements.",
            history_read,
            action=actions.STATUS_READ,
            schema={
                "type": "object",
                "properties": {"system": {"type": "string", "maxLength": 63}},
                "required": ["system"],
                "additionalProperties": False,
            },
        ),
        Tool(
            "monitoring_incidents",
            "Incidents, open ones first by default.",
            incidents_read,
            action=actions.INCIDENT_READ,
            schema={
                "type": "object",
                "properties": {
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                },
                "additionalProperties": False,
            },
        ),
        Tool(
            "monitoring_incident_close",
            "Close an open incident, with the reason.",
            incident_close,
            action=actions.INCIDENT_CLOSE,
            read_only=False,
            schema={
                "type": "object",
                "properties": {
                    "incident": {"type": "integer"},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 500},
                },
                "required": ["incident", "reason"],
                "additionalProperties": False,
            },
        ),
    ]
