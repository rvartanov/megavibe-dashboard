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

Management under ``/api/core/services``: list and what an app needs to connect
(``core.service.read``), register, change,
disable, enable and rotate the secret (``core.service.manage``), each through ``Core.perform``.
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
from datetime import timedelta
from html import escape
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from mvd.core import agent_tokens, oidc
from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.i18n import resolve_language, translate
from mvd.core.identity import Kind
from mvd.core.oauth import MAX_TOKEN_LENGTH, OAuthError, RequestError, with_query
from mvd.core.oidc import (
    FORWARD_CALLBACK,
    FORWARD_SECONDS,
    USE_ACTION,
    Need,
    PendingSignIn,
    Service,
    ServiceError,
    UnknownService,
    service_scope,
)
from mvd.core.passkeys import https_host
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
    person_strong,
    refuse_if_throttled,
)
from mvd.core.web_oauth import CORS, NO_STORE, _form, issuer_of

DISCOVERY = "/.well-known/openid-configuration"
AUTHORIZE = "/oidc/authorize"
RESUME = "/oidc/resume"
TOKEN = "/oidc/token"  # noqa: S105 (a path, not a secret)
INTROSPECT = "/oidc/introspect"
JWKS = "/oidc/jwks"
USERINFO = "/oidc/userinfo"
SIGN_IN_PAGE = "/#/oidc?request="
FORWARD_AUTH = "/api/core/forward-auth"
# Cookies on the service's own host (``__Host-``: https, no Domain, path /), never MVD's.
FORWARD_COOKIE = "__Host-mvd-fa"
BROWSER_COOKIE = "__Host-mvd-fa-browser"
BROWSER_SECONDS = 15 * 60
MAX_FORWARD_URI = 4000
# Headers the proxy copies to the service on a yes; the recipe strips them from the
# browser's request first, so a service never sees a value a browser chose.
USER_HEADER = "X-MVD-User"
NAME_HEADER = "X-MVD-Name"
AUTH_TIME_HEADER = "X-MVD-Auth-Time"
AMR_HEADER = "X-MVD-AMR"
MAX_PARAM_LENGTH = 2000
MAX_PARAMS = 30


# What a person reads in the browser when a sign-in request goes nowhere; a program gets JSON.
PROBLEMS = {
    oidc.UNKNOWN_SERVICE: "service",
    oidc.UNKNOWN_ADDRESS: "address",
}
PROBLEM_PAGE = """<!doctype html>
<html lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="/static/ds/css/tokens.css">
<link rel="stylesheet" href="/static/ds/css/base.css">
<link rel="stylesheet" href="/static/ds/css/semantic.css">
<link rel="stylesheet" href="/static/app.css">
</head>
<body>
<main class="ds-main">
<h1>{title}</h1>
<p>{what}</p>
<p>{next}</p>
<p>{runs}</p>
<p><a href="/">{home}</a></p>
</main>
</body>
</html>
"""


def _wants_page(accept: str) -> bool:
    """Whether an ``Accept`` header asks for HTML by name, as browsers do; ``q=0`` says no."""
    for part in accept.lower().split(","):
        kind, *more = (piece.strip().replace(" ", "") for piece in part.split(";"))
        if kind == "text/html":
            return not any(re.fullmatch(r"q=0(\.0*)?", one) for one in more)
    return False


def _problem(request: Request, detail: str, code: int, kind: str = "general") -> Response:
    """Why the sign-in stops here. Every text is MVD's own: nothing from the request is shown,
    so an address made up by somebody else cannot put words on this page."""
    if not _wants_page(request.headers.get("accept", "")):
        return JSONResponse({"detail": detail}, code)
    language = resolve_language(request.headers.get("accept-language", "").split(",")[0])
    texts = {
        "title": "oidc.title",
        "what": f"oidc.problem.{kind}",
        "next": "oidc.problem.next",
        "runs": f"oidc.problem.{kind}.runs",
        "home": "oidc.problem.home",
    }
    shown = {name: escape(translate(key, language)) for name, key in texts.items()}
    return HTMLResponse(PROBLEM_PAGE.format(language=language, **shown), code, NO_STORE)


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
        # An address that sends people elsewhere to decide on an AI service: such a service also
        # reads this document, takes these scopes for its MCP connection and waits for an ID token.
        elsewhere = core.origins.consent not in (None, issuer)
        scopes = {} if elsewhere else {"scopes_supported": ["openid", "profile", "offline_access"]}
        return JSONResponse(
            {
                "issuer": issuer,
                "authorization_endpoint": issuer + AUTHORIZE,
                "token_endpoint": issuer + TOKEN,
                "introspection_endpoint": issuer + INTROSPECT,
                "jwks_uri": issuer + JWKS,
                "userinfo_endpoint": issuer + USERINFO,
                "response_types_supported": ["code"],
                "response_modes_supported": ["query"],
                "grant_types_supported": [
                    "authorization_code",
                    "refresh_token",
                    agent_tokens.GRANT,
                ],
                "subject_types_supported": ["pairwise"],
                "id_token_signing_alg_values_supported": ["EdDSA"],
                **scopes,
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
                    "sid",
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
                "backchannel_logout_supported": True,
                "backchannel_logout_session_supported": True,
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
            return _problem(request, "too many requests; wait a while", 429, "busy")
        guards.oauth.add(key)
        query = request.query_params
        if len(query) > MAX_PARAMS or any(len(query.getlist(k)) > 1 for k in query):
            return _problem(request, "a parameter is repeated or there are too many", 400)
        params = dict(query.items())
        if any(len(v) > MAX_PARAM_LENGTH for v in params.values()):
            return _problem(request, "a parameter is too long", 400)
        try:
            found = core.oidc.start(issuer=issuer, params=params)
        except RequestError as exc:
            # Never redirect to an address we cannot trust: say it here instead.
            return _problem(request, str(exc), 400, PROBLEMS.get(str(exc), "general"))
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
            return _problem(
                request, "the sign-in request is unknown or has expired", 404, "expired"
            )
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
            if form.get("grant_type") == agent_tokens.GRANT:
                # An agent proves itself with its own MVD credential, not as a client.
                if request.headers.get("authorization") is not None or "client_id" in form:
                    raise OAuthError("invalid_request", "send only the subject token", 400)
                answer = agent_tokens.exchange(
                    core,
                    issuer=issuer,
                    subject_token=form.get("subject_token", ""),
                    subject_token_type=form.get("subject_token_type", ""),
                    audience=form.get("audience", ""),
                    requested_token_type=form.get("requested_token_type"),
                )
                return JSONResponse(answer, headers={**NO_STORE, **CORS})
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
            if exc.error in ("invalid_grant", "invalid_client", "invalid_target"):
                guards_of(request).failures.add(client_key(request))
                audit_failed_auth(request, "oidc-token")
            extra = {"WWW-Authenticate": 'Basic realm="mvd"'} if by_basic else None
            return _error(exc, extra if exc.status == 401 else None)
        return JSONResponse(answer, headers={**NO_STORE, **CORS})

    @api.post(INTROSPECT)
    async def introspect(request: Request) -> JSONResponse:
        """RFC 7662 for agent tokens; only a confidential registered service may ask, and
        only about tokens made for itself."""
        issuer = _need_issuer(core, request)
        try:
            refuse_if_throttled(request)
        except HTTPException:
            return _error(OAuthError("slow_down", "too many failed attempts; wait a while", 429))
        by_basic = False
        try:
            form = await _form(request)
            client_id, secret, by_basic = _client_auth(request, form)
            if secret is None:
                raise OAuthError("invalid_client", "client authentication failed", 401)
            service = core.oidc.authenticate_client(client_id, secret)
        except OAuthError as exc:
            if exc.error == "invalid_client":
                guards_of(request).failures.add(client_key(request))
                audit_failed_auth(request, "oidc-introspect")
            extra = {"WWW-Authenticate": 'Basic realm="mvd"'} if by_basic else None
            return _error(exc, extra if exc.status == 401 else None)
        answer = agent_tokens.introspect(core, service, form.get("token", ""), issuer=issuer)
        return JSONResponse(answer, headers=NO_STORE)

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

    def _one(request: Request, name: str, *, list_value: bool = True) -> str | None:
        """The single value of a forwarded header. A comma means a list of values (two
        proxies, or a client-added header) for a header that may hold one, but is a plain
        character in a URI."""
        values = request.headers.getlist(name)
        if len(values) != 1 or (list_value and "," in values[0]):
            return None
        return values[0].strip()

    def forward_auth(request: Request) -> Response:
        """Asked by the estate proxy before every request to a forward service (ADR 0005
        decision 4). 200 with the person in ``X-MVD-*`` headers; otherwise the answer the
        proxy hands the browser: a redirect to sign in, the callback's cookie, or 401/403."""
        issuer = _need_issuer(core, request)
        refused = Response(status_code=403, headers=NO_STORE)
        host = https_host(_one(request, "x-forwarded-host") or "")
        uri = _one(request, "x-forwarded-uri", list_value=False) or ""
        method = (_one(request, "x-forwarded-method") or "").upper()
        if (
            _one(request, "x-forwarded-proto") != "https"
            or not uri.startswith("/")
            or uri.startswith("//")
            or len(uri) > MAX_FORWARD_URI
            or not uri.isascii()
            or any(c in uri for c in "\r\n\\")
        ):
            return refused
        service = core.oidc.forward_service(host)
        if service is None or service.disabled:
            return refused
        cookies = request.cookies
        parts = urlsplit(uri)
        if parts.path == FORWARD_CALLBACK:
            try:
                query = _pairs(parts.query)
            except ValueError:
                return refused
            try:
                if "error" in query or "code" not in query or "state" not in query:
                    raise OAuthError("access_denied", "the sign-in was refused", 403)
                token, back = core.oidc.forward_finish(
                    service,
                    code=query["code"],
                    state=query["state"],
                    browser=cookies.get(BROWSER_COOKIE, ""),
                )
            except OAuthError as exc:
                if exc.error != "access_denied":
                    audit_failed_auth(request, "forward-sign-in")
                language = request.headers.get("accept-language", "").split(",")[0]
                answer = Response(
                    translate("oidc.forward.failed", language) + "\n",
                    403,
                    {**NO_STORE, "Content-Type": "text/plain; charset=utf-8"},
                )
                answer.delete_cookie(BROWSER_COOKIE, secure=True, httponly=True)
                return answer
            answer = RedirectResponse(back, 303, headers=NO_STORE)
            answer.set_cookie(
                FORWARD_COOKIE,
                token,
                max_age=FORWARD_SECONDS,
                secure=True,
                httponly=True,
                samesite="lax",
            )
            answer.delete_cookie(BROWSER_COOKIE, secure=True, httponly=True)
            return answer
        person = core.oidc.forward_user(service, cookies.get(FORWARD_COOKIE, ""))
        if person is not None:
            return Response(
                status_code=200,
                headers={
                    **NO_STORE,
                    USER_HEADER: person.subject,
                    # Percent-encoded UTF-8: a name never breaks or adds a header.
                    NAME_HEADER: quote(person.name, safe=" "),
                    AUTH_TIME_HEADER: str(person.auth_time),
                    AMR_HEADER: " ".join(person.amr),
                },
            )
        accept = request.headers.get("accept", "")
        if method not in ("GET", "HEAD") or "text/html" not in accept:
            # A script or form gets no redirect it cannot follow; a page reload signs in.
            return Response(status_code=401, headers=NO_STORE)
        browser = cookies.get(BROWSER_COOKIE, "")
        if not 32 <= len(browser) <= 64:
            browser = secrets.token_urlsafe(32)
        params = core.oidc.forward_begin(
            service, issuer=issuer, return_url=f"https://{host}{uri}", browser=browser
        )
        answer = RedirectResponse(with_query(issuer + AUTHORIZE, params), 302, headers=NO_STORE)
        answer.set_cookie(
            BROWSER_COOKIE,
            browser,
            max_age=BROWSER_SECONDS,
            secure=True,
            httponly=True,
            samesite="lax",
        )
        return answer

    api.add_api_route(FORWARD_AUTH, forward_auth, methods=["GET", "HEAD"])
    return api


def _pairs(query: str) -> dict[str, str]:
    """The query of a callback address; a repeated name counts as missing."""
    parsed = parse_qs(query, keep_blank_values=True, max_num_fields=MAX_PARAMS)
    return {k: v[0] for k, v in parsed.items() if len(v) == 1}


class NewService(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    # Without redirect addresses the service is only a link on the Services page.
    redirect_uris: list[str] = Field(default_factory=list, max_length=10)
    # Default: true, but false for a service that never holds a secret (forward, or a link).
    confidential: bool | None = None
    logout_uri: str | None = Field(default=None, max_length=2000)
    forward: bool = False
    label: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=2000)


class NewSecret(BaseModel):
    """How long the old secret still works; without a body it stops at once."""

    model_config = ConfigDict(extra="forbid")

    grace_hours: int = Field(default=0, ge=0, le=24 * 7)


class ServiceChange(BaseModel):
    """What to change; a field that is not in the body stays as it is."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=2000)
    redirect_uris: list[str] = Field(default_factory=list, max_length=10)
    logout_uri: str | None = Field(default=None, max_length=2000)
    forward: bool = False
    # Only when the service gets its first redirect addresses: false for no secret.
    confidential: bool = True


def api_routes(api: APIRouter, core: Core) -> None:
    """The service registry and the sign-in page's API under ``/api/core``."""
    manage = "core.service.manage"

    @api.get("/services")
    def services(who: CallerDep) -> list[dict[str, object]]:
        return perform(
            core, who, "core.service.read", lambda: [s.to_json() for s in core.oidc.services()]
        )

    @api.get("/services/{name}/connect")
    def connect_service(name: str, who: CallerDep, request: Request) -> dict[str, object]:
        """What the app needs to sign people in through MVD, and who may: their names only for
        somebody who may read who has which rights."""

        def run() -> tuple[Service, list[str] | None]:
            service = core.oidc.service(name)
            if service is None:
                raise UnknownService(name)
            # The same two rights as the overview of who may do what (web_principals.py).
            reads = ("core.principal.read", "core.role.read")
            if not all(core.permissions.allowed(who, right) for right in reads):
                return service, None
            people = (p for p in core.identities.all() if p.kind is Kind.PERSON and p.active)
            may = [p for p in people if core.permissions.allowed(p, USE_ACTION, service.scope)]
            return service, sorted((p.name for p in may), key=str.casefold)

        try:
            service, people = perform(core, who, "core.service.read", run)
        except UnknownService as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        issuer = issuer_of(core, request) if service.sign_in == "oidc" else None
        return {
            "issuer": issuer,
            "discovery": issuer + DISCOVERY if issuer else None,
            "people": people,
        }

    @api.post("/services", status_code=201)
    def add_service(body: NewService, who: CallerDep, request: Request) -> dict[str, object]:
        person_strong(request, who, manage, f"register {body.name}")
        confidential = body.confidential
        if confidential is None:
            confidential = bool(body.redirect_uris) and not body.forward

        def run() -> tuple[Service, str | None]:
            return core.oidc.register(
                body.name,
                body.redirect_uris,
                confidential=confidential,
                logout_uri=body.logout_uri,
                by=who,
                forward=body.forward,
                label=body.label,
                url=body.url,
            )

        try:
            service, secret = perform(
                core,
                who,
                manage,
                run,
                scope=_scope(body.name),
                detail=(
                    f"register uris={len(body.redirect_uris)} confidential={confidential}"
                    f" forward={body.forward}"
                ),
                outcome_detail=lambda r: f"client={r[0].client_id}",
            )
        except ServiceError as exc:
            raise bad_request(exc) from None
        # The secret is shown here once; only its digest is kept.
        return {**service.to_json(), "client_secret": secret}

    @api.put("/services/{name}")
    def change_service(
        name: str, body: ServiceChange, who: CallerDep, request: Request
    ) -> dict[str, object]:
        person_strong(request, who, manage, f"update {name}")
        changes = body.model_dump(include=body.model_fields_set)
        # The audit names the fields and how many redirect addresses there are now, never an
        # address.
        detail = "update " + ",".join(sorted(changes))
        try:
            service, secret = perform(
                core,
                who,
                manage,
                lambda: core.oidc.update(name, changes),
                scope=_scope(name),
                detail=detail,
                outcome_detail=lambda r: (
                    f"uris={len(r[0].redirect_uris)} sign-in={r[0].sign_in}"
                    f" new-secret={r[1] is not None}"
                ),
            )
        except UnknownService as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        except ServiceError as exc:
            raise bad_request(exc) from None
        # A new secret (first redirect addresses only) is shown here once.
        return {**service.to_json(), "client_secret": secret}

    @api.post("/services/{name}/enable")
    def enable_service(name: str, who: CallerDep, request: Request) -> dict[str, bool]:
        person_strong(request, who, manage, f"enable {name}")
        try:
            changed = perform(
                core,
                who,
                manage,
                lambda: core.oidc.enable(name),
                scope=_scope(name),
                detail="enable",
            )
        except ServiceError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        return {"disabled": False, "changed": changed}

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
    def rotate_secret(
        name: str, who: CallerDep, request: Request, body: NewSecret | None = None
    ) -> dict[str, str]:
        hours = body.grace_hours if body else 0
        until = f" grace_hours={hours}" if hours else ""
        person_strong(request, who, manage, f"rotate-secret {name}{until}")
        try:
            secret = perform(
                core,
                who,
                manage,
                lambda: core.oidc.rotate_secret(name, grace=timedelta(hours=hours)),
                scope=_scope(name),
                detail=f"rotate-secret{until}",
            )
        except oidc.NoOldSecret as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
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
