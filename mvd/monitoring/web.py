"""The API under ``/api/monitoring``. Every route goes through ``perform``."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.web import CallerDep, bad_request, perform
from mvd.monitoring import actions
from mvd.monitoring.model import MAX_BODY_BYTES, ObservationError
from mvd.monitoring.registry import ID_RE, RegistryError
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
    except (UnknownCheck, UnknownIncident):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except AlreadyClosed:
        raise HTTPException(status.HTTP_409_CONFLICT, "the incident is closed already") from None
    except (NotPushCheck, ObservationError, ValueError, OverflowError) as exc:
        raise bad_request(exc) from None


def router(core: Core, settings: Settings | None = None) -> APIRouter:
    api = APIRouter()

    def service() -> Service:
        return Service(core, settings)

    @api.get("/status")
    def read_status(who: CallerDep) -> dict[str, Any]:
        with _errors():
            return perform(core, who, actions.STATUS_READ, service().status)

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
