"""A public entrance (``mvd serve --public-origin URL``, ADR 0013 A): an address of MVD that
the internet reaches.

It serves the same MVD as a private entrance, the whole portal and MCP, but only through
two front doors: a person signs in with a passkey or with name, password and second step,
and an agent uses MCP (OAuth, or a role token in the header) and the token exchange. Every
other way in is closed here, whatever the proxy in front passes on:

- pasting a token into the sign-in page,
- one-time sign-in links (``mvd link`` and recovery by mail; recovery stays private),
- MCP with the secret in the URL,
- a bearer token on ``/api/*`` (a leaked agent token reaches MCP only).

Private entrances are not limited by this."""

from __future__ import annotations

from collections.abc import Mapping

# Sign-in ways that are closed on a public entrance: (method, exact path).
CLOSED: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/core/session"),  # a pasted token
        ("POST", "/api/core/session/link"),  # a one-time link
        ("POST", "/api/core/session/recover"),  # a recovery link by mail
    }
)
MCP_BY_URL = "/mcp/u/"  # the secret-in-the-URL MCP address


def refused(method: str, path: str, headers: Mapping[str, str]) -> bool:
    """Whether a public entrance refuses ``method path`` with these request headers."""
    if (method.upper(), path.rstrip("/") or "/") in CLOSED:
        return True
    if path.startswith(MCP_BY_URL) or path.rstrip("/") == MCP_BY_URL.rstrip("/"):
        return True
    return (path == "/api" or path.startswith("/api/")) and "authorization" in {
        key.lower() for key in headers
    }


def methods(public: bool) -> dict[str, bool]:
    """The ways to sign in on an entrance, for the sign-in page."""
    return {"passkey": True, "password": True, "token": not public, "link": not public}
