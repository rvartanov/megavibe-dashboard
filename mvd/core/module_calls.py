"""The proof MVD gives with a call it passes on to a module (ADR 0027 decision 10).

A JWT of a type of its own, ``mvd-call+jwt``, signed with the keys MVD signs other tokens with:
whoever takes a sign-in token refuses it, and a module takes nothing else. It is for one module
(``aud``), one action (``mvd_action``), one call (``mvd_call``) and one body (``mvd_body``, the
SHA-256 of the exact bytes in hex), and lasts :data:`CALL_SECONDS`. ``sub`` is the role that the
caller acts as, or the caller itself; ``act`` is always who acts. Both are the ids that this
service knows them by. The credential of the caller never goes along.

This only signs. Whether the caller may do the action is decided before, by ``Core.perform``.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from mvd.core.agent_tokens import pairwise
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.oidc import Service, sign_jwt

TYPE = "mvd-call+jwt"
CALL_SECONDS = 60


def sign_call(
    core: Core,
    who: Principal,
    service: Service,
    *,
    issuer: str,
    action: str,
    call: str,
    body: bytes,
) -> str:
    """The proof for one call of ``action`` with exactly this ``body``, as ``who``. Never for who
    acts for somebody else: it would name that person as the one who acts."""
    if who.via is not None or who.standing is not None:
        raise ValueError("a call to a module is signed for who makes it")
    salt = core.oidc.salt(service.client_id)
    now = int(datetime.now(UTC).timestamp())
    entity = pairwise(salt, who.id)
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": f"module:{service.name}",
        "sub": entity,
        "act": {"sub": entity, "name": who.name},
        "iat": now,
        "exp": now + CALL_SECONDS,
        "jti": call,
        "mvd_action": action,
        "mvd_call": call,
        "mvd_body": hashlib.sha256(body).hexdigest(),
    }
    if who.role is not None and who.assignment is not None:
        role = core.roles.role_by_name(who.role)
        claims["sub"] = pairwise(salt, "role " + (role.id if role is not None else who.role))
        claims["mvd_role"] = who.role
    kid, key = core.oidc.keys.current()
    return sign_jwt(key, kid, claims, typ=TYPE)
