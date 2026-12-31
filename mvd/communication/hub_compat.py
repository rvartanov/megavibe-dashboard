"""The hub's ``/v0`` API on its old address, for agents that still hold a hub token.

ADR 0013 decision 12 and ``docs/migration/hub.md``: ``mvd serve --hub-compat HOST:PORT``
serves this small app next to MVD. It answers the hub routes agents use for conversations,
the inbox, the attention list, the handbook (wiki), the decision log, values and registers,
and the long poll ``GET /v0/wait``, with the hub's request shapes, and nothing else.

Who calls is said only by ``Authorization: Bearer hub_…``: the SHA-256 of the token is looked
up in ``comm_hub_token`` (imported by ``mvd hub import``), which names a principal. The token
grants nothing itself: every call goes through this domain's :class:`Service` or a domain's
registered MCP tool, so through :meth:`Core.perform` with that principal's current grants,
audited as on ``/mcp``. An unknown, expired or revoked token, a token of an inactive
principal, an MVD token and any other credential get the same ``401``. As in the hub, 30
failed attempts from one client address in 10 minutes give ``429`` for 10 minutes.

Old ids keep working: a conversation is shown as ``c_<hex>`` (stored as ``cv_<hex>``) and a
principal by its hub participant id where it had one; both forms are accepted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from mvd.communication import Service
from mvd.communication.conversations import (
    CONVERSATION_ID,
    READ_LIMIT,
    WAIT_DEFAULT,
    WAIT_SCOPES,
    Busy,
    Conflict,
    ConversationError,
    Ended,
    NotAssignee,
    NotFound,
    Stopped,
    TooMany,
)
from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.identity import SEEN_SECONDS, Kind, Principal
from mvd.core.proposals import ProposalFiled
from mvd.core.storage import utc_now
from mvd.core.tools import Tool, ToolError

log = logging.getLogger(__name__)

PREFIX = "/v0"
MAX_BODY = 64 * 1024  # the hub's limit
MAX_DEPTH = 100  # lists and objects inside each other; what walks through them has a limit too
AUTH_LIMIT = 200
FAILED_LIMIT = 30  # failed attempts per client address ...
FAILED_WINDOW = 600.0  # ... in this many seconds, as in the hub
HUB_TOKEN = re.compile(r"hub_[A-Za-z0-9_-]{36,76}")
HUB_CONVERSATION = re.compile(r"c_([0-9a-f]{16})")
LOOPBACK = frozenset({"127.0.0.1", "::1"})
# Keys that hold someone's literal content, never looked into: register entry data
# (translated by its field types, Ids.entry_out), register definitions, stored values.
LITERAL = frozenset({"data", "fields", "value", "text", "body"})
# Keys whose values name a conversation or a participant: the only ones rewritten on
# the way out. Everything else is a literal (text, keys, options, register data).
ID_KEYS = frozenset(
    {
        "id",
        "ref",
        "item",
        "conversation",
        "conversation_id",
        "author",
        "from",
        "to",
        "sender",
        "owner",
        "assignee",
        "created_by",
        "decided_by",
        "by",
        "mentions",
        "participant",
        "participants",
        "members",
    }
)


class Failure(Exception):
    """An answer in the hub's error shape: ``{"error": code, "message": text}``."""

    def __init__(
        self, status: int, code: str, message: str, headers: Mapping[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = dict(headers or {})


def _answer(status: int, data: Any, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        data,
        status_code=status,
        headers={"Cache-Control": "no-store", **(headers or {})},
        media_type="application/json; charset=utf-8",
    )


def _failed(exc: Failure) -> JSONResponse:
    return _answer(exc.status, {"error": exc.code, "message": exc.message}, exc.headers)


# -- tokens -------------------------------------------------------------------


def token_hash(token: str) -> str:
    """How the hub stored a token: the hex SHA-256 of its text."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def authenticate(core: Core, values: list[str], again: bool = False) -> Principal | None:
    """The principal behind exactly one ``Authorization: Bearer hub_…``, or None: an unknown,
    expired or revoked hub token, an inactive principal, or any other credential.
    ``again`` is a new look within one call, which is no new call."""
    if len(values) != 1 or len(values[0]) > AUTH_LIMIT or not values[0].startswith("Bearer "):
        return None
    token = values[0][len("Bearer ") :].strip()
    if not HUB_TOKEN.fullmatch(token):
        return None
    with core.store.reading() as conn:
        row = conn.execute(
            "SELECT principal, expires_at, revoked_at, id, last_used_at"
            " FROM comm_hub_token WHERE hash = ?",
            (token_hash(token),),
        ).fetchone()
    if row is None or row[2] is not None or (row[1] is not None and str(row[1]) <= _now()):
        return None
    who = core.identities.get(str(row[0]))
    if who is None or not who.active:
        return None
    core.identities.seen(who.id)
    if who.kind is Kind.AGENT and not again:
        # As on MVD's own API: an agent that calls in needs no reminder of its wake.
        core.wakes.seen(who.id)
    if not again:
        _used(core, str(row[3]), row[4])
    return who


def _used(core: Core, token_id: str, before: str | None) -> None:
    """The token was used now; written once a minute. Best effort, as ``Identities.seen``."""
    now = datetime.now(UTC)
    cutoff = (now - timedelta(seconds=SEEN_SECONDS)).isoformat(timespec="microseconds")
    if before is not None and before > cutoff:
        return
    try:
        with core.store.quiet() as conn:
            conn.execute(
                "UPDATE comm_hub_token SET last_used_at = ? WHERE id = ?",
                (now.isoformat(timespec="microseconds"), token_id),
            )
    except sqlite3.OperationalError as exc:
        log.warning("last use of a hub token not written: %s", exc)


def revoke(core: Core, token_id: str, actor: str) -> bool:
    """Mark one imported hub token revoked (audited); False when no live one has that id."""
    with core.store.atomic() as conn:
        done = conn.execute(
            "UPDATE comm_hub_token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (utc_now(), token_id),
        ).rowcount
        if done:
            core.audit.append(actor, "communication.hub_token.revoke", f"token={token_id}", "ok")
    return bool(done)


class _Throttle:
    """At most ``FAILED_LIMIT`` failed attempts per client address in ``FAILED_WINDOW``."""

    def __init__(self) -> None:
        self._events: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        times = [t for t in self._events.get(key, []) if now - t < FAILED_WINDOW]
        if times:
            self._events[key] = times
        else:
            self._events.pop(key, None)
        return times

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key, time.monotonic())) >= FAILED_LIMIT

    def add(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._events[key] = [*self._recent(key, now), now]
            if len(self._events) > 10_000:  # bound memory under a flood
                self._events.clear()


def client_address(request: Request) -> str:
    """The caller's address. Behind a proxy on this machine, the last ``X-Forwarded-For``
    entry is the one that proxy added (as the hub read it)."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if peer in LOOPBACK and forwarded:
        return forwarded.split(",")[-1].strip()[:64] or peer
    return peer


# -- ids ----------------------------------------------------------------------


@dataclass(frozen=True)
class Ids:
    """Hub participant ids and MVD principal ids, both ways."""

    to_principal: Mapping[str, str]
    to_hub: Mapping[str, str]

    @classmethod
    def load(cls, core: Core) -> Ids:
        with core.store.reading() as conn:
            rows = conn.execute("SELECT hub_id, principal FROM comm_hub_participant").fetchall()
        return cls({str(h): str(p) for h, p in rows}, {str(p): str(h) for h, p in rows})

    def principal(self, ref: object) -> object:
        return self.to_principal.get(ref, ref) if isinstance(ref, str) else ref

    def principals(self, refs: object) -> object:
        return [self.principal(r) for r in refs] if isinstance(refs, list) else refs

    def inward(self, data: Any, fields: list[dict[str, Any]]) -> Any:
        """Hub participant ids as principal ids in a register entry, in its ``participant``
        fields (and lists of them) only; every other value stays exactly as given."""
        if not isinstance(data, dict):
            return data
        people = _people_fields(fields)
        return {
            k: (self.principals(v) if isinstance(v, list) else self.principal(v))
            if k in people
            else v
            for k, v in data.items()
        }

    def entry_out(self, data: Any, fields: list[dict[str, Any]]) -> Any:
        """A register entry's data with the hub's participant ids, in its ``participant``
        fields (and lists of them) only; every other value stays exactly as stored."""
        if not isinstance(data, dict):
            return data
        people = _people_fields(fields)

        def hub(v: Any) -> Any:
            return self.to_hub.get(v, v) if isinstance(v, str) else v

        return {
            k: ([hub(x) for x in v] if isinstance(v, list) else hub(v)) if k in people else v
            for k, v in data.items()
        }

    def outward(self, value: Any, key: str | None = None) -> Any:
        """An MVD answer with the hub's ids: ``c_<hex>`` and participant ids.

        Only values under keys that name a conversation or a participant are rewritten
        (``ID_KEYS``); every other string (text, keys, enum options, entry data) is a
        literal and comes back exactly as stored."""
        if isinstance(value, dict):
            return {k: v if k in LITERAL else self.outward(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self.outward(v, key) for v in value]
        if isinstance(value, str) and (key is None or key in ID_KEYS):
            if CONVERSATION_ID.fullmatch(value):
                return "c_" + value[3:]
            if value.startswith("conv:") and CONVERSATION_ID.fullmatch(value[5:]):
                return "conv:c_" + value[8:]
            return self.to_hub.get(value, value)
        return value


def _people_fields(fields: list[dict[str, Any]]) -> set[Any]:
    """The names of a register's fields that hold participants."""
    return {
        f.get("name")
        for f in fields
        if isinstance(f, dict)
        and (
            f.get("type") == "participant"
            or (f.get("type") == "list" and f.get("of") == "participant")
        )
    }


def conversation_id(ref: str) -> str:
    """A conversation named the hub's way (``c_<hex>``) or MVD's (``cv_<hex>``)."""
    match = HUB_CONVERSATION.fullmatch(ref)
    return f"cv_{match.group(1)}" if match else ref


# -- request parts ------------------------------------------------------------


def _text(body: Mapping[str, Any], key: str, *, required: bool = True) -> Any:
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise Failure(400, "invalid", f"{key} must be a string")
    return value


def _whole(raw: object, key: str) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise Failure(400, "invalid", f"{key} must be a whole number")
    return raw


def _query_int(q: Mapping[str, str], key: str, default: int) -> int:
    raw = q.get(key, str(default))
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 15:
        raise Failure(400, "invalid", f"{key} must be a whole number")
    return int(raw)


def _query(q: Mapping[str, str], key: str, *, required: bool = True) -> str:
    raw = q.get(key, "")
    if required and not raw:
        raise Failure(400, "invalid", f"{key} is required")
    return raw


def _usable(parsed: object) -> None:
    """Refuses what no part of MVD can work with: half a character, a number of more than 64 bits,
    and values too deep inside each other. Level by level, so the depth cannot stop this check
    itself."""
    level = [parsed]
    for _ in range(MAX_DEPTH):
        inside: list[object] = []
        for value in level:
            if isinstance(value, dict):
                inside += value.keys()
                inside += value.values()
            elif isinstance(value, list):
                inside += value
            elif isinstance(value, str) and any("\ud800" <= c <= "\udfff" for c in value):
                raise Failure(400, "invalid", "the text holds half a character")
            elif isinstance(value, int) and not -(2**63) <= value < 2**63:
                raise Failure(400, "invalid", "a number is too large")
        if not inside:
            return
        level = inside
    raise Failure(400, "invalid", "the body is nested too deeply")


async def _body(request: Request) -> dict[str, Any]:
    """The JSON object of the request; one over the limit is refused without the rest of it."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise Failure(413, "too_large", "the body is too large")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Failure(400, "invalid", "the body is not JSON") from None
    except RecursionError:
        raise Failure(400, "invalid", "the body is nested too deeply") from None
    if not isinstance(parsed, dict):
        raise Failure(400, "invalid", "the body must be a JSON object")
    _usable(parsed)
    return parsed


# -- the app ------------------------------------------------------------------

Handler = Callable[[Principal, dict[str, Any], dict[str, str], tuple[str, ...], Ids], Any]
_ID = r"([A-Za-z0-9_\-]{1,64})"
# A register entry key may be longer (mvd.docs.registers accepts up to 80 characters).
_KEY = r"([A-Za-z0-9_\-]{1,80})"


def compat_app(
    core: Core,
    fields_of: Callable[[str], list[dict[str, Any]]] | None = None,
    also_waiting: Callable[[Principal], list[dict[str, Any]]] | None = None,
) -> FastAPI:
    """The ``/v0`` app. Built once per listener; the tools of every domain are looked up by
    their MCP name on ``core.domains``, so this domain imports no other. ``fields_of``
    gives a register's field definitions without a permission check (``mvd.app`` wires it
    to the docs domain): an entry write needs them to translate participants, and the
    write itself is checked, so it must not also demand the read right. ``also_waiting``
    gives what another domain adds to someone's attention list, already checked for them."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    service = Service(core, core.perform)
    throttle = _Throttle()
    tools: dict[str, Tool] = {
        tool.name: tool for d in core.domains if d.tools is not None for tool in d.tools(core)
    }
    routes: list[tuple[str, re.Pattern[str], Handler]] = []

    def route(method: str, pattern: str) -> Callable[[Handler], Handler]:
        def register(fn: Handler) -> Handler:
            routes.append(
                (
                    method,
                    re.compile(f"^{PREFIX}{pattern.replace('{key}', _KEY).replace('{}', _ID)}$"),
                    fn,
                )
            )
            return fn

        return register

    def tool(name: str, who: Principal, args: dict[str, Any]) -> Any:
        """One registered MCP tool, as ``/mcp`` runs it (its handler calls ``perform``)."""
        found = tools.get(name)
        if found is None:
            raise Failure(404, "not_found", "no such route")
        try:
            return found.handler(who, {k: v for k, v in args.items() if v is not None})
        except ToolError as exc:
            # The tool's typed error is its context: a missing page or register is a
            # lookup, a bad argument a value error, the rest a conflict between versions.
            cause = exc.__context__
            if isinstance(cause, LookupError):
                raise Failure(404, "not_found", str(exc)) from None
            if cause is None or isinstance(cause, ValueError | TypeError):
                raise Failure(400, "invalid", str(exc)) from None
            raise Failure(409, "conflict", str(exc)) from None

    # -- who am I, inbox, attention ---------------------------------------------

    @route("GET", "/me")
    def me(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        return service.me(who)

    @route("GET", "/participants")
    def participants(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        return service.participants(who)

    @route("GET", "/inbox")
    def inbox(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        return service.inbox(who)

    @route("POST", "/inbox/seen")
    def seen(who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        service.mark_seen(who, _whole(body.get("up_to"), "up_to"))
        return {"ok": True}

    @route("GET", "/attention")
    def attention(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        found = service.attention(who)
        more = also_waiting(who) if also_waiting is not None else []
        if more:
            found["items"] = [*found["items"], *more]
            found["total"] += len(more)
            found["counts"]["waiting"] += len(more)
        return found

    @route("POST", "/attention/act")
    def attention_act(
        who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids
    ) -> Any:
        item = _text(body, "item")
        kind, _, ref = item.partition(":")
        if kind == "conv":
            item = f"conv:{conversation_id(ref)}"
        return service.attention_act(who, item, _text(body, "action"))

    def waiting(headers: list[str]) -> Handler:
        """``GET /v0/wait``: the hub's long poll. The token is checked again on every
        look, so a revoked token ends the wait with 401."""

        def wait(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
            after = _query_int(q, "after", 0) if "after" in q else None
            timeout = _query_int(q, "timeout", WAIT_DEFAULT)
            scope = q.get("scope", "direct")
            if scope not in WAIT_SCOPES:
                raise Failure(400, "invalid", "scope is direct or all")

            def still() -> Principal | None:
                return authenticate(core, headers, again=True)

            return service.wait(who, after=after, scope=scope, timeout=timeout, current=still)

        return wait

    # -- conversations ------------------------------------------------------------

    @route("GET", "/conversations")
    def conversations(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        return service.conversations(who)

    @route("POST", "/conversations")
    def start(who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        visibility = body.get("visibility")
        if visibility not in ("circle", "private"):
            raise Failure(400, "invalid", "visibility is circle or private in MVD")
        members = body.get("members", [])
        if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
            raise Failure(400, "invalid", "members must be a list of participant ids")
        made = service.start(
            who,
            _text(body, "title"),
            space=_text(body, "domain"),
            members=[ids.principal(m) for m in members],
            private=visibility == "private",
        )
        return made.to_json()

    @route("GET", "/conversations/{}/members")
    def members(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        found = service.read(who, conversation_id(a[0]), limit=1)
        return [m["id"] for m in found["conversation"]["members"]]

    @route("POST", "/conversations/{}/members")
    def invite(who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        service.add_member(who, conversation_id(a[0]), ids.principal(_text(body, "participant")))
        return {"ok": True}

    @route("GET", "/conversations/{}/messages")
    def read(who: Principal, body: Any, q: dict[str, str], a: tuple[str, ...], ids: Ids) -> Any:
        after = _query_int(q, "after", 0)
        limit = max(1, min(_query_int(q, "limit", 100), READ_LIMIT))
        return service.read(who, conversation_id(a[0]), after=after, limit=limit)["messages"]

    @route("POST", "/conversations/{}/messages")
    def post(who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        mentions = body.get("mentions", [])
        if not isinstance(mentions, list) or not all(isinstance(m, str) for m in mentions):
            raise Failure(400, "invalid", "mentions must be a list of strings")
        kind = body.get("kind", "normal")
        if kind not in ("normal", "question", "task"):
            raise Failure(400, "invalid", "unknown kind")
        message = service.post(
            who,
            conversation_id(a[0]),
            _text(body, "text"),
            kind=kind,
            reply_to=_text(body, "reply_to", required=False),
            assignee=ids.principal(_text(body, "assignee", required=False)),
            mentions=[ids.principal(m) for m in mentions],
        )
        return message.to_json()

    @route("POST", "/conversations/{}/read")
    def mark_read(
        who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids
    ) -> Any:
        up_to = body.get("up_to")
        service.mark_read(
            who, conversation_id(a[0]), None if up_to is None else _whole(up_to, "up_to")
        )
        return {"ok": True}

    @route("POST", "/messages/{}/status")
    def status(who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        service.task_status(who, a[0], _text(body, "status"))
        return {"ok": True}

    # -- handbook (the wiki) ----------------------------------------------------------

    @route("GET", "/handbook")
    def hb_list(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        return tool("hb_list", who, {"prefix": _query(q, "prefix", required=False)})

    @route("GET", "/handbook/page")
    def hb_read(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        version = _query_int(q, "version", 0) or None
        return tool("hb_read", who, {"path": _query(q, "path"), "version": version})

    @route("PUT", "/handbook/page")
    def hb_write(who: Principal, body: dict[str, Any], q: Any, a: Any, ids: Ids) -> Any:
        args = {k: body.get(k) for k in ("path", "body", "reason", "source")}
        return tool("hb_write", who, {**args, "base_version": body.get("base_version", 0)})

    @route("GET", "/handbook/history")
    def hb_history(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        return tool("hb_history", who, {"path": _query(q, "path")})

    @route("GET", "/handbook/diff")
    def hb_diff(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        old, new = _query_int(q, "from", 1), _query_int(q, "to", 1)
        return tool("hb_history", who, {"path": _query(q, "path"), "from": old, "to": new})

    @route("POST", "/handbook/restore")
    def hb_restore(who: Principal, body: dict[str, Any], q: Any, a: Any, ids: Ids) -> Any:
        keys = ("path", "version", "base_version", "reason", "source")
        return tool("hb_restore", who, {k: body.get(k) for k in keys})

    @route("GET", "/handbook/search")
    def hb_search(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        return tool("hb_search", who, {"q": _query(q, "q")})

    @route("POST", "/handbook/log")
    def hb_log(who: Principal, body: dict[str, Any], q: Any, a: Any, ids: Ids) -> Any:
        return tool("hb_log", who, {k: body.get(k) for k in ("kind", "text", "page", "source")})

    @route("GET", "/handbook/log")
    def hb_log_read(who: Principal, body: Any, q: dict[str, str], a: Any, ids: Ids) -> Any:
        args = {
            "author": ids.principal(_query(q, "author", required=False)) or None,
            "kind": _query(q, "kind", required=False) or None,
            "page": _query(q, "page", required=False) or None,
            "before": _query_int(q, "before", 0),
            "limit": _query_int(q, "limit", 50),
        }
        return tool("hb_log_read", who, args)

    @route("GET", "/handbook/values")
    def hb_values(who: Principal, body: Any, q: Any, a: Any, ids: Ids) -> Any:
        return tool("hb_values", who, {})

    @route("PUT", "/handbook/values")
    def hb_value(who: Principal, body: dict[str, Any], q: Any, a: Any, ids: Ids) -> Any:
        if "value" not in body:
            raise Failure(400, "invalid", "value must be text or null")
        # A null value removes it: left out, the tool reads it as null.
        return tool("hb_value", who, {k: body.get(k) for k in ("key", "value", "reason")})

    # -- registers ---------------------------------------------------------------------

    @route("GET", "/registers")
    def reg_list(who: Principal, body: Any, q: Any, a: Any, ids: Ids) -> Any:
        return tool("reg_list", who, {})

    @route("GET", "/registers/checks")
    def reg_checks(who: Principal, body: Any, q: Any, a: Any, ids: Ids) -> Any:
        return tool("reg_list", who, {"checks": True})

    @route("GET", "/registers/components/order")
    def reg_order(who: Principal, body: Any, q: Any, a: Any, ids: Ids) -> Any:
        return tool("reg_list", who, {"order": True})

    @route("GET", "/registers/{}")
    def reg_read(who: Principal, body: Any, q: dict[str, str], a: tuple[str, ...], ids: Ids) -> Any:
        retired = _query(q, "retired", required=False) == "1"
        found = tool("reg_list", who, {"name": a[0], "retired": retired})
        fields = found.get("fields") or []
        for entry in found.get("entries") or []:
            entry["data"] = ids.entry_out(entry.get("data"), fields)
        return found

    @route("PUT", "/registers/{}")
    def reg_define(
        who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids
    ) -> Any:
        args = {k: body.get(k) for k in ("title", "fields", "about")}
        return tool("reg_define", who, {**args, "name": a[0]})

    def register_fields(who: Principal, name: str) -> list[dict[str, Any]]:
        if fields_of is not None:
            return [f for f in fields_of(name) if isinstance(f, dict)]
        found = tool("reg_list", who, {"name": name})
        fields = found.get("fields") if isinstance(found, dict) else None
        return [f for f in fields if isinstance(f, dict)] if isinstance(fields, list) else []

    @route("GET", "/registers/{}/entries/{key}")
    def reg_history(who: Principal, body: Any, q: Any, a: tuple[str, ...], ids: Ids) -> Any:
        found = tool("reg_history", who, {"name": a[0], "key": a[1]})
        fields = register_fields(who, a[0])
        for version in found.get("versions") or []:
            version["data"] = ids.entry_out(version.get("data"), fields)
        return found

    @route("PUT", "/registers/{}/entries/{key}")
    def reg_write(
        who: Principal, body: dict[str, Any], q: Any, a: tuple[str, ...], ids: Ids
    ) -> Any:
        args = {
            "name": a[0],
            "key": a[1],
            "data": ids.inward(body.get("data"), register_fields(who, a[0])),
            "base_version": body.get("base_version", 0),
            "reason": body.get("reason"),
            "retired": body.get("retired") is True,
        }
        return tool("reg_write", who, args)

    # -- dispatch ----------------------------------------------------------------------

    def run(handler: Handler, who: Principal, body: Any, q: Any, groups: Any) -> Any:
        ids = Ids.load(core)
        try:
            return ids.outward(handler(who, body, q, groups, ids))
        except Forbidden as exc:
            raise Failure(403, "forbidden", f"not allowed: {exc.action}") from None
        except (ApprovalRequired, ProposalFiled):
            # The old API cannot carry an approval or a proposal: use MVD's /mcp for that.
            raise Failure(
                403, "approval_required", "this needs a person's approval; use MVD's /mcp"
            ) from None
        except NotFound:
            raise Failure(404, "not_found", "no such conversation or message") from None
        except TooMany as exc:
            raise Failure(429, "rate_limited", f"too many {exc}", {"Retry-After": "60"}) from None
        except Busy:
            raise Failure(429, "too_many_streams", "too many open waits") from None
        except Ended:
            raise Failure(401, "unauthorized", "unknown, expired or revoked hub token") from None
        except Conflict as exc:
            raise Failure(409, "conflict", str(exc)) from None
        except NotAssignee as exc:
            raise Failure(403, "forbidden", str(exc)) from None
        except Stopped as exc:
            raise Failure(403, "forbidden", str(exc)) from None
        except ConversationError as exc:
            raise Failure(400, "invalid", str(exc)) from None
        except OverflowError as exc:  # as in the main app
            if "SQLite INTEGER" not in str(exc):
                raise
            raise Failure(400, "invalid", "a number is too large") from None

    @app.api_route(
        "/v0/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], response_model=None
    )
    async def dispatch(rest: str, request: Request) -> JSONResponse:
        path = request.url.path
        if path == f"{PREFIX}/health" and request.method == "GET":
            return _answer(200, {"ok": True})
        address = client_address(request)
        if throttle.blocked(address):
            return _answer(
                429,
                {
                    "error": "too_many_attempts",
                    "message": "too many failed attempts from this address; wait 10 minutes",
                },
                {"Retry-After": "600"},
            )
        try:
            who = await run_in_threadpool(
                authenticate, core, request.headers.getlist("authorization")
            )
            if who is None:
                throttle.add(address)
                raise Failure(401, "unauthorized", "unknown, expired or revoked hub token")
            query = {k: request.query_params[k] for k in request.query_params}
            if path == f"{PREFIX}/wait":
                if request.method != "GET":
                    return _answer(405, {"error": "method_not_allowed"})
                headers = request.headers.getlist("authorization")
                result = await run_in_threadpool(run, waiting(headers), who, {}, query, ())
                return _answer(200, result)
            known = False
            for method, pattern, handler in routes:
                match = pattern.match(path)
                if match is None:
                    continue
                known = True
                if method != request.method:
                    continue
                body = await _body(request) if method in ("POST", "PUT") else {}
                result = await run_in_threadpool(run, handler, who, body, query, match.groups())
                return _answer(200, result)
            if known:
                return _answer(405, {"error": "method_not_allowed"})
            raise Failure(404, "not_found", "no such route")
        except Failure as exc:
            return _failed(exc)

    return app
