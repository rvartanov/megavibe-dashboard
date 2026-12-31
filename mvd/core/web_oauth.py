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
from pydantic import BaseModel, Field, StringConstraints

from mvd.core.builtin import had_a_key
from mvd.core.context import Core
from mvd.core.identity import DEFAULT_TOKEN_DAYS, MACHINE, MAX_TOKEN_DAYS, Kind, Principal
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
from mvd.core.permissions import GrantError, Mode, strictest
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


def resource_metadata_url(issuer: str) -> str:
    return issuer + RESOURCE_METADATA + MCP_RESOURCE_PATH


def challenge(core: Core, request: Request) -> str:
    """The ``WWW-Authenticate`` value of a refused MCP request: where to find out how to
    sign in (RFC 9728 section 5.1), when OAuth is on for this address."""
    issuer = issuer_of(core, request)
    if issuer is None:
        return "Bearer"
    return f'Bearer resource_metadata="{resource_metadata_url(issuer)}", scope="{MCP_SCOPE}"'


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
                "resource": canonical_resource(issuer),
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


class SeparateGrant(BaseModel):
    """One right for a connection's own role: a permission template or one action."""

    role: str | None = None
    pattern: str | None = None
    scope: str | None = None
    mode: Mode = Mode.FREE


class OAuthDecision(BaseModel):
    approve: bool
    role: str | None = None
    # More roles for the same connection (plan step 0c): their rights add up, each ends
    # with its own assignment.
    also: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]] = Field(
        default_factory=list, max_length=4
    )
    # Instead of a role: separate rights, which become a role of this connection alone
    # (ADR 0003: an assignment always carries a whole role).
    grants: list[SeparateGrant] | None = Field(default=None, min_length=1, max_length=30)
    name: str | None = Field(default=None, min_length=1, max_length=48)
    # Instead of all that: the id of an agent that exists. It keeps its name, roles, tasks and
    # conversations, and this sign-in takes the place of the one it had (ADR 0028 decision 8).
    replaces: str | None = Field(default=None, pattern=r"^p_[0-9a-f]{16}$")
    days: int = Field(default=DEFAULT_TOKEN_DAYS, ge=1, le=MAX_TOKEN_DAYS)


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
        if body.replaces is not None:
            if body.name or body.role or body.grants or body.also:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "an agent that exists keeps its name and roles"
                )
            return {"redirect": _reconnect(core, who, request_id, body.replaces, body.days)}
        if body.name is None or (body.role is None) == (body.grants is None):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "choose a name and either a role or separate rights"
            )
        if body.grants is not None:
            if body.also:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "more roles go with a role, not separate rights"
                )
            return {"redirect": _connect_with_rights(core, who, request_id, body)}
        role_id, name = body.role, body.name
        assert role_id is not None  # noqa: S101 (checked above)
        also = list(dict.fromkeys(r for r in body.also if r != role_id))
        for extra in also:
            found = core.roles.role(extra)
            if found is None or not found.active:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "one of these roles is unknown")
        # Each further role is a change of its own: it is held like the first, and when
        # any of them needs an approval the combined change is refused (one approval
        # records one action), so the person connects with fewer roles.
        modes = [core.permissions.mode(who, manage, f"role:{r}") for r in also]
        if None in modes:
            refused = also[modes.index(None)]
            core.audit.append(who.actor, manage, f"connect name={name} role={refused}", "denied")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "role_not_allowed", "message": "you may not give one of these roles"},
            )
        if Mode.APPROVE in modes:
            guarded = also[modes.index(Mode.APPROVE)]
            core.audit.append(who.actor, manage, f"connect name={name} role={guarded}", "denied")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {
                    "code": "roles_need_approval",
                    "message": "one of these roles needs an approval here; connect with fewer",
                },
            )

        def run() -> tuple[Principal, str, str]:
            entity, assignment, _ = core.roles.connect(
                role_id, name, by=who, days=body.days, via=None
            )
            extras = [core.roles.assign(r, by=who, principal=entity).id for r in also]
            redirect = core.oauth.approve(
                request_id, entity=entity, assignment=assignment.id, days=body.days, by=who
            )
            return entity, " ".join([assignment.id, *extras]), redirect

        try:
            _, _, redirect = perform(
                core,
                who,
                manage,
                run,
                scope=f"role:{role_id}",
                detail=f"connect name={name} via=oauth days={body.days}"
                + (f" also={' '.join(also)}" if also else ""),
                outcome_detail=lambda r: f"principal={r[0].id} assignment={r[1]}",
                at_least=strictest([m for m in modes if m is not None] + [Mode.FREE]),
            )
        except (RoleError, GrantError) as exc:
            raise bad_request(exc) from None
        except OAuthError as exc:
            raise HTTPException(exc.status, exc.description) from None
        return {"redirect": redirect}


def _reconnectable(core: Core, who: Principal, client: str) -> list[dict[str, Any]]:
    """The agents whose sign-in this person may replace (:func:`_reconnect`), those that this
    same app used before first."""
    before = core.oauth.principals_of(client)
    with_key = {p.id for *_, p in core.identities.working_tokens()}
    found = []
    for agent in core.identities.all():
        roles = core.roles.live_roles_direct(agent) if agent.kind is Kind.AGENT else []
        if not agent.active or not roles or not had_a_key(core, agent):
            continue
        if agent.name.startswith(MACHINE):  # a machine never changes into an app
            continue
        try:
            core.roles.check_credential(roles[0][1], by=who, assignment_id=roles[0][0])
        except RoleError:
            continue
        names = [name for _, _, name in roles]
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


def _reconnect(core: Core, who: Principal, request_id: str, agent_id: str, days: int) -> str:
    """Approve for an agent that exists: it keeps everything, and every sign-in of an app it had
    stops. By the rule for renewing its key, because the app can then do what the agent may."""
    manage = "core.role.manage"
    agent = core.identities.present(agent_id)
    roles = core.roles.live_roles_direct(agent) if agent is not None else []
    if (
        agent is None
        or agent.kind is not Kind.AGENT
        or not agent.active
        or agent.name.startswith(MACHINE)
        or not roles
        or not had_a_key(core, agent)  # MVD's own agent never signs in from outside
    ):

        def unknown() -> str:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")

        return perform(core, who, manage, unknown, detail=f"reconnect principal={agent_id}")
    # The app acts as all these roles at once, so each is held like the first.
    modes = [core.permissions.mode(who, manage, f"role:{role}") for _, role, _ in roles]
    if None in modes or Mode.APPROVE in modes:
        core.audit.append(who.actor, manage, f"reconnect principal={agent_id}", "denied")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "role_not_allowed", "message": "you may not give one of these roles"}
            if None in modes
            else {
                "code": "roles_need_approval",
                "message": "one of these roles needs an approval here; connect with fewer",
            },
        )
    assignment, role_id, _ = roles[0]

    def run() -> tuple[str, str]:
        core.roles.check_credential(role_id, by=who, assignment_id=assignment)
        ended = {c.id for c in core.oauth.connections(agent.id)}
        location = core.oauth.approve(
            request_id, entity=agent, assignment=assignment, days=days, by=who, replace=True
        )
        [made] = {c.id for c in core.oauth.connections(agent.id)} - ended
        return location, f"connection={made} ended={','.join(sorted(ended)) or 'none'}"

    try:
        location, _ = perform(
            core,
            who,
            manage,
            run,
            scope=f"role:{role_id}",
            detail=f"reconnect principal={agent_id} via=oauth days={days}",
            outcome_detail=lambda r: r[1],
            at_least=strictest([m for m in modes if m is not None] + [Mode.FREE]),
        )
        return location
    except RoleError as exc:
        raise bad_request(exc) from None
    except OAuthError as exc:
        raise HTTPException(exc.status, exc.description) from None


def _connect_with_rights(core: Core, who: Principal, request_id: str, body: OAuthDecision) -> str:
    """Approve with separate rights: one transaction makes a role for the connection alone,
    gives it the rights (each checked as a grant by ``who``: nobody gives what they do not
    hold), connects the client to it and approves the request."""
    name, grants = body.name, body.grants or []
    assert name is not None  # noqa: S101 (checked by the caller)
    # Making a role and giving it rights is two actions in one change. An approval records
    # one action and who may decide it, so a combined change cannot be approved safely: when
    # either action needs an approval, separate rights are refused and a role is the way.
    grant_mode = core.permissions.mode(who, "core.grant.manage", None)
    if grant_mode is None:
        perform(core, who, "core.grant.manage", lambda: None)  # records the refusal, 403
    role_mode = core.permissions.mode(who, "core.role.manage", None)
    if Mode.APPROVE in (grant_mode, role_mode):
        core.audit.append(
            who.actor, "core.grant.manage", f"connect name={name} via=oauth", "denied"
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "rights_need_approval",
                "message": "giving separate rights needs an approval here; connect with a role",
            },
        )

    def run() -> tuple[Principal, str, str, str]:
        role = core.roles.create_role(
            core.roles.free_name(f"{name[:38]}-rights"),
            by=who,
            description=f"Rights of the connection {name} (OAuth)",
        )
        for wanted in grants:
            core.permissions.grant_holder(
                role.holder,
                by=who,
                role=wanted.role,
                pattern=wanted.pattern,
                scope=wanted.scope,
                mode=wanted.mode,
            )
        entity, assignment, _ = core.roles.connect(role.id, name, by=who, days=body.days, via=None)
        redirect = core.oauth.approve(
            request_id, entity=entity, assignment=assignment.id, days=body.days, by=who
        )
        return entity, assignment.id, role.id, redirect

    rights = " ".join(f"{g.role or g.pattern}@{g.scope or '*'}:{g.mode.value}" for g in grants)
    try:
        _, _, _, redirect = perform(
            core,
            who,
            "core.role.manage",
            run,
            detail=(f"connect name={name} via=oauth days={body.days}" + f" rights={rights}")[:600],
            outcome_detail=lambda r: f"role={r[2]} principal={r[0].id} assignment={r[1]}",
            at_least=grant_mode or Mode.FREE,
        )
    except (RoleError, GrantError) as exc:
        raise bad_request(exc) from None
    except OAuthError as exc:
        raise HTTPException(exc.status, exc.description) from None
    return redirect
