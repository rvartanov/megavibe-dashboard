"""The Secrets Service API (``/api/v1``) on its old loopback address, for existing callers.

Gate point 4 of ``docs/migration/secrets-service.md``: programs that hold a Secrets Service
token keep calling the same address with the same bodies and get the same answers. Each
request is checked through core permissions as the principal the token became at the import
(``mvd security import``), and reads and writes of values are audited like the
``/api/security`` routes. The listener only answers a loopback client that names the
configured address as its ``Host`` and sends no forwarding headers and no ``Origin``, as the
Secrets Service did.

Paths: ``get``, ``put``, ``search``, ``folders/list``, ``folders/create`` and token management
(``tokens/list|create|revoke``). A token issued or revoked here changes both sides: the
principal, token and grants in core, and the Secrets Service token tables with valid seals
(the rollback write-back of gate point 7), so the old service could take over again.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal, Sort
from mvd.core.paths import InsecurePathError
from mvd.core.permissions import MAX_EXCLUDED
from mvd.core.proposals import ProposalFiled
from mvd.security import actions
from mvd.security.actions import folder_scope
from mvd.security.importer import PREFIX as TOKEN_PREFIX
from mvd.security.importer import SERVICE_PRINCIPAL, plan_for
from mvd.security.places import InBin, Place, Places
from mvd.security.reads import Reads, TooManyReads
from mvd.security.secrets import reserved
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import (
    TokenLifetimeError,
    TokenRow,
    Vault,
    VaultError,
    VaultNotFound,
    check_folder,
    check_name,
)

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


GATEWAY_HOST = re.compile(r"[a-z0-9][a-z0-9.-]{0,230}\.[a-z]{2,24}:[0-9]{2,5}")
MAX_GATEWAY_HOSTS = 5
DEVICE_FILE_LIMIT = 4096


class GatewayError(ValueError):
    """Unusable gateway options; ``code`` names the reason for the catalogues
    (``cli.serve.gateway.<code>``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Gateway:
    """A private TLS gateway in front of the old address, as the Secrets Service's
    ``--trusted-private-host`` with ``--trusted-device-file``: the proxy on this machine
    forwards requests for ``hosts`` with the client's address, and only clients listed in
    ``devices`` are let through."""

    hosts: tuple[str, ...]
    devices: Path


def parse_gateway(hosts: Sequence[str], devices: Path | None) -> Gateway | None:
    """The checked gateway options; both given or neither. ValueError if not."""
    if not hosts and devices is None:
        return None
    if not hosts or devices is None:
        raise GatewayError("both")
    if len(hosts) > MAX_GATEWAY_HOSTS:
        raise GatewayError("too_many")
    for host in hosts:
        if not GATEWAY_HOST.fullmatch(host) or not 1 <= int(host.rsplit(":", 1)[1]) <= 65535:
            raise GatewayError("bad_host")
    return Gateway(tuple(hosts), devices)


def read_devices(path: Path) -> frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """The allowed client addresses from a private file (read on every request, so a change
    applies at once). Raises OSError or ValueError when the file is not usable."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) not in (0o400, 0o600)
        ):
            raise OSError("the device file must be a private 0400 or 0600 file")
        raw = handle.read(DEVICE_FILE_LIMIT + 1)
    if len(raw) > DEVICE_FILE_LIMIT:
        raise ValueError("the device file is too long")
    return frozenset(ipaddress.ip_address(line) for line in raw.decode("ascii").split())


def compat_app(
    core: Core,
    listen: str,
    settings: Settings | None = None,
    gateway: Gateway | None = None,
) -> FastAPI:
    """The ``/api/v1`` app for the address ``listen`` (``host:port``), optionally also
    reached through a private gateway (:class:`Gateway`)."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def service() -> Service:
        return Service(settings)

    def allowed(who: Principal, action: str, folder: str | None) -> bool:
        scope = folder_scope(folder) if folder is not None else None
        return core.permissions.allowed(who, action, scope)

    def act(
        who: Principal,
        action: str,
        scope: str,
        run: Callable[[], Any],
        detail: str,
    ) -> Any:
        try:
            return core.perform(
                who,
                action,
                run,
                scope=scope,
                detail=detail,
            )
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

    def through_gateway(request: Request, hosts: list[str]) -> bool:
        """The gateway's exact forwarding shape, from a listed device (as the Secrets
        Service checks it)."""
        if gateway is None or len(hosts) != 1 or hosts[0] not in gateway.hosts:
            return False
        headers = request.headers
        sources = headers.getlist("x-forwarded-for")
        if (
            headers.getlist("x-forwarded-proto") != ["https"]
            or headers.getlist("x-forwarded-host") != hosts
            or len(sources) != 1
            or headers.get("forwarded") is not None
            or headers.get("x-forwarded-port") is not None
        ):
            return False
        try:
            peer = ipaddress.ip_address(sources[0])
            return peer in read_devices(gateway.devices)
        except (OSError, ValueError, UnicodeDecodeError):
            return False

    def gate(request: Request) -> bool:
        client = request.client.host if request.client else ""
        hosts = request.headers.getlist("host")
        if client not in LOOPBACK or request.headers.get("tailscale-funnel-request") is not None:
            return False
        if hosts == [listen] and not any(request.headers.get(h) is not None for h in FORWARDING):
            return True
        return through_gateway(request, hosts)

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
        # In a thread: both write a time, and may wait for another writer.
        who = await run_in_threadpool(core.identities.authenticate, values[0][7:])
        if who is not None:
            await run_in_threadpool(core.identities.seen, who.id)
        try:
            form = await _form(request)
            handler = _tokens if path in TOKEN_PATHS else _handle
            answer: JSONResponse = await run_in_threadpool(handler, path, form, who)
            return answer
        except TokenLifetimeError:
            return _error(400, "ttl_hours_must_be_integer_1_to_720")
        except TooManyReads as exc:
            limited = _error(429, "too_many_requests")
            limited.headers["Retry-After"] = str(exc.wait)
            return limited
        except (_Denied, PermissionError):
            return _error(403, "denied")
        except InBin:
            # A new item there would fall under the rights of the removed one.
            return _error(409, "in_bin") if path == "put" else _error(404, "not_found")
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

            at = Places(core, vault)

            def names(f: str) -> bool:
                return allowed(who, actions.FOLDER_READ, f)

            def reads(f: str, n: str) -> bool:
                return at.sees(who, f, n, actions.SECRET_READ) and at.sees(who, f, n)

            def reads_in(f: str) -> bool:
                if allowed(who, actions.SECRET_READ, f) and names(f):
                    return True
                return any(reads(f, n) for n in vault.names(f))

            if manager:
                found = vault.search(form["query"], readable=names, items=False)
            else:
                found = vault.search(form["query"], readable=reads_in, item_readable=reads)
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
        if who is None or reserved(folder):
            # The folder MVD keeps its own secrets in: changed on the Settings page only.
            raise _Denied
        vault = service().vault()
        at = Places(core, vault)
        try:
            check_name(name, segments=True)
        except ValueError:
            # After the rights, as there: a bad name is an invalid request.
            action = actions.SECRET_READ if op == "read" else actions.SECRET_WRITE
            if folder not in vault.folders():
                raise _Denied from None
            if not allowed(who, action, folder):
                act(who, action, folder_scope(folder), lambda: None, op)  # records the refusal
            raise
        if op == "read":
            counted = Reads(core)
            with counted.watched(who):
                value = at.at(
                    folder,
                    name,
                    lambda p: value_step(
                        who, at, p, "read", lambda: counted.get(who, vault, p.folder, p.name)
                    ),
                    _Denied,
                )
            return _answer(200, {"value": value})
        at.at(
            folder,
            name,
            lambda p: value_step(
                who, at, p, "write", lambda: vault.put(p.folder, p.name, form["value"])
            ),
            _Denied,
            needs=False,
        )
        return _answer(200, {"saved": True})

    def value_step(
        who: Principal, at: Places, place: Place, op: str, step: Callable[[], Any]
    ) -> Any:
        """Read or write one value where it is now; an old address keeps working."""
        if place.folder not in at.vault.folders():
            raise _Denied

        def run() -> Any:
            at.arrive(who, place)
            return step()

        old = "" if place.alias is None else f" old address={place.alias}"
        action = actions.SECRET_READ if op == "read" else actions.SECRET_WRITE
        return act(who, action, place.scope, run, op + old)

    def admin_id(who: Principal) -> str | None:
        """The Secrets Service id of the admin token this principal was imported from."""
        with core.store.reading() as conn:
            row = conn.execute(
                "SELECT ss_id FROM vault_token WHERE principal = ? AND kind = 'admin'",
                (who.id,),
            ).fetchone()
        return None if row is None else str(row[0])

    def manage(who: Principal, run: Callable[[], Any], detail: str) -> Any:
        try:
            return core.perform(who, actions.TOKEN_MANAGE, run, detail=detail)
        except (Forbidden, ApprovalRequired, ProposalFiled):
            raise _Denied from None

    def _tokens(path: str, form: dict[str, Any], who: Principal | None) -> JSONResponse:
        """``tokens/*`` as the Secrets Service answered an admin token."""
        if who is None or not allowed(who, actions.TOKEN_MANAGE, None):
            raise _Denied
        vault = service().vault()
        if path == "tokens/list":
            if form:
                raise ValueError("form")
            listed = manage(who, vault.agent_tokens, "token list")
            return _answer(200, {"tokens": listed})
        if path == "tokens/revoke":
            if set(form) != {"id"}:
                raise ValueError("form")
            _revoke(who, vault, form["id"])
            return _answer(200, {"revoked": True})
        # tokens/create: only an imported admin token has an id the new token can name as
        # its issuer, which the rollback needs.
        issuer = admin_id(who)
        if issuer is None:
            raise _Denied
        if "ttl_hours" not in form:
            raise TokenLifetimeError("ttl_hours")
        fields = set(form)
        if fields in (
            {"permissions", "default_access", "label", "ttl_hours"},
            {"permissions", "default_access", "label", "ttl_hours", "confirm_all"},
        ):
            default = form["default_access"]
            if (default is not None and form.get("confirm_all") is not True) or (
                default is None and "confirm_all" in form
            ):
                raise ValueError("confirm_all")
            scope: object = {"default": default, "folders": form["permissions"]}
            policy = True
        elif fields in (
            {"folders", "label", "access", "ttl_hours"},
            {"folders", "label", "access", "ttl_hours", "confirm_all"},
        ):
            folders = form["folders"]
            if folders == "*" and form.get("confirm_all") is True:
                scope = "*"
            elif isinstance(folders, list) and "confirm_all" not in form:
                scope = folders
            else:
                raise ValueError("folders")
            policy = False
        else:
            raise ValueError("form")
        made = _issue(who, vault, scope, form, issuer, policy=policy)
        Reads(core).token_issued(who, issuer)
        return _answer(201, {"id": made[0], "token": made[1]})

    def _issue(
        who: Principal,
        vault: Vault,
        scope: object,
        form: dict[str, Any],
        issuer: str,
        *,
        policy: bool,
    ) -> tuple[str, str]:
        """Issue in the Secrets Service tables (their own committed transaction), then make
        the principal, token and grants in core through ``perform``. When anything in core
        fails, its run, its audit entry or its commit, the new row is taken back: its bearer
        value was never handed out, so both sides stay the same."""
        service_principal = core.identities.by_name(SERVICE_PRINCIPAL)
        if service_principal is None or core.identities.present(service_principal.id) is None:
            # Never imported, or the import's own account was removed: nothing gives rights
            # to a new key of the old kind any more. Existing keys keep working.
            raise NotConfigured("the account of the import is not there")
        token_id = secrets.token_hex(16)
        while core.identities.by_name(TOKEN_PREFIX + token_id[:8]) is not None:
            token_id = secrets.token_hex(16)
        row, bearer = vault.issue_token(
            scope,
            form["label"],
            form.get("access", "read"),
            form["ttl_hours"],
            issuer=issuer,
            policy=policy,
            token_id=token_id,
        )
        try:
            manage(
                who,
                lambda: _register(vault, row, bearer, service_principal),
                "token create",
            )
        except BaseException:
            vault.discard_token(row.id)
            raise
        return row.id, bearer

    def _register(vault: Vault, row: TokenRow, bearer: str, by: Principal) -> None:
        tops = tuple(f for f in vault.folders() if "/" not in f)
        plan = plan_for(row, tops)
        if any(len(g.excluded) > MAX_EXCLUDED for g in plan.grants):
            raise ValueError("a policy that denies this many folders must be split")
        made = core.identities.add(plan.name, Kind.AGENT, created_by=by.id, sort=Sort.PROGRAM)
        token = core.identities.import_token_hash(
            made.id,
            hashlib.sha256(bearer.encode("ascii")).hexdigest(),
            row.label[:100],
            None if row.expires_at is None else datetime.fromtimestamp(row.expires_at, UTC),
        )
        for g in plan.grants:
            core.permissions.grant(
                made, by=by, pattern=g.pattern, scope=g.scope, excluded=g.excluded
            )
        with core.store.transaction() as conn:
            conn.execute(
                "INSERT INTO vault_token (ss_id, principal, token, kind, issuer, created_at,"
                " imported_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row.id,
                    made.id,
                    token,
                    row.kind,
                    row.issuer,
                    row.created_at,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )

    def _revoke(who: Principal, vault: Vault, token_id: object) -> None:
        """Revoke in core first (committed with its audit entry through ``perform``), then
        in the Secrets Service tables. The id is checked against those tables before, so a
        bad or unknown id changes nothing. If the second step fails, the token is already
        dead in MVD, the safe side, and the caller gets ``unavailable``: revoking it again
        finishes the row, since both steps can be repeated."""
        vault.find_token(token_id)
        ss_id = str(token_id)

        def run() -> None:
            with core.store.reading() as conn:
                found = conn.execute(
                    "SELECT token FROM vault_token WHERE ss_id = ? AND kind != 'admin'",
                    (ss_id,),
                ).fetchone()
            if found is not None:
                core.identities.revoke_with_successors(str(found[0]))

        manage(who, run, "token revoke")
        vault.revoke_token(ss_id)

    def _create_folder(name: str, who: Principal | None) -> JSONResponse:
        """As the Secrets Service: an admin token makes any folder, an agent token a
        subfolder of an existing folder it may write."""
        try:
            check_folder(name)
        except ValueError:
            raise _Denied from None
        if who is None or reserved(name):
            # The folder MVD keeps its own secrets in is never made or used from here.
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
