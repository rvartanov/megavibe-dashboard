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
from mvd.core.identity import (
    DEFAULT_TOKEN_DAYS,
    MAX_TOKEN_DAYS,
    IdentityError,
    Kind,
    Principal,
)
from mvd.core.permissions import Grant, GrantError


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
    core: Core,
    who: Principal,
    action: str,
    run: Callable[[], T],
    scope: str | None = None,
    detail: str = "",
) -> T:
    """:meth:`Core.perform` with a refusal turned into HTTP 403."""
    try:
        return core.perform(who, action, run, scope=scope, detail=detail)
    except Forbidden:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {action}") from None


def bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


# -- the core domain ----------------------------------------------------------

ACTIONS = (
    Action("core.principal.read", Risk.READ, "action.core.principal.read"),
    Action("core.principal.manage", Risk.WRITE, "action.core.principal.manage"),
    Action("core.token.issue", Risk.RISKY, "action.core.token.issue"),
    Action("core.token.revoke", Risk.WRITE, "action.core.token.revoke"),
    Action("core.grant.manage", Risk.RISKY, "action.core.grant.manage"),
    Action("core.audit.read", Risk.READ, "action.core.audit.read"),
)
# The risky actions are never covered by a wildcard; the first administrator
# gets them by name (``mvd init``).
RISKY_ACTIONS = tuple(a.name for a in ACTIONS if a.risk is Risk.RISKY)


class NewPrincipal(BaseModel):
    name: str = Field(max_length=48)
    kind: Kind


class Activity(BaseModel):
    active: bool


class NewToken(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    days: int = Field(default=DEFAULT_TOKEN_DAYS, ge=1, le=MAX_TOKEN_DAYS)


class NewGrant(BaseModel):
    role: str | None = None
    pattern: str | None = None
    scope: str | None = None


def _principal_json(p: Principal) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "kind": p.kind.value, "active": p.active}


def router(core: Core) -> APIRouter:
    api = APIRouter()

    def target_of(principal_id: str) -> Principal:
        """The principal a route acts on; 404 only after the permission check."""
        found = core.identities.get(principal_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
        return found

    @api.get("/me")
    def me(who: CallerDep) -> dict[str, Any]:
        # Everyone may see their own account and rights; nothing else is shown.
        return {**_principal_json(who), "actions": core.permissions.allowed_actions(who)}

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
                scope=f"principal:{body.name}",
            )
        except IdentityError as exc:
            raise bad_request(exc) from None
        return _principal_json(p)

    @api.put("/principals/{principal_id}/active")
    def set_active(principal_id: str, body: Activity, who: CallerDep) -> dict[str, Any]:
        def run() -> Principal:
            target = target_of(principal_id)
            if target.id == who.id:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "you cannot block yourself")
            core.identities.set_active(target.id, body.active)
            return target

        target = perform(
            core,
            who,
            "core.principal.manage",
            run,
            scope=f"principal:{principal_id}",
            detail=f"active={body.active}",
        )
        return {**_principal_json(target), "active": body.active}

    @api.get("/principals/{principal_id}/tokens")
    def tokens(principal_id: str, who: CallerDep) -> list[dict[str, Any]]:
        return perform(
            core,
            who,
            "core.principal.read",
            lambda: core.identities.tokens(target_of(principal_id).id),
            scope=f"principal:{principal_id}",
        )

    @api.post("/principals/{principal_id}/tokens", status_code=201)
    def issue_token(principal_id: str, body: NewToken, who: CallerDep) -> dict[str, str]:
        def run() -> tuple[str, str]:
            target = target_of(principal_id)
            # A token acts as its principal. Only issue one for yourself, or for an
            # agent that can do nothing you cannot; never for another person.
            if target.id != who.id and (
                target.kind is Kind.PERSON or not core.permissions.covers_all(who, target)
            ):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "a token can only be issued for yourself "
                    "or for an agent with no more rights than you",
                )
            try:
                return core.identities.issue_token(target.id, body.label, body.days)
            except IdentityError as exc:
                raise bad_request(exc) from None

        token_id, token = perform(
            core,
            who,
            "core.token.issue",
            run,
            scope=f"principal:{principal_id}",
            detail=f"label={body.label} days={body.days}",
        )
        return {"id": token_id, "token": token}

    @api.delete("/tokens/{token_id}")
    def revoke_token(token_id: str, who: CallerDep) -> dict[str, bool]:
        owner = core.identities.token_owner(token_id) or "unknown"
        # Revoking your own token needs no grant: anyone may switch their own key off.
        action_scope = f"principal:{owner}"
        if owner == who.id:
            revoked = core.identities.revoke_token(token_id)
            core.audit.append(
                who.actor, "core.token.revoke", f"{action_scope} token={token_id}", "ok"
            )
            return {"revoked": revoked}
        revoked = perform(
            core,
            who,
            "core.token.revoke",
            lambda: core.identities.revoke_token(token_id),
            scope=action_scope,
            detail=f"token={token_id}",
        )
        return {"revoked": revoked}

    @api.get("/principals/{principal_id}/grants")
    def grants(principal_id: str, who: CallerDep) -> list[dict[str, Any]]:
        found = perform(
            core,
            who,
            "core.principal.read",
            lambda: core.permissions.grants(target_of(principal_id)),
            scope=f"principal:{principal_id}",
        )
        return [g.__dict__ for g in found]

    @api.post("/principals/{principal_id}/grants", status_code=201)
    def add_grant(principal_id: str, body: NewGrant, who: CallerDep) -> dict[str, Any]:
        def run() -> Grant:
            try:
                return core.permissions.grant(
                    target_of(principal_id),
                    by=who,
                    role=body.role,
                    pattern=body.pattern,
                    scope=body.scope,
                )
            except GrantError as exc:
                raise bad_request(exc) from None

        grant = perform(
            core,
            who,
            "core.grant.manage",
            run,
            scope=f"principal:{principal_id}",
            detail=f"role={body.role} pattern={body.pattern} scope={body.scope}",
        )
        return grant.__dict__

    @api.delete("/grants/{grant_id}")
    def revoke_grant(grant_id: str, who: CallerDep) -> dict[str, bool]:
        removed = perform(
            core,
            who,
            "core.grant.manage",
            lambda: core.permissions.revoke(grant_id),
            detail=f"revoke={grant_id}",
        )
        return {"revoked": removed}

    @api.get("/roles")
    def roles(who: CallerDep) -> list[dict[str, Any]]:
        found = perform(core, who, "core.principal.read", core.permissions.roles)
        return [{"name": r.name, "label": r.label, "patterns": list(r.patterns)} for r in found]

    @api.get("/audit")
    def audit(who: CallerDep, limit: int = 100) -> list[dict[str, Any]]:
        entries = perform(
            core, who, "core.audit.read", lambda: core.audit.recent(max(1, min(limit, 1000)))
        )
        return [e.__dict__ for e in entries]

    return api


DOMAIN = Domain(
    name="core",
    label="domain.core",
    icon="settings",
    actions=ACTIONS,
    router=router,
    order=1000,
)
