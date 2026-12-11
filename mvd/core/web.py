"""FastAPI glue: who is calling, and the core API (me, menu, people, grants, audit).

A caller is identified by ``Authorization: Bearer <token>``. Passkey sessions
for people arrive in their own change and resolve to the same
:class:`~mvd.core.identity.Principal`. Every route that does something calls
:meth:`Core.perform`, so the grant check and the audit log are never skipped.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd.core.actions import Action, Risk
from mvd.core.context import Core, Forbidden
from mvd.core.domain import Domain
from mvd.core.identity import IdentityError, Kind, Principal
from mvd.core.permissions import GrantError


def core_of(request: Request) -> Core:
    core: Core = request.app.state.core
    return core


def caller(request: Request) -> Principal:
    """The authenticated principal, or 401."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    principal = None
    if scheme.lower() == "bearer" and token:
        principal = core_of(request).identities.authenticate(token.strip())
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "sign-in required", {"WWW-Authenticate": "Bearer"}
        )
    return principal


CoreDep = Annotated[Core, Depends(core_of)]
CallerDep = Annotated[Principal, Depends(caller)]


T = TypeVar("T")


def perform(
    core: Core, who: Principal, action: str, run: Callable[[], T], scope: str | None = None
) -> T:
    """:meth:`Core.perform` with a refusal turned into HTTP 403."""
    try:
        return core.perform(who, action, run, scope=scope)
    except Forbidden:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {action}") from None


# -- the core domain ----------------------------------------------------------

ACTIONS = (
    Action("core.self.read", Risk.READ, "action.core.self.read"),
    Action("core.principal.read", Risk.READ, "action.core.principal.read"),
    Action("core.principal.manage", Risk.WRITE, "action.core.principal.manage"),
    Action("core.token.issue", Risk.RISKY, "action.core.token.issue"),
    Action("core.grant.manage", Risk.RISKY, "action.core.grant.manage"),
    Action("core.audit.read", Risk.READ, "action.core.audit.read"),
)


class NewPrincipal(BaseModel):
    name: str = Field(max_length=48)
    kind: Kind


class NewToken(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    days: int | None = Field(default=None, ge=1, le=3650)


class NewGrant(BaseModel):
    role: str | None = None
    pattern: str | None = None
    scope: str | None = None


def _principal_json(p: Principal) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "kind": p.kind.value, "active": p.active}


def router(core: Core) -> APIRouter:
    api = APIRouter()

    @api.get("/me")
    def me(who: CallerDep) -> dict[str, Any]:
        allowed = core.permissions.allowed_actions(who)
        return {**_principal_json(who), "actions": allowed}

    @api.get("/nav")
    def nav(who: CallerDep) -> list[dict[str, Any]]:
        allowed = set(core.permissions.allowed_actions(who))
        menu = []
        for domain in core.domains:
            items = [
                {"path": i.path, "label": i.label, "icon": i.icon}
                for i in domain.nav
                if i.action in allowed
            ]
            if items:
                menu.append(
                    {
                        "domain": domain.name,
                        "label": domain.label,
                        "icon": domain.icon,
                        "items": items,
                    }
                )
        return menu

    @api.get("/principals")
    def principals(who: CallerDep) -> list[dict[str, Any]]:
        found = perform(core, who, "core.principal.read", core.identities.all)
        return [_principal_json(p) for p in found]

    @api.post("/principals", status_code=201)
    def add_principal(body: NewPrincipal, who: CallerDep) -> dict[str, Any]:
        try:
            p = perform(
                core,
                who,
                "core.principal.manage",
                lambda: core.identities.add(body.name, body.kind),
                scope=body.name,
            )
        except IdentityError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        return _principal_json(p)

    def _target(principal_id: str) -> Principal:
        found = core.identities.get(principal_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
        return found

    @api.post("/principals/{principal_id}/tokens", status_code=201)
    def issue_token(principal_id: str, body: NewToken, who: CallerDep) -> dict[str, str]:
        target = _target(principal_id)
        token = perform(
            core,
            who,
            "core.token.issue",
            lambda: core.identities.issue_token(target.id, body.label, body.days),
            scope=target.name,
        )
        return {"token": token}

    @api.get("/principals/{principal_id}/grants")
    def grants(principal_id: str, who: CallerDep) -> list[dict[str, Any]]:
        target = _target(principal_id)
        found = perform(core, who, "core.principal.read", lambda: core.permissions.grants(target))
        return [g.__dict__ for g in found]

    @api.post("/principals/{principal_id}/grants", status_code=201)
    def add_grant(principal_id: str, body: NewGrant, who: CallerDep) -> dict[str, Any]:
        target = _target(principal_id)
        try:
            grant = perform(
                core,
                who,
                "core.grant.manage",
                lambda: core.permissions.grant(
                    target, by=who, role=body.role, pattern=body.pattern, scope=body.scope
                ),
                scope=target.name,
            )
        except GrantError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        return grant.__dict__

    @api.get("/roles")
    def roles(who: CallerDep) -> list[dict[str, Any]]:
        found = perform(core, who, "core.principal.read", core.permissions.roles)
        return [{"name": r.name, "label": r.label, "patterns": list(r.patterns)} for r in found]

    @api.get("/audit")
    def audit(who: CallerDep, limit: int = 100) -> list[dict[str, Any]]:
        entries = perform(core, who, "core.audit.read", core.audit.entries)
        return [e.__dict__ for e in entries[-max(1, min(limit, 1000)) :]][::-1]

    return api


DOMAIN = Domain(
    name="core",
    label="domain.core",
    icon="settings",
    actions=ACTIONS,
    router=router,
    order=1000,
)
