"""Passwords that need a new one (issue #344), under ``/api/security``.

- ``POST /look/weak`` says which passwords are easy to guess. MVD judges that itself.
- ``POST /look/leaked`` says which passwords are in the leaks that Have I Been Pwned knows. Of
  each password the first five characters of its SHA-1 go there, which fit hundreds of leaked
  passwords; the answer holds every leaked hash that starts so, and is compared here. The
  request asks for padding, so the size of the answer says nothing either. Only when a person
  asks, never from a timer.

Both are for a person in the browser after a recent passkey sign-in, and look only at values
that the person may read freely: that a password is weak says something about it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.web import CallerDep
from mvd.security import actions
from mvd.security.details import Facts
from mvd.security.looking import person_only, readable
from mvd.security.places import Places

log = logging.getLogger(__name__)

SERVICE = "https://api.pwnedpasswords.com/range/"
PREFIX = 5
SECONDS = 30.0  # for all questions together
PATIENCE = 10.0
MAX_ANSWER = 512 * 1024
AT_ONCE = 6
_LINE = re.compile(r"([0-9A-Fa-f]{35}):(\d{1,12})")
# One check at a time: an impatient second tap would only hold another worker.
_asking = threading.Lock()
# Replaced in tests; None is the real network.
TRANSPORT: httpx.BaseTransport | None = None

SHORT = 12
LONG_DIGITS = 20
FEW = 6
LONGEST = 128  # what is longer is a key or a file, not a password
_PASSWORDS = ("login", "")  # kinds that can hold one; "" is an item without a kind


def weak(value: str, *names: str) -> str:
    """Why a password is easy to guess, or "" when nothing shows it."""
    if len(value) < SHORT:
        return "short"
    if len(set(value)) < FEW:
        return "few"
    if value.isdigit() and len(value) < LONG_DIGITS:
        return "digits"
    rest = value.casefold()
    for name in names:
        if len(name) >= 4:
            rest = rest.replace(name.casefold(), "")
    # What is left without the user name, the item's name or the address.
    return "name" if len(rest) * 2 < len(value) and len(rest) < SHORT else ""


def _passwords(
    core: Core, who: Principal, places: Places
) -> tuple[list[tuple[tuple[str, str], str, Facts]], int]:
    """The passwords, and how many items could not be judged (damaged, empty, or too long or
    more than one line for a password)."""
    noted = places.vault.all_details()
    items = [
        one for one in readable(core, who, places) if noted.get(one, Facts()).kind in _PASSWORDS
    ]
    found = []
    for item, raw in places.vault.values(items):
        # A line end that came along from a file is not part of the password.
        text = raw.decode("utf-8", "replace").removesuffix("\n").removesuffix("\r")
        if text and len(text) <= LONGEST and not set(text) & {"\n", "\ufffd"}:
            found.append((item, text, noted.get(item, Facts())))
    return found, len(items) - len(found)


def _names(item: tuple[str, str], facts: Facts) -> list[str]:
    host = facts.address.split("://")[-1].split("/")[0].split(":")[0]
    return [facts.user, facts.user.split("@")[0], item[1], *host.split(".")]


def look_weak(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    checked, skipped = _passwords(core, who, places)
    core.audit.append(who.actor, actions.SECRET_READ, f"judged {len(checked)} passwords", "ok")
    judged = [(item, weak(text, *_names(item, facts))) for item, text, facts in checked]
    return {
        "items": [{"folder": f, "name": n, "why": why} for (f, n), why in judged if why],
        "checked": len(checked),
        "skipped": skipped,
    }


def _rests(raw: bytes) -> set[str]:
    """The rest of each leaked hash in an answer. Padding is asked for, so a real answer is never
    empty: anything else, such as the sign-in page of a network, is no answer."""
    rests = set()
    lines = raw.decode("ascii", "replace").split()
    if not lines:
        raise httpx.HTTPError("empty")
    for line in lines:
        found = _LINE.fullmatch(line)
        if found is None:
            raise httpx.HTTPError("not an answer")
        if int(found[2]):  # 0 is padding
            rests.add(found[1].upper())
    return rests


def _leaked(prefixes: Iterable[str]) -> dict[str, set[str]]:
    """Per prefix the rest of each leaked hash; one without an answer is not in it."""
    end = time.monotonic() + SECONDS
    failed = threading.Event()  # after one failure the rest would not get an answer either

    def ask(http: httpx.Client, prefix: str) -> set[str] | None:
        left = end - time.monotonic()
        if failed.is_set() or left <= 0:
            return None
        try:
            raw = bytearray()
            url, wait = SERVICE + prefix, min(PATIENCE, left)
            with http.stream("GET", url, timeout=wait) as answer:
                if answer.status_code != 200:
                    raise httpx.HTTPError("refused")
                for chunk in answer.iter_bytes():
                    raw += chunk
                    if len(raw) > MAX_ANSWER or time.monotonic() > end:
                        raise httpx.HTTPError("too much")
            return _rests(bytes(raw))
        except httpx.HTTPError:
            failed.set()
            log.warning("a question about leaked passwords got no answer")
            return None

    # In another order each time: when the time runs out, it is not always for the same ones.
    todo = list(prefixes)
    secrets.SystemRandom().shuffle(todo)
    with (
        httpx.Client(
            follow_redirects=False,
            trust_env=False,
            transport=TRANSPORT,
            headers={"User-Agent": "password-check", "Add-Padding": "true"},
        ) as http,
        ThreadPoolExecutor(AT_ONCE) as pool,
    ):
        answers = list(pool.map(lambda prefix: ask(http, prefix), todo))
    return {prefix: rests for prefix, rests in zip(todo, answers, strict=True) if rests is not None}


def look_leaked(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    checked, skipped = _passwords(core, who, places)
    hashes = {
        # SHA-1 because the service is asked by it; it protects nothing here.
        item: hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest().upper()
        for item, text, _ in checked
    }
    core.audit.append(
        who.actor,
        actions.SECRET_READ,
        f"asked an outside service about {len(hashes)} passwords, by a part of their hash",
        "ok",
    )
    answers = _leaked({one[:PREFIX] for one in hashes.values()})
    return {
        "items": [
            {"folder": f, "name": n}
            for (f, n), one in hashes.items()
            if one[PREFIX:] in answers.get(one[:PREFIX], ())
        ],
        "checked": sum(one[:PREFIX] in answers for one in hashes.values()),
        "missed": sum(one[:PREFIX] not in answers for one in hashes.values()),
        "skipped": skipped,
    }


def routes(
    api: APIRouter,
    core: Core,
    places: Callable[[], Places],
    confirm: Callable[[Request, Principal], None],
    errors: Callable[[], Any],
) -> None:
    """``confirm`` and ``errors`` as in :func:`mvd.security.moving.routes`."""

    @api.post("/look/weak")
    def weak_passwords(who: CallerDep, request: Request) -> dict[str, Any]:
        person_only(core, request, who, actions.SECRET_READ)
        confirm(request, who)
        with errors():
            return look_weak(core, who, places())

    @api.post("/look/leaked")
    def leaked_passwords(who: CallerDep, request: Request) -> dict[str, Any]:
        person_only(core, request, who, actions.SECRET_READ)
        confirm(request, who)
        if not _asking.acquire(blocking=False):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {"code": "already_checking", "message": "a check of leaked passwords is running"},
            )
        try:
            with errors():
                return look_leaked(core, who, places())
        finally:
            _asking.release()
