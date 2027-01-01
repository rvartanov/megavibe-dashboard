"""OAuth for MCP clients over HTTP (ADR 0003 decisions 9a and 10); the rules are in
:mod:`mvd.core.oauth`, this module only translates HTTP.

Public endpoints: the protected resource metadata of ``/mcp`` (RFC 9728), the authorization
server metadata (RFC 8414), ``/oauth/authorize``, ``/oauth/token``, ``/oauth/register`` and
``/oauth/revoke``. The issuer is the configured public origin the request came in on; without
a configured origin OAuth is off (404), as passkeys are.

The authorization endpoint keeps the request and sends the browser to the consent page
(``/#/oauth?request=<id>``). There a person in a fresh browser session picks the role and
decides, through ``/api/core/oauth/requests/{id}``: the same checks and audit as connecting
a service with a token (``core.role.manage``).
"""

from __future__ import annotations

import re
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import Field, StringConstraints

from mvd.core import choices
from mvd.core.builtin import had_a_key
from mvd.core.connecting import (
    MAX_SINGLE,
    Modules,
    Places,
    Singles,
    checked,
    connect_new,
    said,
    way_in_mode,
)
from mvd.core.context import Core
from mvd.core.ends import End, KeyEnd
from mvd.core.identity import DEFAULT_TOKEN_DAYS, MACHINE, Kind, Principal
from mvd.core.oauth import (
    ACCESS_SECONDS,
    MCP_RESOURCE_PATH,
    MCP_SCOPE,
    SCOPES,
    OAuthError,
    RequestError,
    canonical_resource,
    with_query,
)
from mvd.core.roles import RoleError
from mvd.core.web import (
    BrowserDep,
    audit_failed_auth,
    bad_request,
    client_key,
    guards_of,
    perform,
    refuse_if_throttled,
    require_strong,
)

MAX_FORM_BYTES = 16 * 1024
RESOURCE_METADATA = "/.well-known/oauth-protected-resource"
SERVER_METADATA = "/.well-known/oauth-authorization-server"
AUTHORIZE = "/oauth/authorize"
TOKEN = "/oauth/token"  # noqa: S105 (a path, not a secret)
REGISTER = "/oauth/register"
REVOKE = "/oauth/revoke"
CONSENT = "/#/oauth?request="
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, MCP-Protocol-Version",
}


def issuer_of(core: Core, request: Request) -> str | None:
    """The configured origin whose host the request was sent to, or None."""
    rp = core.origins.at(request.headers.get("host"))
    return rp.origin if rp else None


def resource_metadata_url(issuer: str, path: str = MCP_RESOURCE_PATH) -> str:
    """Of the address the client used: a client compares what it finds there with that (RFC 9728
    section 3.3), and the bare address answers as MCP too."""
    return issuer + RESOURCE_METADATA + ("" if path == "/" else MCP_RESOURCE_PATH)


def challenge(core: Core, request: Request) -> str:
    """The ``WWW-Authenticate`` value of a refused MCP request: where to find out how to
    sign in (RFC 9728 section 5.1), when OAuth is on for this address."""
    issuer = issuer_of(core, request)
    if issuer is None:
        return "Bearer"
    where = resource_metadata_url(issuer, request.url.path)
    return f'Bearer resource_metadata="{where}", scope="{MCP_SCOPE}"'


def _need_issuer(core: Core, request: Request) -> str:
    issuer = issuer_of(core, request)
    if issuer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "OAuth is not set up for this address")
    return issuer


def _error(exc: OAuthError, status_code: int | None = None) -> JSONResponse:
    body = {"error": exc.error, "error_description": exc.description}
    return JSONResponse(body, status_code or exc.status, {**NO_STORE, **CORS})


async def _form(request: Request) -> dict[str, str]:
    """An ``application/x-www-form-urlencoded`` body; a repeated field is refused."""
    if "application/x-www-form-urlencoded" not in request.headers.get("content-type", ""):
        raise OAuthError("invalid_request", "send the fields form-encoded")
    body = await request.body()
    if len(body) > MAX_FORM_BYTES:
        raise OAuthError("invalid_request", "the request is too large")
    fields = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=False)
    if any(len(values) > 1 for values in fields.values()):
        raise OAuthError("invalid_request", "a field is repeated")
    return {key: values[0] for key, values in fields.items()}


def public_router(core: Core) -> APIRouter:
    """The endpoints an OAuth client talks to; mounted at the root of the app."""
    api = APIRouter()

    def resource_metadata(request: Request) -> JSONResponse:
        issuer = _need_issuer(core, request)
        return JSONResponse(
            {
                # The bare address has a document of its own, at the root.
                "resource": canonical_resource(issuer)
                if request.url.path.endswith(MCP_RESOURCE_PATH)
                else issuer,
                "authorization_servers": [issuer],
                "bearer_methods_supported": ["header"],
                "scopes_supported": [MCP_SCOPE],
                "resource_name": "MegaVibe Dashboard",
            },
            headers=CORS,
        )

    api.add_api_route(RESOURCE_METADATA, resource_metadata, methods=["GET"])
    api.add_api_route(RESOURCE_METADATA + MCP_RESOURCE_PATH, resource_metadata, methods=["GET"])

    @api.get(SERVER_METADATA)
    def server_metadata(request: Request) -> JSONResponse:
        issuer = _need_issuer(core, request)
        return JSONResponse(
            {
                "issuer": issuer,
                "authorization_endpoint": issuer + AUTHORIZE,
                "token_endpoint": issuer + TOKEN,
                "registration_endpoint": issuer + REGISTER,
                "revocation_endpoint": issuer + REVOKE,
                "scopes_supported": list(SCOPES),
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "revocation_endpoint_auth_methods_supported": ["none"],
                "client_id_metadata_document_supported": True,
                "authorization_response_iss_parameter_supported": True,
            },
            headers=CORS,
        )

    @api.options(RESOURCE_METADATA)
    @api.options(RESOURCE_METADATA + MCP_RESOURCE_PATH)
    @api.options(SERVER_METADATA)
    @api.options(TOKEN)
    @api.options(REGISTER)
    @api.options(REVOKE)
    def preflight() -> Response:
        return Response(status_code=204, headers=CORS)

    def busy(request: Request) -> bool:
        """Count one open OAuth request; True when this address sent too many lately."""
        guards = guards_of(request)
        key = client_key(request)
        if guards.oauth.blocked(key):
            return True
        guards.oauth.add(key)
        return False

    @api.get(AUTHORIZE)
    def authorize(request: Request) -> Response:
        issuer = _need_issuer(core, request)
        if busy(request):
            return JSONResponse({"detail": "too many requests; wait a while"}, 429)
        query = request.query_params
        if any(len(query.getlist(key)) > 1 for key in query):
            return JSONResponse({"detail": "a parameter is repeated"}, 400)
        state = query.get("state")
        try:
            pending = core.oauth.start(
                issuer=issuer,
                response_type=query.get("response_type"),
                client_id=query.get("client_id"),
                redirect_uri=query.get("redirect_uri"),
                code_challenge=query.get("code_challenge"),
                code_challenge_method=query.get("code_challenge_method"),
                state=state,
                resource=query.get("resource"),
                scope=query.get("scope"),
            )
        except RequestError as exc:
            # Never redirect to an address we cannot trust: say it here instead.
            return JSONResponse({"detail": str(exc)}, 400)
        except OAuthError as exc:
            client = core.oauth.client(query.get("client_id") or "")
            uri = query.get("redirect_uri") or (client.redirect_uris[0] if client else "")
            params = {"error": exc.error, "error_description": exc.description, "iss": issuer}
            if state is not None and len(state) <= 500:
                params["state"] = state
            return RedirectResponse(with_query(uri, params), 303)
        # A public agent entrance may send the person to the private address where their
        # passkey works; the request and its issuer stay as they are.
        return RedirectResponse((core.origins.consent or "") + CONSENT + pending.id, 303)

    @api.post(TOKEN)
    async def token(request: Request) -> JSONResponse:
        issuer = _need_issuer(core, request)
        try:
            refuse_if_throttled(request)
        except HTTPException:
            return _error(OAuthError("slow_down", "too many failed attempts; wait a while"), 429)
        try:
            form = await _form(request)
            client_id = form.get("client_id", "")
            if not client_id:
                raise OAuthError("invalid_client", "the client id is missing", 401)
            grant = form.get("grant_type")
            if grant == "authorization_code":
                tokens = core.oauth.exchange_code(
                    client_id=client_id,
                    code=form.get("code", ""),
                    redirect_uri=form.get("redirect_uri"),
                    verifier=form.get("code_verifier", ""),
                    resource=form.get("resource"),
                    issuer=issuer,
                )
            elif grant == "refresh_token":
                tokens = core.oauth.refresh(
                    client_id=client_id,
                    refresh_token=form.get("refresh_token", ""),
                    resource=form.get("resource"),
                    issuer=issuer,
                )
            else:
                raise OAuthError(
                    "unsupported_grant_type", "use authorization_code or refresh_token"
                )
        except OAuthError as exc:
            if exc.error in ("invalid_grant", "invalid_client"):
                guards_of(request).failures.add(client_key(request))
                audit_failed_auth(request, "oauth-token")
            return _error(exc)
        return JSONResponse(tokens.to_json(), headers={**NO_STORE, **CORS})

    @api.post(REGISTER)
    async def register(request: Request) -> JSONResponse:
        _need_issuer(core, request)
        if busy(request):
            return _error(OAuthError("slow_down", "too many requests; wait a while"), 429)
        body = await request.body()
        if len(body) > MAX_FORM_BYTES:
            return _error(OAuthError("invalid_client_metadata", "the request is too large"))
        try:
            import json

            client = core.oauth.register(json.loads(body))
        except ValueError:
            guards_of(request).failures.add(client_key(request))
            return _error(OAuthError("invalid_client_metadata", "send the metadata as JSON"))
        except OAuthError as exc:
            guards_of(request).failures.add(client_key(request))
            return _error(exc)
        return JSONResponse(
            {
                "client_id": client.id,
                "client_name": client.name,
                "redirect_uris": list(client.redirect_uris),
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
            201,
            {**NO_STORE, **CORS},
        )

    @api.post(REVOKE)
    async def revoke(request: Request) -> Response:
        _need_issuer(core, request)
        try:
            form = await _form(request)
        except OAuthError as exc:
            return _error(exc)
        core.oauth.revoke(form.get("token", ""))
        return Response(status_code=200, headers={**NO_STORE, **CORS})

    return api


MAX_SEPARATE_GRANTS = 30


def suggested_name(client: str) -> str:
    """A name for the connection from the client's own name: safe characters only, with room
    for a number."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", client.lower())
    return re.sub(r"^[^a-z0-9]+", "", slug)[:40].rstrip("._-") or "mcp-client"


class OAuthDecision(KeyEnd):
    approve: bool
    role: str | None = None
    # More roles for the same connection (plan step 0c): their rights add up, each ends
    # with its own assignment.
    also: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]] = Field(
        default_factory=list, max_length=4
    )
    # Single rights beside the roles, or instead of them (ADR 0028 decisions 3 and 7).
    grants: Singles = Field(default_factory=list, max_length=MAX_SINGLE)
    name: str | None = Field(default=None, min_length=1, max_length=48)
    # Instead of all that: the id of an agent that exists. It keeps its name, roles, tasks and
    # conversations, and this sign-in takes the place of the one it had (ADR 0028 decision 8).
    replaces: str | None = Field(default=None, pattern=r"^p_[0-9a-f]{16}$")
    # Of all the roles and single rights; the other end is that of the sign-in.
    gets_end: End = End()
    # What this sign-in sees of MVD itself (ADR 0027 decision 34). Not said: all that its rights
    # give, and for an agent that exists what its last sign-in saw.
    places: Places = None
    # The modules it sees; an agent that exists keeps those of its last sign-in.
    modules: Modules = Field(default_factory=list)


def api_routes(api: APIRouter, core: Core) -> None:
    """The consent screen's API under ``/api/core``."""
    manage = "core.role.manage"

    @api.get("/oauth/requests/{request_id}")
    def oauth_request(request_id: str, who: BrowserDep, request: Request) -> dict[str, Any]:
        # Asked here too, so the person signs in before they fill in the form.
        require_strong(request, who, "core.role.read", f"oauth request={request_id}")

        def run() -> dict[str, Any]:
            found = core.oauth.pending(request_id)
            if found is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "the request is unknown or expired")
            return {
                "id": found.id,
                "client": {
                    "name": found.client.name,
                    "host": found.client.host,
                    "registered": found.client.kind == "registered",
                },
                "redirect_host": urlsplit(found.redirect_uri).hostname or "",
                "access_minutes": ACCESS_SECONDS // 60,
                "suggested_name": core.roles.free_name(suggested_name(found.client.name)),
                "existing": _reconnectable(core, who, found.client.id),
            }

        return perform(core, who, "core.role.read", run)

    @api.post("/oauth/requests/{request_id}/decision")
    def oauth_decision(
        request_id: str, body: OAuthDecision, who: BrowserDep, request: Request
    ) -> dict[str, str]:
        require_strong(request, who, manage, f"oauth request={request_id}")
        if not body.approve:
            try:
                redirect = perform(core, who, "core.role.read", lambda: core.oauth.deny(request_id))
            except OAuthError as exc:
                raise HTTPException(exc.status, exc.description) from None
            return {"redirect": redirect}
        end = body.over(DEFAULT_TOKEN_DAYS)
        if body.replaces is not None:
            if body.name or body.role or body.grants or body.also or str(body.gets_end) != "never":
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "an agent that exists keeps its name and roles"
                )
            if body.modules:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "an agent that exists keeps its modules"
                )
            return {"redirect": _reconnect(core, who, request_id, body, end)}
        if body.name is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "choose a name")

        def approve(entity: Principal, assignment: str) -> str:
            return core.oauth.approve(
                request_id, entity=entity, assignment=assignment, days=end, by=who
            )

        try:
            made = connect_new(
                core,
                who,
                body.name,
                [r for r in (body.role, *body.also) if r],
                body.grants,
                days=end,
                gets_end=body.gets_end,
                via=None,
                finish=approve,
                places=body.places,
                modules=body.modules,
            )
        except OAuthError as exc:
            raise HTTPException(exc.status, exc.description) from None
        return {"redirect": str(made.answer)}


def _reconnectable(core: Core, who: Principal, client: str) -> list[dict[str, Any]]:
    """The agents whose sign-in this person may replace (:func:`_reconnect`), those that this
    same app used before first."""
    before = core.oauth.principals_of(client)
    with_key = {p.id for *_, p in core.identities.working_tokens()}
    found = []
    for agent in core.identities.all():
        if agent.kind is not Kind.AGENT or not agent.active or not had_a_key(core, agent):
            continue
        if agent.name.startswith(MACHINE):  # a machine never changes into an app
            continue
        try:
            core.roles.check_way_in(agent, by=who)
        except RoleError:
            continue
        names = [name for _, _, name in core.roles.live_roles_direct(agent)]
        found.append(
            {
                "id": agent.id,
                "name": agent.name,
                "roles": names,
                "same_app": agent.id in before,
                # Its keys go on working beside the new sign-in; the page says so.
                "keys": agent.id in with_key,
            }
        )
    return sorted(found, key=lambda a: (not a["same_app"], a["name"]))


def _reconnect(core: Core, who: Principal, request_id: str, body: OAuthDecision, days: End) -> str:
    """Approve for an agent that exists: it keeps everything, and every sign-in of an app it had
    stops. By the rule for renewing its key, because the app can then do what the agent may."""
    manage = "core.role.manage"
    agent_id = body.replaces or ""
    agent = core.identities.present(agent_id)
    roles = core.roles.live_roles_direct(agent) if agent is not None else []
    if (
        agent is None
        or agent.kind is not Kind.AGENT
        or not agent.active
        or agent.name.startswith(MACHINE)
        or not had_a_key(core, agent)  # MVD's own agent never signs in from outside
    ):

        def unknown() -> str:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")

        return perform(core, who, manage, unknown, detail=f"reconnect principal={agent_id}")
    scope, strict = way_in_mode(core, who, agent, f"reconnect principal={agent_id}")
    assignment = roles[0][0] if roles else ""

    def run() -> tuple[str, str]:
        core.roles.check_way_in(agent, by=who)
        if not roles and core.roles.paused_roles(agent):
            # The new sign-in would rest on no role at all, also after the role is resumed.
            raise RoleError("the role is disabled")
        ended = {c.id for c in core.oauth.connections(agent.id)}
        location = core.oauth.approve(
            request_id, entity=agent, assignment=assignment, days=days, by=who, replace=True
        )
        [made] = {c.id for c in core.oauth.connections(agent.id)} - ended
        if "places" in body.model_fields_set:
            sees = checked(core, body.places, choices.own_of(core.store, made))
            with core.store.unit() as conn:
                choices.put_own(conn, made, sees)
            core.audit.append(
                who.actor, manage, f"principal:{agent.id} connection={made} {said(sees)}", "ok"
            )
        return location, f"connection={made} ended={','.join(sorted(ended)) or 'none'}"

    try:
        location, _ = perform(
            core,
            who,
            manage,
            run,
            scope=scope,
            detail=f"reconnect principal={agent_id} via=oauth end={days}",
            outcome_detail=lambda r: r[1],
            at_least=strict,
        )
        return location
    except RoleError as exc:
        raise bad_request(exc) from None
    except OAuthError as exc:
        raise HTTPException(exc.status, exc.description) from None
