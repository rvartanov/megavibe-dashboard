"""One sign-in for every estate service over HTTP (ADR 0005); the rules are in
:mod:`mvd.core.oidc`, this module only translates HTTP.

Public endpoints: discovery (``/.well-known/openid-configuration``), ``/oidc/authorize``,
``/oidc/resume`` (the sign-in page sends the browser back here once the person is signed
in), ``/oidc/token``, ``/oidc/jwks`` and ``/oidc/userinfo``. The issuer is the configured
public origin the request came in on; without one, sign-in for services is off (404).

The person is whoever the MVD session cookie names: there is no other way in. Without a
session (or when the service asks for a fresh one) the browser goes to the MVD page
``/#/oidc?request=<id>``, which signs the person in and comes back. There is no consent
screen: the grant ``core.service.use`` on ``service:<name>`` is the consent, checked and
audited through :meth:`Core.perform` at every sign-in.

Management under ``/api/core/services``: list (``core.service.read``), register, disable
and rotate the secret (``core.service.manage``), each through ``Core.perform``.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.oauth import MAX_TOKEN_LENGTH, OAuthError, RequestError, with_query
from mvd.core.oidc import (
    USE_ACTION,
    Need,
    PendingSignIn,
    Service,
    ServiceError,
    service_scope,
)
from mvd.core.proposals import ProposalFiled
from mvd.core.sessions import COOKIE
from mvd.core.sessions import digest as session_digest
from mvd.core.web import (
    CallerDep,
    audit_failed_auth,
    bad_request,
    client_key,
    guards_of,
    perform,
    refuse_if_throttled,
)
from mvd.core.web_oauth import CORS, NO_STORE, _form, issuer_of

DISCOVERY = "/.well-known/openid-configuration"
AUTHORIZE = "/oidc/authorize"
RESUME = "/oidc/resume"
TOKEN = "/oidc/token"  # noqa: S105 (a path, not a secret)
JWKS = "/oidc/jwks"
USERINFO = "/oidc/userinfo"
SIGN_IN_PAGE = "/#/oidc?request="
MAX_PARAM_LENGTH = 2000
MAX_PARAMS = 30


def _need_issuer(core: Core, request: Request) -> str:
    issuer = issuer_of(core, request)
    if issuer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sign-in is not set up for this address")
    return issuer


def _error(exc: OAuthError, headers: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": exc.error, "error_description": exc.description}
    return JSONResponse(body, exc.status, {**NO_STORE, **CORS, **(headers or {})})


def _client_auth(request: Request, form: dict[str, str]) -> tuple[str, str | None, bool]:
    """``(client_id, secret, by_basic)`` from ``client_secret_basic`` or
    ``client_secret_post`` (or a public client's ``client_id`` only); one method at most."""
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "basic" or "client_secret" in form:
            raise OAuthError("invalid_client", "use one client authentication method", 401)
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            raise OAuthError("invalid_client", "client authentication failed", 401) from None
        user, sep, password = decoded.partition(":")
        client_id, secret = unquote(user), unquote(password)
        if not sep or not client_id or form.get("client_id", client_id) != client_id:
            raise OAuthError("invalid_client", "client authentication failed", 401)
        return client_id, secret, True
    client_id = form.get("client_id", "")
    if not client_id:
        raise OAuthError("invalid_client", "the client id is missing", 401)
    return client_id, form.get("client_secret"), False


def public_router(core: Core) -> APIRouter:
    """The endpoints a service talks to; mounted at the root of the app."""
    api = APIRouter()

    @api.get(DISCOVERY)
    def discovery(request: Request) -> JSONResponse:
        issuer = _need_issuer(core, request)
        return JSONResponse(
            {
                "issuer": issuer,
                "authorization_endpoint": issuer + AUTHORIZE,
                "token_endpoint": issuer + TOKEN,
                "jwks_uri": issuer + JWKS,
                "userinfo_endpoint": issuer + USERINFO,
                "response_types_supported": ["code"],
                "response_modes_supported": ["query"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "subject_types_supported": ["pairwise"],
                "id_token_signing_alg_values_supported": ["EdDSA"],
                "scopes_supported": ["openid", "profile", "offline_access"],
                "claims_supported": [
                    "iss",
                    "aud",
                    "azp",
                    "sub",
                    "name",
                    "iat",
                    "exp",
                    "auth_time",
                    "nonce",
                    "amr",
                    "acr",
                ],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                    "none",
                ],
                "prompt_values_supported": ["none", "login"],
                "request_parameter_supported": False,
                "request_uri_parameter_supported": False,
                "claims_parameter_supported": False,
                "authorization_response_iss_parameter_supported": True,
            },
            headers=CORS,
        )

    @api.get(JWKS)
    def jwks(request: Request) -> JSONResponse:
        _need_issuer(core, request)
        return JSONResponse(
            {"keys": core.oidc.keys.published()},
            headers={**CORS, "Cache-Control": "public, max-age=300"},
        )

    @api.options(DISCOVERY)
    @api.options(TOKEN)
    @api.options(JWKS)
    @api.options(USERINFO)
    def preflight() -> Response:
        return Response(status_code=204, headers=CORS)

    def finish(request: Request, found: PendingSignIn) -> Response:
        """Give the code, refuse, or send the person to the MVD sign-in page first."""
        sid = request.cookies.get(COOKIE)
        live = core.sessions.lookup(sid) if sid else None
        need = core.oidc.need(found, live)
        if need is not None or live is None or sid is None:
            if found.prompt == "none":
                return RedirectResponse(
                    core.oidc.refuse(found.id, "login_required", "the person must sign in"), 303
                )
            return RedirectResponse(SIGN_IN_PAGE + found.id, 303)
        session_hash = session_digest(sid)
        try:
            target = core.perform(
                live.principal,
                USE_ACTION,
                lambda: core.oidc.issue_code(found.id, live, session_hash),
                scope=found.service.scope,
                detail=f"client={found.service.client_id}",
            )
        except (Forbidden, ApprovalRequired, ProposalFiled):
            # The service learns only that it may not: nothing about the person.
            target = core.oidc.refuse(found.id, "access_denied", "access denied")
        return RedirectResponse(target, 303)

    @api.get(AUTHORIZE)
    def authorize(request: Request) -> Response:
        issuer = _need_issuer(core, request)
        guards = guards_of(request)
        key = client_key(request)
        if guards.oauth.blocked(key):
            return JSONResponse({"detail": "too many requests; wait a while"}, 429)
        guards.oauth.add(key)
        query = request.query_params
        if len(query) > MAX_PARAMS or any(len(query.getlist(k)) > 1 for k in query):
            return JSONResponse({"detail": "a parameter is repeated or there are too many"}, 400)
        params = dict(query.items())
        if any(len(v) > MAX_PARAM_LENGTH for v in params.values()):
            return JSONResponse({"detail": "a parameter is too long"}, 400)
        try:
            found = core.oidc.start(issuer=issuer, params=params)
        except RequestError as exc:
            # Never redirect to an address we cannot trust: say it here instead.
            return JSONResponse({"detail": str(exc)}, 400)
        except OAuthError as exc:
            back = {"error": exc.error, "error_description": exc.description, "iss": issuer}
            state = params.get("state")
            if state is not None and len(state) <= 500:
                back["state"] = state
            return RedirectResponse(with_query(params["redirect_uri"], back), 303)
        return finish(request, found)

    @api.get(RESUME)
    def resume(request: Request) -> Response:
        _need_issuer(core, request)
        found = core.oidc.pending(request.query_params.get("request", ""))
        if found is None:
            return JSONResponse({"detail": "the sign-in request is unknown or has expired"}, 404)
        return finish(request, found)

    @api.post(TOKEN)
    async def token(request: Request) -> JSONResponse:
        issuer = _need_issuer(core, request)
        try:
            refuse_if_throttled(request)
        except HTTPException:
            return _error(OAuthError("slow_down", "too many failed attempts; wait a while", 429))
        by_basic = False
        try:
            form = await _form(request)
            client_id, secret, by_basic = _client_auth(request, form)
            service = core.oidc.authenticate_client(client_id, secret)
            grant = form.get("grant_type")
            if grant == "authorization_code":
                answer = core.oidc.exchange_code(
                    service,
                    code=form.get("code", ""),
                    redirect_uri=form.get("redirect_uri", ""),
                    verifier=form.get("code_verifier", ""),
                    issuer=issuer,
                )
            elif grant == "refresh_token":
                answer = core.oidc.refresh(
                    service, refresh_token=form.get("refresh_token", ""), issuer=issuer
                )
            else:
                raise OAuthError(
                    "unsupported_grant_type", "use authorization_code or refresh_token"
                )
        except OAuthError as exc:
            if exc.error in ("invalid_grant", "invalid_client"):
                guards_of(request).failures.add(client_key(request))
                audit_failed_auth(request, "oidc-token")
            extra = {"WWW-Authenticate": 'Basic realm="mvd"'} if by_basic else None
            return _error(exc, extra if exc.status == 401 else None)
        return JSONResponse(answer, headers={**NO_STORE, **CORS})

    async def userinfo(request: Request) -> JSONResponse:
        _need_issuer(core, request)
        header = request.headers.get("authorization") or ""
        scheme, _, value = header.partition(" ")
        token = value.strip() if scheme.lower() == "bearer" else ""
        claims = core.oidc.userinfo(token) if 0 < len(token) <= MAX_TOKEN_LENGTH else None
        if claims is None:
            return JSONResponse(
                {"error": "invalid_token"},
                401,
                {**NO_STORE, **CORS, "WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        return JSONResponse(claims, headers={**NO_STORE, **CORS})

    api.add_api_route(USERINFO, userinfo, methods=["GET", "POST"])
    return api


class NewService(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    redirect_uris: list[str] = Field(min_length=1, max_length=10)
    confidential: bool = True
    logout_uri: str | None = Field(default=None, max_length=2000)


def api_routes(api: APIRouter, core: Core) -> None:
    """The service registry and the sign-in page's API under ``/api/core``."""
    manage = "core.service.manage"

    @api.get("/services")
    def services(who: CallerDep) -> list[dict[str, object]]:
        return perform(
            core, who, "core.service.read", lambda: [s.to_json() for s in core.oidc.services()]
        )

    @api.post("/services", status_code=201)
    def add_service(body: NewService, who: CallerDep) -> dict[str, object]:
        def run() -> tuple[Service, str | None]:
            return core.oidc.register(
                body.name,
                body.redirect_uris,
                confidential=body.confidential,
                logout_uri=body.logout_uri,
                by=who,
            )

        try:
            service, secret = perform(
                core,
                who,
                manage,
                run,
                scope=_scope(body.name),
                detail=f"register uris={len(body.redirect_uris)} confidential={body.confidential}",
                outcome_detail=lambda r: f"client={r[0].client_id}",
            )
        except ServiceError as exc:
            raise bad_request(exc) from None
        # The secret is shown here once; only its digest is kept.
        return {**service.to_json(), "client_secret": secret}

    @api.post("/services/{name}/disable")
    def disable_service(name: str, who: CallerDep) -> dict[str, bool]:
        try:
            changed = perform(
                core,
                who,
                manage,
                lambda: core.oidc.disable(name),
                scope=_scope(name),
                detail="disable",
            )
        except ServiceError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        return {"disabled": True, "changed": changed}

    @api.post("/services/{name}/secret")
    def rotate_secret(name: str, who: CallerDep) -> dict[str, str]:
        try:
            secret = perform(
                core,
                who,
                manage,
                lambda: core.oidc.rotate_secret(name),
                scope=_scope(name),
                detail="rotate-secret",
            )
        except ServiceError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        return {"client_secret": secret}

    @api.get("/oidc/requests/{request_id}")
    def sign_in_request(request_id: str, request: Request, who: CallerDep) -> dict[str, Any]:
        """For the sign-in page: which service asks and what the person still has to do.
        Part of signing in itself, so no grant stands in front; the grant is checked when
        the code is given."""
        sid = request.cookies.get(COOKIE)
        live = core.sessions.lookup(sid) if sid else None
        if request.headers.get("authorization") is not None or live is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "sign in in the browser")
        found = core.oidc.pending(request_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "the request is unknown or expired")
        need = core.oidc.need(found, live)
        return {
            "service": found.service.name,
            "need": need.value if need is not None and need is not Need.SIGN_IN else None,
            "continue": RESUME + "?request=" + found.id,
        }


def _scope(name: str) -> str:
    try:
        return service_scope(name)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "a service name is needed") from None
