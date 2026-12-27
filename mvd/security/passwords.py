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
import time
from collections.abc import Callable, Iterable
from typing import Any

import httpx
from fastapi import APIRouter, Request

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
    return "name" if len(rest) < SHORT and len(rest) < len(value) else ""


def _passwords(
    core: Core, who: Principal, places: Places
) -> list[tuple[tuple[str, str], str, Facts]]:
    noted = places.vault.all_details()
    items = [
        one for one in readable(core, who, places) if noted.get(one, Facts()).kind in _PASSWORDS
    ]
    found = []
    for item, raw in places.vault.values(items):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if len(text) <= LONGEST and "\n" not in text:
            found.append((item, text, noted.get(item, Facts())))
    return found


def _names(item: tuple[str, str], facts: Facts) -> list[str]:
    host = facts.address.split("://")[-1].split("/")[0].split(":")[0]
    return [facts.user, facts.user.split("@")[0], item[1], *host.split(".")]


def look_weak(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    checked = _passwords(core, who, places)
    core.audit.append(who.actor, actions.SECRET_READ, f"judged {len(checked)} passwords", "ok")
    judged = [(item, weak(text, *_names(item, facts))) for item, text, facts in checked]
    return {
        "items": [{"folder": f, "name": n, "why": why} for (f, n), why in judged if why],
        "checked": len(checked),
    }


def _leaked(prefixes: Iterable[str]) -> dict[str, set[str]]:
    """Per prefix the rest of each leaked hash; one without an answer is not in it."""
    end = time.monotonic() + SECONDS
    found: dict[str, set[str]] = {}
    with httpx.Client(
        follow_redirects=False,
        trust_env=False,
        transport=TRANSPORT,
        timeout=PATIENCE,
        headers={"User-Agent": "password-check", "Add-Padding": "true"},
    ) as http:
        for prefix in prefixes:
            try:
                raw = bytearray()
                with http.stream("GET", SERVICE + prefix) as answer:
                    if answer.status_code != 200:
                        raise httpx.HTTPError("refused")
                    for chunk in answer.iter_bytes():
                        raw += chunk
                        if len(raw) > MAX_ANSWER or time.monotonic() > end:
                            raise httpx.HTTPError("too much")
            except httpx.HTTPError:
                log.warning("a question about leaked passwords got no answer")
                break  # the next one would not get one either
            rests = set()
            for line in raw.decode("ascii", "replace").splitlines():
                rest, _, times = line.partition(":")
                if times.strip() not in ("", "0"):  # 0 is padding
                    rests.add(rest.strip().upper())
            found[prefix] = rests
    return found


def look_leaked(core: Core, who: Principal, places: Places) -> dict[str, Any]:
    hashes = {
        # SHA-1 because the service is asked by it; it protects nothing here.
        item: hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest().upper()
        for item, text, _ in _passwords(core, who, places)
    }
    core.audit.append(
        who.actor,
        actions.SECRET_READ,
        f"asked an outside service about {len(hashes)} passwords, by a part of their hash",
        "ok",
    )
    answers = _leaked(sorted({one[:PREFIX] for one in hashes.values()}))
    return {
        "items": [
            {"folder": f, "name": n}
            for (f, n), one in hashes.items()
            if one[PREFIX:] in answers.get(one[:PREFIX], ())
        ],
        "checked": sum(one[:PREFIX] in answers for one in hashes.values()),
        "missed": sum(one[:PREFIX] not in answers for one in hashes.values()),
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
        with errors():
            return look_leaked(core, who, places())
