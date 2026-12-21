"""A public origin (``mvd serve --public-origin URL``): the one address of MVD that the
internet reaches, so a person can connect an AI service from anywhere.

It answers only what the consent page and MCP/OAuth need, and it signs people in with a
passkey only: no password, second step, mail recovery, token or one-time link, so the
internet has nothing to guess. Everything else answers 404, whatever the proxy in front
passes on. The private origins are not limited by this."""

from __future__ import annotations

import re

# (method, path pattern) pairs; a pattern matches the whole path.
_ID = r"[A-Za-z0-9_-]{1,64}"
ROUTES: tuple[tuple[str, str], ...] = (
    # The shell, its files and texts.
    ("GET", r"/"),
    ("GET", r"/static/[A-Za-z0-9_./-]{1,200}"),
    ("GET", r"/api/ui/i18n/[a-z]{2}"),
    ("GET", r"/health"),
    # Passkey sign-in and sign-out; which ways this address offers.
    ("GET", r"/api/core/session/methods"),
    ("POST", r"/api/core/session/passkey/options"),
    ("POST", r"/api/core/session/passkey"),
    ("DELETE", r"/api/core/session"),
    # What the shell and the consent page read, and the decision.
    ("GET", r"/api/core/me"),
    ("GET", r"/api/core/nav"),
    ("GET", r"/api/core/estate/roles"),
    ("GET", r"/api/core/actions"),
    ("GET", rf"/api/core/oauth/requests/{_ID}"),
    ("POST", rf"/api/core/oauth/requests/{_ID}/decision"),
    # MCP and OAuth for MCP clients; token exchange for agents.
    ("GET", r"/mcp"),
    ("POST", r"/mcp"),
    ("DELETE", r"/mcp"),
    ("GET", r"/\.well-known/oauth-authorization-server"),
    ("GET", r"/\.well-known/oauth-protected-resource(/mcp)?"),
    ("GET", r"/\.well-known/openid-configuration"),
    ("GET", r"/oauth/authorize"),
    ("POST", r"/oauth/token"),
    ("OPTIONS", r"/oauth/token"),
    ("POST", r"/oauth/register"),
    ("OPTIONS", r"/oauth/register"),
    ("POST", r"/oauth/revoke"),
    ("OPTIONS", r"/oauth/revoke"),
    ("POST", r"/oidc/token"),
    ("OPTIONS", r"/oidc/token"),
    ("GET", r"/oidc/jwks"),
)
_COMPILED = tuple((method, re.compile(pattern)) for method, pattern in ROUTES)


def allowed(method: str, path: str) -> bool:
    """Whether a public origin answers ``method path``. ``HEAD`` counts as ``GET``."""
    wanted = "GET" if method.upper() == "HEAD" else method.upper()
    if ".." in path:
        return False
    return any(m == wanted and p.fullmatch(path) for m, p in _COMPILED)
