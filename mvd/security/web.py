"""The API under ``/api/security``: folders, item names, values and search.

Every route goes through ``perform`` with a ``vault:<folder>`` scope, so who may do what is
decided by core grants only. A value is read or changed by a program with a bearer token
(``POST /secrets/read``, ``PUT /secrets``) or by a person in the browser whose sign-in is at
most :data:`CONFIRM_MINUTES` old: a person confirms with their passkey again before they see
or change a value, and sees at most :data:`REVEALS_PER_MINUTE` values a minute.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.paths import InsecurePathError
from mvd.core.sessions import COOKIE
from mvd.core.web import CallerDep, bad_request, perform
from mvd.security import actions
from mvd.security.actions import folder_scope
from mvd.security.service import NotConfigured, Service, Settings
from mvd.security.vault import MAX_VALUE, DuplicateEntry, VaultError, VaultNotFound, check_folder

CONFIRM_MINUTES = 5
REVEALS_PER_MINUTE = 12
CONFIRM_AGAIN = (
    f"seeing or changing a value needs a passkey sign-in from the last {CONFIRM_MINUTES} minutes:"
    " confirm with your passkey again"
)


class ItemRef(BaseModel):
    folder: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)


class NewValue(ItemRef):
    # Named ``secret`` so an approval or proposal filed for this request masks it
    # (core masks secret-like keys in what the approver reads; the digest keeps it whole).
    secret: str = Field(max_length=MAX_VALUE)
    create_only: bool = False


class NewFolder(BaseModel):
    name: str = Field(min_length=1, max_length=128)


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except NotConfigured:
        raise HTTPException(status.HTTP_409_CONFLICT, "no vault is configured") from None
    except VaultNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except DuplicateEntry:
        raise HTTPException(status.HTTP_409_CONFLICT, "the item exists") from None
    except (VaultError, InsecurePathError, OSError, sqlite3.Error):
        # Never pass on vault details (paths, rows) to a caller.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the vault is unavailable"
        ) from None
    except ValueError as exc:
        raise bad_request(exc) from None


def _scope(folder: str) -> str:
    try:
        return folder_scope(check_folder(folder))
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid folder name") from None


class _Reveals:
    """At most :data:`REVEALS_PER_MINUTE` values a minute per person, in memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, list[float]] = {}

    def take(self, who: str) -> bool:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._seen.get(who, []) if t > now - 60]
            if len(recent) >= REVEALS_PER_MINUTE:
                self._seen[who] = recent
                return False
            recent.append(now)
            self._seen[who] = recent
            return True


def _person_check(core: Core, request: Request, who: Principal, reveals: _Reveals | None) -> None:
    """A browser caller (no bearer header) must have signed in with a passkey (not a token
    or a sign-in link) in the last few minutes;
    a reveal also counts against the per-person limit."""
    if request.headers.get("authorization") is not None:
        return
    sid = request.cookies.get(COOKIE)
    live = core.sessions.lookup(sid) if sid else None
    if (
        live is None
        or not live.by_passkey
        or datetime.now(UTC) - live.started_at > timedelta(minutes=CONFIRM_MINUTES)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CONFIRM_AGAIN)
    if reveals is not None and not reveals.take(who.id):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many values shown in a minute",
            headers={"Retry-After": "60"},
        )


def router(core: Core, settings: Settings | None = None) -> APIRouter:
    api = APIRouter()
    reveals = _Reveals()

    def service() -> Service:
        return Service(settings)

    def may_list(who: Principal, folder: str) -> bool:
        return core.permissions.allowed(who, actions.FOLDER_READ, folder_scope(folder))

    @api.get("/folders")
    def list_folders(who: CallerDep) -> dict[str, Any]:
        """The folders the caller may see the names of; others stay invisible."""
        with _errors():
            return {"folders": service().visible_folders(lambda f: may_list(who, f))}

    @api.get("/folders/{folder:path}/items")
    def list_items(folder: str, who: CallerDep) -> dict[str, Any]:
        scope = _scope(folder)
        with _errors():
            names = perform(
                core, who, actions.FOLDER_READ, lambda: service().vault().names(folder), scope
            )
            return {"folder": folder, "items": names}

    @api.post("/folders", status_code=201)
    def create_folder(body: NewFolder, who: CallerDep) -> dict[str, Any]:
        # As in the Secrets Service, a folder is made inside one you hold: the check is on
        # the parent folder, and a top-level folder needs the right on every folder.
        _scope(body.name)
        parent, _, _ = body.name.rpartition("/")
        scope = _scope(parent) if parent else None
        with _errors():
            perform(
                core,
                who,
                actions.FOLDER_CREATE,
                lambda: service().vault().create_folder(body.name),
                scope,
            )
            return {"created": True}

    @api.post("/secrets/read")
    def read_value(body: ItemRef, who: CallerDep, request: Request) -> dict[str, str]:
        scope = _scope(body.folder)
        _person_check(core, request, who, reveals)
        with _errors():
            value = perform(
                core,
                who,
                actions.SECRET_READ,
                lambda: service().vault().get(body.folder, body.name),
                scope,
                detail="read",
            )
            return {"value": value}

    @api.put("/secrets")
    def write_value(body: NewValue, who: CallerDep, request: Request) -> dict[str, bool]:
        scope = _scope(body.folder)
        _person_check(core, request, who, None)
        with _errors():
            perform(
                core,
                who,
                actions.SECRET_WRITE,
                lambda: (
                    service()
                    .vault()
                    .put(body.folder, body.name, body.secret, create_only=body.create_only)
                ),
                scope,
                detail="create" if body.create_only else "write",
            )
            return {"saved": True}

    @api.get("/search")
    def search(who: CallerDep, q: str = Query(min_length=1, max_length=200)) -> dict[str, Any]:
        """Folder and item names that hold ``q``, in folders the caller may list. Values
        are never searched."""
        with _errors():
            folders, items, more = service().vault().search(q, readable=lambda f: may_list(who, f))
            return {
                "folders": folders,
                "items": [{"folder": f, "name": n} for f, n in items],
                "truncated": more,
            }

    return api
