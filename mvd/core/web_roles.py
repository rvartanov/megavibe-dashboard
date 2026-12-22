"""The roles API under ``/api/core/estate`` (ADR 0003 decisions 1 to 5 and 9).

Roles here are the estate's jobs (``ONE``, ``concierge``...), filled by entities through
assignments; ``/api/core/roles`` lists the permission templates. Every change goes
through :meth:`Core.perform` and the checks in :mod:`mvd.core.roles` and
:mod:`mvd.core.permissions`; this module only translates HTTP.

Connecting an AI service as a role (decision 9) makes a new agent entity, assigns it
the role and gives one credential: a bearer token, or a secret MCP address for
clients that take only a URL. Only a person in a fresh browser session does it, and the
credential is shown once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.identity import DEFAULT_TOKEN_DAYS, MAX_TOKEN_DAYS, Principal
from mvd.core.mcp import URL_PATH
from mvd.core.permissions import GrantError, Mode
from mvd.core.roles import Role, RoleError
from mvd.core.web import (
    BrowserDep,
    CallerDep,
    bad_request,
    browser_session,
    perform,
    person_strong,
    require_strong,
)

READ = "core.role.read"
MANAGE = "core.role.manage"


class NewRole(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)


class RoleActive(BaseModel):
    active: bool


class NewRoleGrant(BaseModel):
    role: str | None = None
    pattern: str | None = None
    scope: str | None = None
    mode: Mode = Mode.FREE


class NewAssignment(BaseModel):
    principal: str
    ends_at: datetime | None = None


class NewConnection(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    via: Literal["bearer", "url"] = "bearer"
    days: int = Field(default=DEFAULT_TOKEN_DAYS, ge=1, le=MAX_TOKEN_DAYS)


def _name(core: Core, principal_id: str | None) -> str | None:
    found = core.identities.get(principal_id) if principal_id else None
    return found.name if found else None


def _kind(core: Core, principal_id: str | None) -> str | None:
    found = core.identities.get(principal_id) if principal_id else None
    return found.kind.value if found else None


def _role_json(core: Core, role: Role) -> dict[str, Any]:
    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "active": role.active,
        "grants": [
            g.__dict__ | {"holder": None} for g in core.permissions.holder_grants(role.holder)
        ],
        "assignments": [
            a.__dict__
            | {
                "principal_name": _name(core, a.principal),
                "principal_kind": _kind(core, a.principal),
                "connected_by": core.identities.created_by(a.principal) if a.principal else None,
            }
            for a in core.roles.assignments(role.id)
        ],
    }


def routes(api: APIRouter, core: Core) -> None:
    def role_of(role_id: str) -> Role:
        found = core.roles.role(role_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown role")
        return found

    def checked(run: Any) -> Any:
        def wrapped() -> Any:
            try:
                return run()
            except (RoleError, GrantError) as exc:
                raise bad_request(exc) from None

        return wrapped

    @api.get("/estate/roles")
    def estate_roles(who: CallerDep) -> list[dict[str, Any]]:
        return perform(core, who, READ, lambda: [_role_json(core, r) for r in core.roles.roles()])

    @api.post("/estate/roles", status_code=201)
    def create_role(body: NewRole, who: CallerDep) -> dict[str, Any]:
        role = perform(
            core,
            who,
            MANAGE,
            checked(
                lambda: core.roles.create_role(body.name, by=who, description=body.description)
            ),
            detail=f"create name={body.name}",
            outcome_detail=lambda r: f"role={r.id}",
        )
        return _role_json(core, role)

    @api.put("/estate/roles/{role_id}/active")
    def set_role_active(
        role_id: str, body: RoleActive, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        if body.active:
            person_strong(request, who, MANAGE, f"role:{role_id}")
        perform(
            core,
            who,
            MANAGE,
            checked(lambda: core.roles.set_role_active(role_of(role_id).id, body.active, by=who)),
            scope=f"role:{role_id}",
            detail=f"active={body.active}",
        )
        return _role_json(core, role_of(role_id))

    @api.post("/estate/roles/{role_id}/grants", status_code=201)
    def grant_to_role(
        role_id: str, body: NewRoleGrant, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        person_strong(request, who, "core.grant.manage", f"role:{role_id}")
        grant = perform(
            core,
            who,
            "core.grant.manage",
            checked(
                lambda: core.permissions.grant_holder(
                    role_of(role_id).holder,
                    by=who,
                    role=body.role,
                    pattern=body.pattern,
                    scope=body.scope,
                    mode=body.mode,
                )
            ),
            scope=f"role:{role_id}",
            detail=f"role={body.role} pattern={body.pattern} scope={body.scope} mode={body.mode}",
            outcome_detail=lambda g: f"grant={g.id}",
        )
        return {"id": grant.id, "role": role_id}

    @api.post("/estate/roles/{role_id}/assignments", status_code=201)
    def assign(
        role_id: str, body: NewAssignment, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        person_strong(request, who, MANAGE, f"role:{role_id} assign={body.principal}")
        if who.standing is None and core.identities.created_by(body.principal) == who.id:
            # Another role for a connection you made yourself (plan step 0c) is a person's
            # choice in the browser, never an agent's.
            browser_session(request)

        def run() -> Any:
            target = core.identities.get(body.principal)
            if target is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
            return core.roles.assign(
                role_of(role_id).id, by=who, principal=target, ends_at=body.ends_at
            )

        made = perform(
            core,
            who,
            MANAGE,
            checked(run),
            scope=f"role:{role_id}",
            detail=f"assign principal={body.principal}",
            outcome_detail=lambda a: f"assignment={a.id}",
        )
        return dict(made.__dict__)

    @api.delete("/estate/assignments/{assignment_id}")
    def end_assignment(assignment_id: str, who: CallerDep) -> dict[str, bool]:
        found = core.roles.assignment(assignment_id)
        scope = f"role:{found.role}" if found else None
        ended = perform(
            core,
            who,
            MANAGE,
            checked(lambda: core.roles.end_assignment(assignment_id, by=who)),
            scope=scope,
            detail=f"end assignment={assignment_id}",
        )
        if not ended:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no open assignment")
        return {"ended": True}

    @api.post("/estate/roles/{role_id}/connections", status_code=201)
    def connect(
        role_id: str, body: NewConnection, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """Connect an AI service as this role, after a strong sign-in; the credential is
        shown once."""
        require_strong(request, who, MANAGE, f"role:{role_id} connect")

        def run() -> tuple[Principal, Any, str | None]:
            return core.roles.connect(
                role_of(role_id).id, body.name, by=who, days=body.days, via=body.via
            )

        entity, assignment, token = perform(
            core,
            who,
            MANAGE,
            checked(run),
            scope=f"role:{role_id}",
            detail=f"connect name={body.name} via={body.via} days={body.days}",
            outcome_detail=lambda r: f"principal={r[0].id} assignment={r[1].id}",
        )
        answer: dict[str, Any] = {
            "principal": entity.id,
            "assignment": assignment.id,
            "via": body.via,
        }
        if body.via == "url":
            answer["path"] = URL_PATH.replace("{secret}", str(token))
        else:
            answer["token"] = token
        return answer
