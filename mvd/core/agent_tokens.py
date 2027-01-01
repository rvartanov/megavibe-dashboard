"""Agents prove who they are to estate services (ADR 0007 decisions 2, 3 and 10).

An agent trades its own MVD credential for a short-lived token for one audience: a
registered service (``service:<name>``) or another role (``role:<name>``). This is the token
exchange grant (RFC 8693) at the OpenID Connect token endpoint; the agent is not a registered
client, so the credential it presents is its authentication.

The answer is a JWT access token (RFC 9068, header ``typ`` ``at+jwt``) signed with the same
Ed25519 keys as the ID tokens, valid :data:`TOKEN_SECONDS`. It names:

- ``sub``: the role the agent acts as (or the entity itself when it acts as itself), as a
  pairwise id for that audience, so two audiences cannot link their ids;
- ``act`` (RFC 8693): the entity that actually acts, also pairwise, with its name;
- ``client_id``: the same pairwise entity id (RFC 9068 asks for one);
- ``mvd_role``, ``mvd_assignment`` (pairwise) and a readable ``name``;
- ``aud``, ``iss``, ``iat``, ``exp`` and a random ``jti``.

MVD checks, live, at every exchange: the credential is valid and its principal is an active
agent (people sign in with OpenID Connect instead), the audience exists and is enabled, and
the principal may do ``core.service.use`` on it, through :meth:`Core.perform`, which also
writes the audit entry. A narrowed token stays narrowed: it needs ``core.service.use`` on
that audience in its restriction. Ending the assignment, disabling the role or the entity, or
removing the grant stops new tokens at once; issued ones run out within
:data:`TOKEN_SECONDS`. A service checks a token by its signature; for a risky step it asks
MVD (introspection, RFC 7662, decision 4), which checks all of the above again, live. For
that MVD keeps, per token until it expires, its ``jti``, audience and which credential it
was issued for; never the token itself.

Pairwise ids at a service use the service's own salt (the one its people's subjects use).
Roles have no salt row; their ids use a key derived from the signing keys' wrapping key, so
they stay stable while that file does.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal
from mvd.core.oauth import MAX_TOKEN_LENGTH, OAuthError
from mvd.core.oidc import USE_ACTION, Service, b64u, service_scope, sign_jwt
from mvd.core.permissions import Mode, by_itself, scope_segment
from mvd.core.proposals import ProposalFiled
from mvd.core.storage import utc_now

GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 (a URN)
TOKEN_SECONDS = 5 * 60
MAX_AUDIENCE_LENGTH = 200
MAX_JWT_LENGTH = 4096


def role_scope(name: str) -> str:
    return f"role:{scope_segment(name)}"


def _pairwise(salt: bytes, value: str) -> str:
    return b64u(hmac.new(salt, value.encode("utf-8"), hashlib.sha256).digest())


def _principal(core: Core, token: str, issuer: str) -> tuple[str, Principal]:
    """``(credential, principal)`` for the agent a credential belongs to: an MVD token, or
    an OAuth access token of the MCP server at this issuer (ADR 0003 decision 9). The
    credential reference (``token:<id>``, or ``access:<hash>`` for the one OAuth access
    token) lets introspection check it again later: revoked or expired is inactive."""
    failure = OAuthError("invalid_grant", "the subject token is not valid", 400)
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise failure
    if core.oauth.is_access_token(token):
        by_access = core.oauth.lookup(token, issuer=issuer)
        found = None if by_access is None else (f"access:{by_access[0]}", by_access[1])
    else:
        by_token = core.identities.lookup(token)
        found = None if by_token is None else (f"token:{by_token[0]}", by_token[1])
    if found is None or not found[1].active or found[1].kind is not Kind.AGENT:
        raise failure
    return found


def _live_credential(core: Core, credential: str, issuer: str) -> Principal | None:
    kind, _, ident = credential.partition(":")
    if kind == "token":
        live = core.identities.token_principal(ident)
        return live[0] if live is not None else None
    if kind == "access":
        hashed, _, home = ident.partition("@")
        return core.oauth.access_principal(hashed, issuer=home or issuer)
    return None


def _audience(core: Core, audience: str) -> tuple[str, bytes]:
    """``(scope, salt)`` for an audience that exists and is enabled; ``invalid_target``
    otherwise, without saying which part failed."""
    unknown = OAuthError("invalid_target", "the audience is unknown or not allowed", 400)
    kind, sep, name = audience.partition(":")
    if not sep or not name or len(audience) > MAX_AUDIENCE_LENGTH:
        raise unknown
    if kind == "service":
        service = core.oidc.service(name)
        if service is None or service.disabled:
            raise unknown
        return service_scope(name), core.oidc.salt(service.client_id)
    if kind == "role":
        role = core.roles.role_by_name(name)
        # By its own name only: an alias can move to another role, and a receiver that checks
        # the proof by itself could not tell.
        if role is None or not role.active or role.name != name:
            raise unknown
        return role_scope(name), core.oidc.keys.derived(b"agent-token role " + name.encode())
    raise unknown


def exchange(
    core: Core,
    *,
    issuer: str,
    subject_token: str,
    subject_token_type: str,
    audience: str,
    requested_token_type: str | None = None,
) -> dict[str, object]:
    """One token exchange: a signed access token for ``audience``, or :class:`OAuthError`."""
    if subject_token_type != ACCESS_TOKEN_TYPE:
        raise OAuthError("invalid_request", "subject_token_type must be an access token", 400)
    if requested_token_type not in (None, "", ACCESS_TOKEN_TYPE):
        raise OAuthError("invalid_request", "only an access token can be requested", 400)
    credential, who = _principal(core, subject_token, issuer)
    core.identities.seen(who.id)
    kind, _, ident = credential.partition(":")
    if kind == "token":
        core.identities.used(ident)
    token = _sign(core, credential, who, issuer=issuer, audience=audience)
    return {
        "access_token": token,
        "issued_token_type": ACCESS_TOKEN_TYPE,
        "token_type": "Bearer",
        "expires_in": TOKEN_SECONDS,
    }


def prove(
    core: Core,
    who: Principal,
    *,
    token: str,
    home: str | None,
    issuer: str,
    audience: str,
    detail: str,
) -> str:
    """The same token for a call MVD itself makes for ``who``, who came in with ``token`` at the
    address ``home``. ``issuer`` is the address of MVD the service knows. Raises
    :class:`OAuthError` as an exchange does."""
    credential, found = _principal(core, token, home or "")
    if (found.id, found.assignment) != (who.id, who.assignment):
        # Work for somebody else inside this call never leans on the caller's key.
        raise OAuthError("invalid_grant", "the subject token is not valid", 400)
    if credential.startswith("access:") and home != issuer:
        credential += f"@{home}"  # where to check it again (see _live_credential)
    # With what the key may do, which can be less than what ``who`` was handed on with.
    return _sign(core, credential, found, issuer=issuer, audience=audience, detail=detail)


def may_prove(core: Core, who: Principal, name: str) -> bool:
    """Whether ``who`` would get a token for the service ``name`` now, without asking anybody."""
    service = core.oidc.service(name)
    return service is not None and not service.disabled and _stands(core, who, service_scope(name))


def _stands(core: Core, who: Principal, scope: str) -> bool:
    if not who.active or who.kind is not Kind.AGENT or not _by_its_own(core, who, scope):
        return False
    if core.permissions.mode(who, USE_ACTION, scope) is Mode.APPROVE:
        return False  # no new token without a yes, so an earlier one stops too
    # As at the exchange: a signed agent token speaks for its own role only.
    who = replace(who, roles=(who.role,) if who.role else (), adds=False)
    return core.permissions.allowed(who, USE_ACTION, scope)


def _sign(
    core: Core,
    credential: str,
    who: Principal,
    *,
    issuer: str,
    audience: str,
    detail: str = "agent-token",
) -> str:
    scope, salt = _audience(core, audience)
    signing = core.oidc.keys.current()

    def issue() -> str:
        now = int(datetime.now(UTC).timestamp())
        jti = secrets.token_urlsafe(16)
        expires = (datetime.now(UTC) + timedelta(seconds=TOKEN_SECONDS)).isoformat(
            timespec="microseconds"
        )
        with core.store.unit() as conn:
            conn.execute("DELETE FROM oidc_agent_token WHERE expires_at <= ?", (utc_now(),))
            conn.execute(
                "INSERT INTO oidc_agent_token (jti, audience, credential, issuer, expires_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (jti, audience, credential, issuer, expires),
            )
        entity = _pairwise(salt, who.id)
        claims: dict[str, Any] = {
            "iss": issuer,
            "aud": audience,
            "sub": entity,
            "client_id": entity,
            "iat": now,
            "exp": now + TOKEN_SECONDS,
            "jti": jti,
            "name": who.name,
        }
        if who.role is not None and who.assignment is not None:
            role = core.roles.role_by_name(who.role)
            subject = role.id if role is not None else who.role
            claims["sub"] = _pairwise(salt, "role " + subject)
            claims["act"] = {"sub": entity, "name": who.name}
            claims["mvd_role"] = who.role
            claims["mvd_assignment"] = _pairwise(salt, "assignment " + who.assignment)
            claims["name"] = f"{who.role} ({who.name})"
        kid, key = signing
        return sign_jwt(key, kid, claims, typ="at+jwt")

    if not _by_its_own(core, who, scope):
        core.audit.append(who.actor, USE_ACTION, f"{scope} {detail}", "denied")
        raise OAuthError("invalid_target", "the audience is unknown or not allowed", 400)
    # The token names one role (``sub``, ``mvd_role``), so that role alone must allow the
    # audience: a connection's other roles (plan step 0c) do not lend it their rights here.
    # What makes it stricter still counts: a single right in mode "report" is reported.
    at_least = core.permissions.mode(who, USE_ACTION, scope) or Mode.FREE
    if who.assignment is not None and who.role is not None:
        who = replace(who, roles=(who.role,), adds=False)
    try:
        return core.perform(who, USE_ACTION, issue, scope=scope, detail=detail, at_least=at_least)
    except (Forbidden, ApprovalRequired, ProposalFiled):
        raise OAuthError("invalid_target", "the audience is unknown or not allowed", 400) from None


def _by_its_own(core: Core, who: Principal, scope: str) -> bool:
    """A token names the role it leans on. So whoever came in without one needs a right that is
    not through a role, and a stricter single right counts for whoever came in with one."""
    if who.assignment is not None:
        return core.permissions.mode(who, USE_ACTION, scope) is not Mode.APPROVE
    answer = core.permissions.answer(who, USE_ACTION, scope)
    return answer.mode is None or by_itself(answer.because)


# -- introspection (ADR 0007 decision 4) ------------------------------------------------


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _verified(core: Core, token: str) -> dict[str, Any] | None:
    """The claims of an agent token whose signature verifies with a published key."""
    if not token or len(token) > MAX_JWT_LENGTH or token.count(".") != 2:
        return None
    header_b64, payload_b64, signature_b64 = token.split(".")
    try:
        header = json.loads(_b64d(header_b64))
        if not isinstance(header, dict) or header.get("typ") != "at+jwt":
            return None
        if header.get("alg") != "EdDSA":
            return None
        keys = {k["kid"]: k for k in core.oidc.keys.published()}
        jwk = keys.get(str(header.get("kid")))
        if jwk is None:
            return None
        public = Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))
        public.verify(_b64d(signature_b64), f"{header_b64}.{payload_b64}".encode("ascii"))
        claims = json.loads(_b64d(payload_b64))
    except (ValueError, binascii.Error, InvalidSignature, UnicodeError):
        return None
    return claims if isinstance(claims, dict) else None


INACTIVE: dict[str, object] = {"active": False}


def introspect(core: Core, service: Service, token: str, *, issuer: str) -> dict[str, object]:
    """RFC 7662 for a registered service: ``active`` only for an agent token made for this
    service, at this issuer, not expired, whose credential, assignment and grant still
    stand. Anything else is ``{"active": false}`` with nothing more."""
    claims = _verified(core, token)
    audience = f"service:{service.name}"
    if (
        claims is None
        or claims.get("iss") != issuer
        or claims.get("aud") != audience
        or not isinstance(claims.get("exp"), int)
        or claims["exp"] <= int(datetime.now(UTC).timestamp())
        or service.disabled
    ):
        return INACTIVE
    with core.store.reading() as conn:
        row = conn.execute(
            "SELECT audience, credential, issuer, expires_at FROM oidc_agent_token WHERE jti = ?",
            (str(claims.get("jti")),),
        ).fetchone()
    if row is None or row[0] != audience or row[2] != issuer or str(row[3]) <= utc_now():
        return INACTIVE
    who = _live_credential(core, str(row[1]), issuer)
    if who is None or not _stands(core, who, service_scope(service.name)):
        return INACTIVE
    kept = ("iss", "aud", "sub", "client_id", "iat", "exp", "jti", "name", "act", "mvd_role")
    return {"active": True, "token_type": "Bearer"} | {k: claims[k] for k in kept if k in claims}
