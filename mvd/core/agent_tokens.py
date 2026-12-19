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
:data:`TOKEN_SECONDS`. Nothing is stored: a token is checked by its signature.

Pairwise ids at a service use the service's own salt (the one its people's subjects use).
Roles have no salt row; their ids use a key derived from the signing keys' wrapping key, so
they stay stable while that file does.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from typing import Any

from mvd.core.approvals import ApprovalRequired
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal
from mvd.core.oauth import MAX_TOKEN_LENGTH, OAuthError
from mvd.core.oidc import USE_ACTION, b64u, service_scope, sign_jwt
from mvd.core.permissions import scope_segment
from mvd.core.proposals import ProposalFiled

GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 (a URN)
TOKEN_SECONDS = 5 * 60
MAX_AUDIENCE_LENGTH = 200


def role_scope(name: str) -> str:
    return f"role:{scope_segment(name)}"


def _pairwise(salt: bytes, value: str) -> str:
    return b64u(hmac.new(salt, value.encode("utf-8"), hashlib.sha256).digest())


def _principal(core: Core, token: str, issuer: str) -> Principal:
    """The agent a credential belongs to: an MVD token, or an OAuth access token of the
    MCP server at this issuer (ADR 0003 decision 9)."""
    failure = OAuthError("invalid_grant", "the subject token is not valid", 400)
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise failure
    found = (
        core.oauth.authenticate(token, issuer=issuer)
        if core.oauth.is_access_token(token)
        else core.identities.authenticate(token)
    )
    if found is None or not found.active or found.kind is not Kind.AGENT:
        raise failure
    return found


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
        if role is None or not role.active:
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
    who = _principal(core, subject_token, issuer)
    scope, salt = _audience(core, audience)
    signing = core.oidc.keys.current()

    def issue() -> str:
        now = int(datetime.now(UTC).timestamp())
        entity = _pairwise(salt, who.id)
        claims: dict[str, Any] = {
            "iss": issuer,
            "aud": audience,
            "sub": entity,
            "client_id": entity,
            "iat": now,
            "exp": now + TOKEN_SECONDS,
            "jti": secrets.token_urlsafe(16),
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

    try:
        token = core.perform(who, USE_ACTION, issue, scope=scope, detail="agent-token")
    except (Forbidden, ApprovalRequired, ProposalFiled):
        raise OAuthError("invalid_target", "the audience is unknown or not allowed", 400) from None
    return {
        "access_token": token,
        "issued_token_type": ACCESS_TOKEN_TYPE,
        "token_type": "Bearer",
        "expires_in": TOKEN_SECONDS,
    }
