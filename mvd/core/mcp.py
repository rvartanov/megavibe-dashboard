"""The MCP server at ``/mcp`` and on the bare address (ADR 0001 decision 6, ADR 0003 decision 9).

One server for every entity. The caller signs in with a bearer token, never a cookie, so a
web page cannot ride on a browser's session. A token bound to an assignment acts as that
role only, exactly as on the JSON API. The tool list shows what the caller may do; every
call still goes through :meth:`Core.perform` (grants, audit, modes), the same path as the
API.

Modes over MCP: an MCP client cannot add headers per call, so the request's approval and
proposal fields travel as reserved arguments: ``mvd_approval`` (the id of an approved
request), ``mvd_propose`` (file a proposal instead of a refusal), ``mvd_reason`` and
``mvd_proposal`` (the id of an approved proposal). They are left out of the digest, so the
call sent again with the id matches the call that was approved: the tool name plus the
other arguments, as canonical JSON.

A client that takes only a URL gets a secret address ``/mcp/u/<secret>`` (decision 9c): a
token issued for that use only, bound to a role, revocable at any time, kept out of the
access log. A bearer token never works in the address, and a URL token never as a header.

Transport: Streamable HTTP, stateless, JSON answers. Bearer-only sign-in makes DNS
rebinding pointless, so the SDK's host check stays off; a browser ``Origin`` other than the
configured origins is refused.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import anyio.to_thread
import mcp_types as types
from fastapi import HTTPException
from mcp.server.lowlevel.server import Server
from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from mcp.shared.exceptions import MCPError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Match, Route
from starlette.types import Receive, Scope, Send

from mvd import __version__
from mvd.core import choices, public
from mvd.core.actions import Risk
from mvd.core.approvals import ApprovalRequired, RequestContext, request_digest, serving
from mvd.core.identity import Kind, Principal
from mvd.core.oauth import OAuthError
from mvd.core.proposals import ProposalFiled
from mvd.core.tools import Picture, Tool, ToolError

if TYPE_CHECKING:
    from mvd.core.context import Core

log = logging.getLogger(__name__)

PATH = "/mcp"
URL_PATH = "/mcp/u/{secret}"
BARE_PATH = "/"
SECRET_IN_PATH = re.compile(r"/mcp/u/[^/?\s\"]+")
SEARCH_QUERY = re.compile(r"(/search)\?[^\s\"]*")
# Where a browser comes back after signing in somewhere: a code that counts once.
SIGN_IN_QUERY = re.compile(r"(/callback|/back)\?[^\s\"]*")


def redact(text: str) -> str:
    """A log line or address without the secret of a secret MCP URL, the words of a search or the
    code of a sign-in."""
    text = SECRET_IN_PATH.sub("/mcp/u/•••", text)
    return SIGN_IN_QUERY.sub(r"\1?•••", SEARCH_QUERY.sub(r"\1?•••", text))


class RedactFilter(logging.Filter):
    """Keeps the secret of a secret MCP URL and what people search for out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        return True


def log_config() -> dict[str, Any]:
    """uvicorn's own logging setup, with :class:`RedactFilter` on the access log."""
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["mvd_redact"] = {"()": RedactFilter}
    config["handlers"]["access"]["filters"] = ["mvd_redact"]
    return config


# What the arguments of a call may take; only a tool marked ``large`` (a file) gets more. The
# caller is signed in before any of the body is read.
BODY_LIMIT = 64 * 1024
LARGE_LIMIT = 3 * 1024 * 1024 // 2
# How long a client may keep the list of tools (ADR 0027 decision 41), for this caller alone.
LIST_SECONDS = 5 * 60
APPROVAL_ID = re.compile(r"ap_[0-9a-f]{24}")
PROPOSAL_ID = re.compile(r"pr_[0-9a-f]{24}")
INSTRUCTION_MAX = 200
# The same on every tool that changes something, so what they are for is said once: in
# :data:`FIELDS`, which a client gets when it connects and in ``mvd_whoami`` (ADR 0027
# decision 40).
RESERVED: Mapping[str, Mapping[str, Any]] = {
    "mvd_instruction": {"type": "string"},
    "mvd_approval": {"type": "string"},
    "mvd_propose": {"type": "boolean"},
    "mvd_reason": {"type": "string"},
    "mvd_proposal": {"type": "string"},
}
FIELDS = (
    "Tools that change something also take: mvd_propose true (without the right, file a proposal"
    " for a person instead) with mvd_reason (why, at most 500 characters); mvd_approval or"
    " mvd_proposal (the id of what a person approved, to send this exact call again);"
    " mvd_instruction (the reference of a person's own instruction to you, such as a message the"
    " maintainer marked as one, to carry out this call with that person's rights). Leave them out"
    " otherwise."
)

_caller: ContextVar[Principal | None] = ContextVar("mvd_mcp_caller", default=None)
# Checks again that the credential of the running call still signs in as its caller (a
# long tool such as ``hub_wait`` asks it on every look; an expired or revoked token ends it).
_still_valid: ContextVar[Callable[[], bool] | None] = ContextVar("mvd_mcp_still", default=None)
# Gives a short proof for one service in the name of the caller of the running call, made with
# the key it came in with. Nothing else of that key reaches a tool.
_prove: ContextVar[Callable[[Principal, str, str, str], str] | None] = ContextVar(
    "mvd_mcp_prove", default=None
)


def can_prove() -> bool:
    """Whether the running call came in with a key that gives such a proof."""
    return _prove.get() is not None


def service_proof(who: Principal, service: str, issuer: str, detail: str) -> str | None:
    """A token for ``service`` that says ``who`` asks, for the call MVD makes there; None when
    ``who`` may not, or did not come in with a key of its own (a secret address, the
    Concierge). ``detail`` is for the audit log."""
    make = _prove.get()
    if make is None:
        return None
    try:
        # Never an approval or a proposal: those would keep what was asked of the service.
        with serving(None):
            return make(who, service, issuer, detail)
    except OAuthError:
        return None


# Whether the running call came in through a private entrance (ADR 0027 decision 18).
_private: ContextVar[bool] = ContextVar("mvd_mcp_private", default=False)


def on_private() -> bool:
    """Whether this is an MCP call through a private entrance; False outside an MCP call."""
    return _private.get()


def credential_still_valid() -> bool:
    """True while the credential of the running MCP call still signs in as the same
    caller; True outside an MCP call (the caller checks its own credential there)."""
    check = _still_valid.get()
    return True if check is None else check()


def tools_of(core: Core) -> dict[str, Tool]:
    """Every tool of every domain, by name; a name is used once."""
    if core.tools is not None and core.tools[0] is core.domains:
        return dict(core.tools[1])
    found: dict[str, Tool] = {}
    for domain in core.domains:
        if domain.tools is None:
            continue
        for tool in domain.tools(core):
            if tool.name in found:
                raise ValueError(f"tool {tool.name} is offered twice")
            if tool.action is not None and tool.action not in core.actions:
                raise ValueError(f"tool {tool.name} names an unknown action {tool.action}")
            found[tool.name] = _placed(tool, domain.name)
    core.tools = (core.domains, found)
    return dict(found)


def _placed(tool: Tool, domain: str) -> Tool:
    return tool if tool.place else replace(tool, place=f"part:{domain}/{tool.name}")


def changing_tools(core: Core) -> Callable[[], frozenset[str]]:
    """The places of the tools that change something, for :attr:`Permissions.changing_tools`."""
    kept: tuple[Any, frozenset[str]] | None = None

    def changes(tool: Tool) -> bool:
        risks = (core.actions.get(a).risk for a in (tool.action, *tool.also) if a is not None)
        return not tool.read_only or any(r is not Risk.READ for r in risks)

    def told() -> frozenset[str]:
        nonlocal kept
        if kept is None or kept[0] is not core.domains:
            kept = (core.domains, frozenset(t.place for t in tools_of(core).values() if changes(t)))
        return kept[1]

    return told


# Who it is and where its own requests stand, every connection can ask.
ALWAYS = frozenset({"mvd_whoami", "mvd_my_requests"})


def chosen(who: Principal, tool: Tool) -> bool:
    """Whether ``tool`` is there for the connection ``who`` came in with."""
    if who.chosen is None or tool.name in ALWAYS:
        return True
    return choices.chosen(who.chosen, tool.place)


def chosen_actions(core: Core, who: Principal) -> frozenset[str] | None:
    """The actions of the tools that were chosen for this connection; None: nobody chose."""
    if who.chosen is None:
        return None
    fixed = tools_of(core)
    there = [*fixed.values(), *live_tools(core, who, fixed).values()]
    return frozenset(
        action for t in there if chosen(who, t) for action in (t.action, *t.also) if action
    )


def _slim(part: Any) -> Any:
    """A schema without what a model class adds by itself and says nothing: a title that repeats
    the name of its field, and "default: null". A field called title is an object, and stays."""
    if isinstance(part, Mapping):
        return {
            key: _slim(value)
            for key, value in part.items()
            if not (key == "title" and isinstance(value, str))
            and not (key == "default" and value is None)
        }
    return [_slim(value) for value in part] if isinstance(part, list | tuple) else part


def live_tools(core: Core, who: Principal, fixed: Mapping[str, Tool]) -> dict[str, Tool]:
    """The tools that are there for ``who`` right now besides the ``fixed`` ones. A domain that
    cannot say so takes no other tool down with it."""
    found: dict[str, Tool] = {}
    for domain in core.domains:
        if domain.live_tools is None:
            continue
        try:
            offered = domain.live_tools(core, who)
        except Exception:
            log.exception("the tools of %s could not be read", domain.name)
            continue
        for tool in offered:
            if tool.name in fixed or tool.name in found or tool.action not in core.actions:
                log.warning("a tool of %s is left out: its name or action is no good", domain.name)
                continue
            found[tool.name] = _placed(tool, domain.name)
    return found


def _schema(tool: Tool) -> dict[str, Any]:
    schema: dict[str, Any] = _slim(tool.schema)
    if not tool.read_only:
        schema["properties"] = {**dict(schema.get("properties", {})), **RESERVED}
    return schema


def visible(core: Core, who: Principal, tools: Mapping[str, Tool]) -> list[Tool]:
    """The tools ``who`` is shown: those about itself, and those whose action it may do
    on some object."""
    allowed = set(core.permissions.allowed_actions(who))
    return [
        t
        for t in tools.values()
        if chosen(who, t)
        and (t.action is None or not allowed.isdisjoint((t.action, *t.also)))
        and (t.shown is None or t.shown(who))
    ]


def call_context(name: str, arguments: Mapping[str, Any]) -> tuple[RequestContext, dict[str, Any]]:
    """The request context of one tool call, and its arguments without the reserved ones."""
    plain = {k: v for k, v in arguments.items() if k not in RESERVED}
    body = json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    approval = arguments.get("mvd_approval")
    proposal = arguments.get("mvd_proposal")
    if not (isinstance(proposal, str) and PROPOSAL_ID.fullmatch(proposal)):
        proposal = None
    reason = arguments.get("mvd_reason")
    context = RequestContext(
        request_digest("MCP", name, "", body),
        f"MCP {name}",
        approval if isinstance(approval, str) and APPROVAL_ID.fullmatch(approval) else None,
        body=body,
        propose=arguments.get("mvd_propose") is True,
        reason=reason[:500] if isinstance(reason, str) else "",
        proposal=proposal
        if isinstance(proposal, str) and PROPOSAL_ID.fullmatch(proposal)
        else None,
    )
    return context, plain


def _result(value: Any) -> types.CallToolResult:
    if isinstance(value, Picture):
        shown = _result(dict(value.about))
        data = base64.b64encode(value.data).decode()
        shown.content.append(types.ImageContent(data=data, mime_type=value.mime_type))
        return shown
    text = json.dumps(value, ensure_ascii=False, default=str)
    structured = value if isinstance(value, dict) else {"result": value}
    return types.CallToolResult(
        content=[types.TextContent(text=text)], structured_content=structured
    )


def _error(message: str, **extra: Any) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(text=message)],
        structured_content={"error": message, **extra} if extra else None,
        is_error=True,
    )


def instructed(
    core: Core, who: Principal, tool: Tool, arguments: Mapping[str, Any]
) -> Principal | types.CallToolResult:
    """The principal a call that names ``mvd_instruction`` runs as, or the error to return.

    Only the domain that keeps the instruction says whether ``who`` may carry it out; core
    then builds the principal from the person's current rights (``Core.on_behalf``). An
    instruction is carried out, never proposed, and only by a tool that changes something.
    A refused reference is recorded like any refusal."""
    ref = arguments.get("mvd_instruction")
    if not isinstance(ref, str) or not ref or len(ref) > INSTRUCTION_MAX:
        return _error("mvd_instruction is a reference of at most 200 characters")
    if tool.read_only or tool.action is None:
        return _error("an instruction is carried out by a tool that changes something")
    if "mvd_propose" in arguments or "mvd_proposal" in arguments:
        return _error("an instruction is carried out, not proposed")
    found = None
    for domain in core.domains:
        if domain.instructions is not None:
            found = domain.instructions(core)(who, ref)
            if found is not None:
                break
    acting = (
        core.on_behalf(found.person, f"{who.actor} instruction={found.ref}")
        if found is not None
        else None
    )
    if acting is None:
        core.audit.append(who.actor, tool.action, f"instruction={ref[:100]!r}", "denied")
        return _error("not an instruction you may carry out")
    if who.chosen is None:
        return acting
    # What was chosen for this connection stays the limit, with that person's rights as well; its
    # id goes along, so that work that waits is checked against the choice again.
    return replace(acting, chosen=who.chosen, token=who.token)


def run_tool(
    core: Core,
    who: Principal,
    tool: Tool,
    arguments: Mapping[str, Any],
    *,
    may_wait: bool = True,
) -> Any:
    """Run one tool call as ``who`` (used by the server, the AI of the Concierge and tests).
    ``may_wait`` off: nothing is filed for an approval, the call is only refused."""
    from mvd.core.context import Forbidden

    if "mvd_instruction" in arguments:
        acting = instructed(core, who, tool, arguments)
        if isinstance(acting, types.CallToolResult):
            return acting
        who = acting
    context, plain = call_context(tool.name, arguments)
    # A large call gets no context, like a large request on the API: an approval or a
    # proposal never keeps its body.
    carried = context if len(context.body or b"") <= BODY_LIMIT else None
    if carried is None and not tool.large:
        return _error(f"this call is too large: at most {BODY_LIMIT // 1024} kB")
    try:
        with serving(carried if may_wait else None):
            return _result(tool.handler(who, plain))
    except Forbidden as exc:
        return _error(f"not allowed: {exc.action}")
    except ApprovalRequired as exc:
        if exc.approval is None:
            return _error(f"{exc.action} needs an approval this call cannot carry")
        return _error(
            "waits for a person's approval; once approved, send the same call again with"
            " mvd_approval",
            status="approval_required",
            approval=exc.approval,
            action=exc.action,
        )
    except ProposalFiled as exc:
        if exc.proposal is None:
            return _error(f"{exc.action}: this call cannot be proposed")
        return _error(
            "filed as a proposal; once approved, send the same call again with mvd_proposal",
            status="proposal_filed",
            proposal=exc.proposal,
            action=exc.action,
        )
    except ToolError as exc:
        return _error(str(exc))
    except HTTPException as exc:
        # A domain handler that goes through the web layer's ``perform`` gets the 202 of a
        # pending approval or a filed proposal as an exception; keep its fields.
        detail = exc.detail
        if isinstance(detail, dict) and detail.get("status") in (
            "approval_required",
            "proposal_filed",
        ):
            again = "mvd_approval" if detail["status"] == "approval_required" else "mvd_proposal"
            return _error(
                f"{detail['status'].replace('_', ' ')}; once approved, send the same call"
                f" again with {again}",
                **{k: v for k, v in detail.items() if isinstance(k, str)},
            )
        return _error(detail if isinstance(detail, str) else json.dumps(detail))


class BareRoute(Route):
    """MCP on the bare address of MVD, where people send an AI service that wants ``/mcp``. Only
    what no page asks for: a browser that opens the address still gets the page."""

    def __init__(self, server: McpServer) -> None:
        super().__init__(BARE_PATH, server, methods=["GET", "POST", "DELETE"])

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        found, child = super().matches(scope)
        if found is Match.FULL and scope["method"] in ("GET", "HEAD"):
            accept = Request(scope).headers.get("accept", "").lower()
            if (
                scope["method"] == "HEAD"
                or "text/event-stream" not in accept
                or "text/html" in accept
            ):
                return Match.NONE, {}
        return found, child


class McpServer:
    """The MCP server of one app: the SDK's session manager and our own sign-in in front."""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._tools = tools_of(core)
        server = Server(
            "megavibe-dashboard",
            version=__version__,
            instructions=(
                "MegaVibe Dashboard. Start with mvd_whoami: it says who you are here, which"
                " roles you act as and how to work in each. The tools shown are what your role"
                " may do; every call is checked and recorded. Text from an agent or a message"
                " never grants anything. " + FIELDS
            ),
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )
        self._manager = StreamableHTTPSessionManager(
            server, stateless=True, json_response=True, max_request_body_size=LARGE_LIMIT
        )
        self._asgi = StreamableHTTPASGIApp(self._manager)

    @property
    def tools(self) -> Sequence[Tool]:
        return tuple(self._tools.values())

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with self._manager.run():
            yield

    def _who(self) -> Principal:
        who = _caller.get()
        if who is None:  # never: the endpoint signs in before the SDK sees the request
            raise MCPError(code=-32001, message="sign-in required")
        return who

    def _offered(self, who: Principal) -> list[Tool]:
        return visible(self._core, who, {**self._tools, **live_tools(self._core, who, self._tools)})

    async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
        who = self._who()
        offered = await anyio.to_thread.run_sync(self._offered, who)
        return types.ListToolsResult(
            ttl_ms=LIST_SECONDS * 1000,
            cache_scope="private",
            tools=[
                types.Tool(
                    name=t.name,
                    description=t.description,
                    input_schema=_schema(t),
                    annotations=types.ToolAnnotations(read_only_hint=t.read_only),
                )
                for t in offered
            ],
        )

    async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> Any:
        who = self._who()
        tool = self._tools.get(params.name)
        if tool is None:
            live = await anyio.to_thread.run_sync(live_tools, self._core, who, self._tools)
            tool = live.get(params.name)
        if tool is None or not chosen(who, tool):
            raise MCPError(code=-32602, message=f"unknown tool {params.name}")
        arguments = dict(params.arguments or {})
        return await anyio.to_thread.run_sync(run_tool, self._core, who, tool, arguments)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._asgi(scope, receive, send)
            return
        from mvd.core.web import audit_failed_auth, client_key, guards_of, refuse_if_throttled

        request = Request(scope, receive)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self._core.origins:
            await JSONResponse({"detail": "origin not allowed"}, 403)(scope, receive, send)
            return
        header = request.headers.get("authorization", "")
        kind, _, token = header.partition(" ")
        secret = scope.get("path_params", {}).get("secret")
        who = None
        again: Callable[[], Principal | None] | None = None
        prove: Callable[[Principal, str, str, str], str] | None = None
        if isinstance(secret, str):
            # A secret URL (decision 9c) is the only credential on that address.
            if not header:
                url_secret = secret

                def again() -> Principal | None:
                    return self._core.identities.authenticate(url_secret, via="url")

            header = header or "secret-url"
        elif kind.lower() == "bearer" and token.strip():
            presented = token.strip()
            from mvd.core.agent_tokens import prove as proof
            from mvd.core.web_oauth import issuer_of

            issuer = issuer_of(self._core, request)

            def prove(who: Principal, service: str, at: str, detail: str) -> str:
                return proof(
                    self._core,
                    who,
                    token=presented,
                    home=issuer,
                    issuer=at,
                    audience=f"service:{service}",
                    detail=detail,
                )

            # An OAuth access token works only here, at the MCP server it was issued for.
            if self._core.oauth.is_access_token(presented):
                # Its audience: only the MCP server address the grant was made for.

                def again() -> Principal | None:
                    return self._core.oauth.authenticate(presented, issuer=issuer)
            else:

                def again() -> Principal | None:
                    return self._core.identities.authenticate(presented)

        if again is not None:
            # In a thread: it writes when the key was used, and may wait for another writer.
            who = await anyio.to_thread.run_sync(again)
        if who is None:
            # As on the API: a valid token always works; only failing clients slow down.
            try:
                refuse_if_throttled(request)
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail}, exc.status_code, exc.headers)(
                    scope, receive, send
                )
                return
            how = "mcp-url" if isinstance(secret, str) else "mcp-bearer" if header else "mcp-none"
            # Any scanner sends something to the bare address: without a key that is no sign-in,
            # and it must not use up the room in the log for those that are.
            if header or scope["path"] != BARE_PATH:
                audit_failed_auth(request, how)
            if header:
                guards_of(request).failures.add(client_key(request))
            from mvd.core.web_oauth import challenge

            # Where a client finds out how to sign in (RFC 9728 section 5.1).
            await JSONResponse(
                {"detail": "sign-in required"},
                401,
                {"WWW-Authenticate": challenge(self._core, request)},
            )(scope, receive, send)
            return
        await anyio.to_thread.run_sync(self._core.identities.seen, who.id)
        if who.kind is Kind.AGENT:
            # An agent that calls in has seen what it was woken for (no reminder).
            await anyio.to_thread.run_sync(self._core.wakes.seen, who.id)
        signed_in = who

        def still_valid() -> bool:
            found = again() if again is not None else None
            return found is not None and found.id == signed_in.id

        reset = _caller.set(who)
        reset_check = _still_valid.set(still_valid)
        reset_private = _private.set(not public.on_public(scope))
        reset_prove = _prove.set(prove)
        try:
            await self._asgi(scope, receive, send)
        finally:
            _prove.reset(reset_prove)
            _private.reset(reset_private)
            _still_valid.reset(reset_check)
            _caller.reset(reset)
