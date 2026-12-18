"""The Secrets Service API (``/api/v1``) on its old loopback address, for existing callers.

Gate point 4 of ``docs/migration/secrets-service.md``: programs that hold a Secrets Service
token keep calling the same address with the same bodies and get the same answers. Each
request is checked through core permissions as the principal the token became at the import
(``mvd security import``), and reads and writes of values are audited like the
``/api/security`` routes. The listener only answers a loopback client that names the
configured address as its ``Host`` and sends no forwarding headers and no ``Origin``, as the
Secrets Service did.

Paths: ``get``, ``put``, ``search``, ``folders/list`` and ``folders/create``. Token
management (``tokens/list|create|revoke``) answers ``unavailable`` until it arrives with the
rollback write-back.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Principal
from mvd.core.paths import InsecurePathError
from mvd.core.proposals import ProposalFiled
from mvd.security import actions
from mvd.security.actions import folder_scope
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import VaultError, VaultNotFound, check_folder, check_name

PREFIX = "/api/v1/"
BODY_LIMIT = 131_072
AUTH_LIMIT = 128
LOOPBACK = frozenset({"127.0.0.1"})
FORWARDING = ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded")
DATA_PATHS = frozenset({"get", "put", "search"})
FOLDER_PATHS = frozenset({"folders/list", "folders/create"})
TOKEN_PATHS = frozenset({"tokens/list", "tokens/create", "tokens/revoke"})


class _Denied(Exception):
    pass


def _answer(code: int, data: dict[str, Any]) -> JSONResponse:
    return JSONResponse(data, status_code=code, media_type="application/json; charset=utf-8")


def _error(code: int, error: str) -> JSONResponse:
    return _answer(code, {"error": error})


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


async def _form(request: Request) -> dict[str, Any]:
    """The JSON object body, read as strictly as the Secrets Service did."""
    lengths = request.headers.getlist("content-length")
    if (
        request.headers.get("transfer-encoding") is not None
        or len(lengths) != 1
        or not lengths[0].isdigit()
        or not 0 < int(lengths[0]) <= BODY_LIMIT
    ):
        raise ValueError("length")
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "application/json":
        raise ValueError("type")
    raw = await request.body()
    if len(raw) != int(lengths[0]):
        raise ValueError("length")
    parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    if not isinstance(parsed, dict):
        raise ValueError("not an object")
    return parsed


def parse_listen(value: str) -> tuple[str, int]:
    """``127.0.0.1:PORT``: the old address is always the IPv4 loopback with a port."""
    host, sep, port = value.rpartition(":")
    if not sep or host != "127.0.0.1" or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError("the compatibility address is 127.0.0.1:PORT")
    return host, int(port)


def compat_app(core: Core, listen: str, settings: Settings | None = None) -> FastAPI:
    """The ``/api/v1`` app for the address ``listen`` (``host:port``)."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def service() -> Service:
        return Service(settings)

    def allowed(who: Principal, action: str, folder: str | None) -> bool:
        scope = folder_scope(folder) if folder is not None else None
        return core.permissions.allowed(who, action, scope)

    def act(who: Principal, action: str, folder: str, run: Callable[[], Any], detail: str) -> Any:
        try:
            return core.perform(who, action, run, scope=folder_scope(folder), detail=detail)
        except (Forbidden, ApprovalRequired, ProposalFiled):
            # The old API has no approvals or proposals: what is not allowed now is denied.
            raise _Denied from None

    def imported(who: Principal) -> bool:
        """Whether this principal is a Secrets Service token brought in by the import."""
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM vault_token WHERE principal = ?", (who.id,)
            ).fetchone()
        return row is not None

    def gate(request: Request) -> bool:
        client = request.client.host if request.client else ""
        hosts = request.headers.getlist("host")
        return (
            client in LOOPBACK
            and hosts == [listen]
            and request.headers.get("tailscale-funnel-request") is None
            and not any(request.headers.get(h) is not None for h in FORWARDING)
        )

    @app.post("/api/v1/{path:path}")
    async def api(path: str, request: Request) -> JSONResponse:
        if not gate(request):
            return _error(403, "unexpected_origin")
        if request.headers.getlist("origin"):
            return _error(403, "api_client_required")
        if path not in DATA_PATHS | FOLDER_PATHS | TOKEN_PATHS:
            return _error(404, "not_found")
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer ") or len(values[0]) > AUTH_LIMIT:
            return _error(401, "token_required")
        who = core.identities.authenticate(values[0][7:])
        try:
            form = await _form(request)
            if path in TOKEN_PATHS:
                return _error(503, "unavailable")
            answer: JSONResponse = await run_in_threadpool(_handle, path, form, who)
            return answer
        except _Denied:
            return _error(403, "denied")
        except (KeyError, VaultNotFound):
            return _error(404, "not_found")
        except NotConfigured:
            return _error(503, "unavailable")
        except (VaultError, InsecurePathError, OSError, sqlite3.Error):
            return _error(503, "unavailable")
        except (ValueError, TypeError, UnicodeDecodeError):
            return _error(400, "invalid_request")

    def _handle(path: str, form: dict[str, Any], who: Principal | None) -> JSONResponse:
        if path == "search":
            if set(form) != {"query"} or not isinstance(form["query"], str):
                raise ValueError("form")
            if who is None:
                raise _Denied
            # An admin token sees folder names only, an agent token what it may read; both
            # only where the caller may see folder names (imported tokens hold that wherever
            # they read, admin tokens everywhere), so a narrower MVD token sees less.
            manager = allowed(who, actions.TOKEN_MANAGE, None)
            vault = service().vault()

            def names(f: str) -> bool:
                return allowed(who, actions.FOLDER_READ, f)

            def reads(f: str) -> bool:
                return allowed(who, actions.SECRET_READ, f) and names(f)

            if manager:
                found = vault.search(form["query"], readable=names, items=False)
            else:
                found = vault.search(form["query"], readable=reads)
            folders, items, more = found
            return _answer(
                200,
                {
                    "folders": folders,
                    "items": [{"folder": f, "name": n} for f, n in items],
                    "truncated": more,
                },
            )
        if path == "folders/list":
            if form:
                raise ValueError("form")
            if who is None or not allowed(who, actions.TOKEN_MANAGE, None):
                raise _Denied
            visible = [
                f for f in service().vault().folders() if allowed(who, actions.FOLDER_READ, f)
            ]
            return _answer(200, {"folders": visible})
        if path == "folders/create":
            if set(form) != {"name"} or not isinstance(form["name"], str):
                raise ValueError("form")
            return _create_folder(form["name"], who)
        op = "read" if path == "get" else "write"
        wanted = {"folder", "name"} if op == "read" else {"folder", "name", "value"}
        if set(form) != wanted or any(not isinstance(v, str) for v in form.values()):
            raise ValueError("form")
        folder, name = form["folder"], form["name"]
        try:
            check_folder(folder)
        except ValueError:
            # The Secrets Service checked the folder with the rights: a bad one is denied.
            raise _Denied from None
        if who is None:
            raise _Denied
        vault = service().vault()
        action = actions.SECRET_READ if op == "read" else actions.SECRET_WRITE
        if folder not in vault.folders():
            raise _Denied
        if not allowed(who, action, folder):
            act(who, action, folder, lambda: None, op)  # core records the refusal and denies
            raise _Denied
        check_name(name)  # after the rights, as there: a bad name is an invalid request
        if op == "read":
            value = act(who, actions.SECRET_READ, folder, lambda: vault.get(folder, name), "read")
            return _answer(200, {"value": value})
        act(
            who,
            actions.SECRET_WRITE,
            folder,
            lambda: vault.put(folder, name, form["value"]),
            "write",
        )
        return _answer(200, {"saved": True})

    def _create_folder(name: str, who: Principal | None) -> JSONResponse:
        """As the Secrets Service: an admin token makes any folder, an agent token a
        subfolder of an existing folder it may write."""
        try:
            check_folder(name)
        except ValueError:
            raise _Denied from None
        if who is None:
            raise _Denied
        vault = service().vault()
        parent, _, _ = name.rpartition("/")
        # An admin token holds folder creation everywhere. A Secrets Service agent token's
        # right was to write the parent, so that is checked (and audited) for the tokens the
        # import brought in; any other MVD token needs folder creation on the parent, as in
        # the /api/security routes.
        if allowed(who, actions.TOKEN_MANAGE, None):
            action, target = actions.FOLDER_CREATE, folder_scope(parent) if parent else None
        elif parent and parent in vault.folders():
            target = folder_scope(parent)
            action = actions.SECRET_WRITE if imported(who) else actions.FOLDER_CREATE
        else:
            raise _Denied
        try:
            core.perform(
                who,
                action,
                lambda: vault.create_folder(name),
                scope=target,
                detail=f"folder create {folder_scope(name)}",
            )
        except (Forbidden, ApprovalRequired, ProposalFiled):
            raise _Denied from None
        return _answer(201, {"created": True})

    return app
