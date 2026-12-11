"""The API under ``/api/monitoring``. Every route goes through ``perform``."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.web import CallerDep, bad_request, perform
from mvd.monitoring import actions
from mvd.monitoring.model import ObservationError
from mvd.monitoring.registry import ID_RE, RegistryError
from mvd.monitoring.runner import Outcome
from mvd.monitoring.service import (
    RUN_LOCK,
    AlreadyClosed,
    Batch,
    Delivery,
    NotConfigured,
    NotPushCheck,
    Service,
    Settings,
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


@contextmanager
def _errors() -> Iterator[None]:
    """Domain errors as HTTP answers."""
    try:
        yield
    except NotConfigured:
        raise HTTPException(status.HTTP_409_CONFLICT, "no registry is configured") from None
    except RegistryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"registry invalid: {exc}"
        ) from None
    except (UnknownCheck, UnknownIncident):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except AlreadyClosed:
        raise HTTPException(status.HTTP_409_CONFLICT, "the incident is closed already") from None
    except (NotPushCheck, ObservationError, ValueError) as exc:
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
        # The network is touched only for a caller who may run checks, and never while
        # the store is locked: measure first, then apply in the audited transaction.
        permitted = core.permissions.allowed(who, actions.CHECK_RUN, scope)
        batch: Batch | None = None
        locked = permitted and RUN_LOCK.acquire(blocking=False)
        if permitted and not locked:
            raise HTTPException(status.HTTP_409_CONFLICT, "a pass of the checks is running")
        try:
            with _errors():
                if permitted:
                    batch = svc.measure(only)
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
        finally:
            if locked:
                RUN_LOCK.release()
        delivery = svc.deliver(batch.registry, outcomes, who.actor) if batch else Delivery()
        return {"outcomes": [_outcome_json(o) for o in outcomes], "mail": delivery.mail}

    @api.post("/checks/{check_id}/observations")
    def record_observation(check_id: str, body: dict[str, Any], who: CallerDep) -> dict[str, Any]:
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
