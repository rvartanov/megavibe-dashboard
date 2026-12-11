"""FastAPI glue: who is calling, and the core API (me, menu, people, grants, audit).

A caller is identified by ``Authorization: Bearer <token>`` or, for people in
a browser, by the ``mvd_session`` cookie; both resolve to the same
:class:`~mvd.core.identity.Principal`. A request that authenticates with the
cookie and changes something must come from the same origin (CSRF). Every
route that does something calls :meth:`Core.perform`, so the grant check and
the audit log are never skipped. The only calls that skip the grant are the
ones that are the authentication itself (sign-in) or a person's own
credentials (own passkeys, own token); those write the audit entry directly.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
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
    Restriction,
)
from mvd.core.passkeys import (
    CHALLENGE_MINUTES,
    PasskeyError,
    PasskeyFailed,
    PasskeyInvalid,
    PasskeyNotAllowed,
    PasskeyNotFound,
    RelyingParty,
    normalize_origin,
)
from mvd.core.permissions import Grant, GrantError, valid_scope
from mvd.core.sessions import COOKIE, SessionError

BINDING_COOKIE = "mvd_passkey_binding"
BINDING_PATH = "/api/core/session/passkey"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def core_of(request: Request) -> Core:
    core: Core = request.app.state.core
    return core


# Failed sign-ins are audited, but at most this many per minute, so that
# anonymous callers cannot grow the audit chain without bound.
FAILED_AUTH_AUDIT_PER_MINUTE = 30


class _FailedAuthBudget:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._minute = 0
        self._count = 0

    def take(self) -> int:
        """The number of this failure within the current minute."""
        minute = int(time.time() // 60)
        with self._lock:
            if minute != self._minute:
                self._minute, self._count = minute, 0
            self._count += 1
            return self._count


_failed_auth = _FailedAuthBudget()


def audit_failed_auth(core: Core, how: str) -> None:
    """Record a refused sign-in without anything of the credential."""
    count = _failed_auth.take()
    if count <= FAILED_AUTH_AUDIT_PER_MINUTE:
        core.audit.append("anonymous", "core.session.start", how, "denied")
    elif count == FAILED_AUTH_AUDIT_PER_MINUTE + 1:
        core.audit.append("anonymous", "core.session.start", how, "throttled")


def same_origin(request: Request) -> bool:
    """Whether the ``Origin`` header names this server: a configured origin, or the
    scheme and host the request itself came in on. A missing or ``null`` origin fails."""
    origin = request.headers.get("origin")
    normal = normalize_origin(origin, ("http", "https")) if origin else None
    if normal is None:
        return False
    if normal in core_of(request).origins.all():
        return True
    host = request.headers.get("host", "")
    return normal == normalize_origin(f"{request.url.scheme}://{host}", ("http", "https"))


def require_same_origin(request: Request) -> None:
    if not same_origin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "request from another origin")


def caller(request: Request) -> Principal:
    """The authenticated principal, or 401.

    A bearer token is looked at first; when the header is there it must be valid.
    Without it, a live session cookie counts, and then a request that changes
    something has to come from our own origin.
    """
    core = core_of(request)
    principal = None
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and token:
            principal = core.identities.authenticate(token.strip())
    else:
        sid = request.cookies.get(COOKIE)
        principal = core.sessions.principal(sid) if sid else None
        if principal is not None and request.method in UNSAFE_METHODS:
            require_same_origin(request)
    if principal is None:
        audit_failed_auth(core_of(request), "bearer" if header else "none")
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "sign-in required", {"WWW-Authenticate": "Bearer"}
        )
    return principal


def relying_party(request: Request) -> RelyingParty:
    """The relying party of the request's ``Origin``; 404 when passkeys are off, 403 when
    the origin is not one of the configured ones."""
    origins = core_of(request).origins
    if not origins.enabled:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "passkeys are not set up: start the server with --origin https://<public address>",
        )
    rp = origins.match(request.headers.get("origin"))
    if rp is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "passkeys are not set up for this address")
    return rp


CoreDep = Annotated[Core, Depends(core_of)]
CallerDep = Annotated[Principal, Depends(caller)]
RpDep = Annotated[RelyingParty, Depends(relying_party)]


T = TypeVar("T")


def perform(
    core: Core,
    who: Principal,
    action: str,
    run: Callable[[], T],
    scope: str | None = None,
    detail: str = "",
    outcome_detail: Callable[[T], str] | None = None,
) -> T:
    """:meth:`Core.perform` with a refusal turned into HTTP 403."""
    try:
        return core.perform(
            who, action, run, scope=scope, detail=detail, outcome_detail=outcome_detail
        )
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
    # Sign-in, a person's own passkeys and sign-in links are audited directly: they are
    # the authentication itself or a person's own credentials, so no grant stands in front.
    Action("core.session.start", Risk.WRITE, "action.core.session.start"),
    Action("core.session.link", Risk.WRITE, "action.core.session.link"),
    Action("core.passkey.add", Risk.WRITE, "action.core.passkey.add"),
    Action("core.passkey.remove", Risk.WRITE, "action.core.passkey.remove"),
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
    # Optional narrowing: the token may only do these actions, under this scope.
    patterns: list[str] | None = Field(default=None, max_length=50)
    scope: str | None = None


class SignIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class LinkSignIn(BaseModel):
    secret: str = Field(min_length=1, max_length=200)


class PasskeyAnswer(BaseModel):
    credential: dict[str, Any]


class NewPasskey(BaseModel):
    credential: dict[str, Any]
    name: str = Field(default="", max_length=100)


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

    def _me(who: Principal) -> dict[str, Any]:
        return {**_principal_json(who), "actions": core.permissions.allowed_actions(who)}

    @api.get("/me")
    def me(who: CallerDep) -> dict[str, Any]:
        # Everyone may see their own account and rights; nothing else is shown.
        return _me(who)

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

    # -- browser sessions and passkeys ----------------------------------------

    def start_cookie(response: Response, sid: str, expires: datetime) -> None:
        seconds = max(1, int((expires - datetime.now(UTC)).total_seconds()))
        response.set_cookie(
            COOKIE,
            sid,
            max_age=seconds,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )

    def clear_cookie(response: Response) -> None:
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")

    def end_old_session(request: Request) -> None:
        """One live session per browser: a new sign-in ends the one the cookie names."""
        old = request.cookies.get(COOKIE)
        if old:
            core.sessions.end(old)

    def signed_in(who: Principal, how: str, detail: str = "") -> None:
        core.audit.append(who.actor, "core.session.start", f"method={how}{detail}", "ok")

    def sign_in_failed(how: str, who: Principal | None = None) -> HTTPException:
        core.audit.append(
            who.actor if who else "anonymous", "core.session.start", f"method={how}", "failed"
        )
        return HTTPException(status.HTTP_401_UNAUTHORIZED, "sign-in failed")

    def own_origin_if_given(request: Request) -> None:
        # Sign-in needs no earlier proof, but a page of another origin may not drive it.
        if "origin" in request.headers:
            require_same_origin(request)

    @api.post("/session")
    def start_session(body: SignIn, request: Request, response: Response) -> dict[str, Any]:
        """Exchange a bearer token for a session cookie (people only)."""
        own_origin_if_given(request)
        found = core.identities.lookup(body.token.strip())
        if found is None:
            raise sign_in_failed("token")
        token_id, owner = found
        try:
            sid, who, expires = core.sessions.start(token_id)
        except SessionError:
            raise sign_in_failed("token", owner) from None
        end_old_session(request)
        start_cookie(response, sid, expires)
        signed_in(who, "token", f" token={token_id}")
        return _me(who)

    @api.delete("/session")
    def end_session(request: Request, response: Response) -> dict[str, bool]:
        """Sign out: the session of this browser ends and the cookie goes."""
        sid = request.cookies.get(COOKIE)
        ended = False
        if sid:
            require_same_origin(request)
            ended = core.sessions.end(sid)
        clear_cookie(response)
        return {"ended": ended}

    @api.post("/session/link")
    def start_session_from_link(
        body: LinkSignIn, request: Request, response: Response
    ) -> dict[str, Any]:
        """Sign in with a one-time link made by ``mvd link``."""
        own_origin_if_given(request)
        try:
            sid, who, expires = core.sessions.redeem_link(body.secret)
        except SessionError:
            raise sign_in_failed("link") from None
        end_old_session(request)
        start_cookie(response, sid, expires)
        signed_in(who, "link")
        return _me(who)

    def passkey_http(exc: PasskeyError) -> HTTPException:
        if isinstance(exc, PasskeyNotAllowed):
            return HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
        if isinstance(exc, PasskeyNotFound):
            return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
        if isinstance(exc, PasskeyInvalid):
            return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
        return HTTPException(status.HTTP_403_FORBIDDEN, "the passkey could not be checked")

    @api.post("/session/passkey/options")
    def passkey_sign_in_options(rp: RpDep, request: Request, response: Response) -> Any:
        own_origin_if_given(request)
        try:
            options, binding = core.passkeys.login_options(rp)
        except PasskeyError as exc:
            raise passkey_http(exc) from None
        # The challenge is bound to this browser through a cookie only it holds.
        response.set_cookie(
            BINDING_COOKIE,
            binding,
            max_age=CHALLENGE_MINUTES * 60,
            path=BINDING_PATH,
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return options

    @api.post("/session/passkey")
    def passkey_sign_in(
        body: PasskeyAnswer, rp: RpDep, request: Request, response: Response
    ) -> dict[str, Any]:
        own_origin_if_given(request)
        try:
            sid, who, expires = core.passkeys.login(
                rp, body.credential, request.cookies.get(BINDING_COOKIE)
            )
        except PasskeyFailed as exc:
            raise sign_in_failed("passkey", exc.principal) from None
        except PasskeyError as exc:
            raise passkey_http(exc) from None
        end_old_session(request)
        start_cookie(response, sid, expires)
        response.delete_cookie(BINDING_COOKIE, path=BINDING_PATH, secure=True, httponly=True)
        signed_in(who, "passkey")
        return _me(who)

    @api.get("/passkeys")
    def own_passkeys(who: CallerDep) -> list[dict[str, Any]]:
        try:
            return core.passkeys.list_own(who)
        except PasskeyError as exc:
            raise passkey_http(exc) from None

    @api.post("/passkeys/options")
    def passkey_register_options(who: CallerDep, rp: RpDep, request: Request) -> Any:
        require_same_origin(request)
        try:
            return core.passkeys.register_options(who, rp)
        except PasskeyError as exc:
            raise passkey_http(exc) from None

    @api.post("/passkeys", status_code=201)
    def passkey_register(
        body: NewPasskey, who: CallerDep, rp: RpDep, request: Request
    ) -> dict[str, Any]:
        require_same_origin(request)
        try:
            added = core.passkeys.register(who, rp, body.credential, body.name)
        except PasskeyError as exc:
            if not isinstance(exc, PasskeyNotAllowed):
                core.audit.append(who.actor, "core.passkey.add", f"principal:{who.id}", "failed")
            raise passkey_http(exc) from None
        core.audit.append(
            who.actor, "core.passkey.add", f"principal:{who.id} passkey={added['id']}", "ok"
        )
        return added

    @api.delete("/passkeys/{passkey_id}")
    def passkey_remove(passkey_id: str, who: CallerDep) -> dict[str, bool]:
        try:
            core.passkeys.remove(who, passkey_id)
        except PasskeyError as exc:
            raise passkey_http(exc) from None
        core.audit.append(
            who.actor, "core.passkey.remove", f"principal:{who.id} passkey={passkey_id}", "ok"
        )
        return {"removed": True}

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
            restriction = None
            if body.patterns is not None:
                if body.scope is not None and not valid_scope(body.scope):
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid scope")
                restriction = Restriction(tuple(body.patterns), body.scope)
            try:
                return core.identities.issue_token(
                    target.id, body.label, body.days, restriction=restriction
                )
            except IdentityError as exc:
                raise bad_request(exc) from None

        token_id, token = perform(
            core,
            who,
            "core.token.issue",
            run,
            scope=f"principal:{principal_id}",
            detail=f"label={body.label} days={body.days} patterns={body.patterns} "
            f"scope={body.scope}",
            outcome_detail=lambda r: f"token={r[0]}",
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
            outcome_detail=lambda g: f"grant={g.id}",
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
