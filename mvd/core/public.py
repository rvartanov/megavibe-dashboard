"""A public entrance (``mvd serve --public-origin URL``, ADR 0013 A): an address of MVD that
the internet reaches.

It serves the same MVD as a private entrance, the whole portal and MCP, but only through
two front doors: a person signs in with a passkey or with name, password and second step,
and an agent uses MCP (OAuth, or a role token in the header) and the token exchange. Every
other way in is closed here, whatever the proxy in front passes on:

- pasting a token into the sign-in page,
- one-time sign-in links (``mvd link`` and recovery by mail; recovery stays private),
- MCP with the secret in the URL,
- a bearer token on ``/api/*`` and its description ``/openapi.json`` (a leaked agent token
  reaches MCP only),
- a session of a remembered device: staying signed in is for the private entrances, so its
  cookie counts for nothing here,
- adding and fetching files,
- voice: sound to text and text to sound (ADR 0022 decision 10).

Private entrances are not limited by this. What makes a request public is the listener
it came in on (``mvd serve --public-listen``): a public listener applies these rules to every
request whatever its ``Host``, so a caller cannot pick a private host to get around them.

A local entrance (``mvd serve --local-origin URL``, ADR 0013 A.5) is a private entrance on an
address of the home network, for when names or the internet do not work. A passkey belongs to
a name and cannot work there, so a person has one front door: name, password and second step.
Pasted tokens, one-time links and remembered devices are closed there too."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any

from starlette.requests import cookie_parser

# The key in the ASGI scope that marks a request as one through a public entrance.
SCOPE_KEY = "mvd.public"
LOCAL_KEY = "mvd.local"  # and one through a local entrance


def mark(scope: MutableMapping[str, Any], public: bool, local: bool = False) -> None:
    scope[SCOPE_KEY] = public
    scope[LOCAL_KEY] = local and not public


def on_public(scope: Mapping[str, Any]) -> bool:
    """Whether the request came in through a public entrance (set by the app's middleware:
    always on the public listener, and on the private one for a public entrance's host)."""
    return bool(scope.get(SCOPE_KEY, False))


def on_local(scope: Mapping[str, Any]) -> bool:
    """Whether the request came in through a local entrance (never on the public listener)."""
    return bool(scope.get(LOCAL_KEY, False))


# Sign-in ways that are closed on a public and on a local entrance: (method, exact path).
CLOSED: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/core/session"),  # a pasted token
        ("POST", "/api/core/session/link"),  # a one-time link
        ("POST", "/api/core/session/recover"),  # a recovery link by mail
    }
)
# Files stay on the private entrances; what MCP gives an agent is all there is (ADR 0020 G).
FILES = ("/api/core/files", "/api/files")
# Voice too, until its use on a public entrance is decided (ADR 0022 decision 10).
VOICE = ("/api/ai/voice",)
MCP_BY_URL = "/mcp/u/"  # the secret-in-the-URL MCP address
API_DESCRIPTION = "/openapi.json"  # what the API offers; follows the rules of ``/api/*``


def drop_cookie(scope: MutableMapping[str, Any], name: str) -> None:
    """Take one cookie out of a request, as if the browser had not sent it. A part is read by the
    parser that reads the request later, so it cannot stay in under another spelling of the name."""
    headers = []
    for key, value in scope["headers"]:
        if key == b"cookie":
            parts = value.split(b";")
            kept = [part for part in parts if name not in cookie_parser(part.decode("latin-1"))]
            value = b";".join(kept).strip()
            if not value:
                continue
        headers.append((key, value))
    scope["headers"] = headers


def closed_sign_in(method: str, path: str) -> bool:
    """Whether ``method path`` is a way to sign in that only a usual entrance has."""
    return (method.upper(), path.rstrip("/") or "/") in CLOSED


def refused(method: str, path: str, headers: Mapping[str, str]) -> bool:
    """Whether a public entrance refuses ``method path`` with these request headers."""
    if closed_sign_in(method, path):
        return True
    if path.startswith(MCP_BY_URL) or path.rstrip("/") == MCP_BY_URL.rstrip("/"):
        return True
    if any(path == p or path.startswith(p + "/") for p in (*FILES, *VOICE)):
        return True
    api = path in ("/api", API_DESCRIPTION) or path.startswith("/api/")
    return api and "authorization" in {key.lower() for key in headers}


def methods(scope: Mapping[str, Any]) -> dict[str, bool]:
    """The ways to sign in on the entrance of this request, for the sign-in page."""
    local = on_local(scope)
    usual = not local and not on_public(scope)
    return {
        "passkey": not local,
        "password": True,
        "token": usual,
        "link": usual,
        "remember": usual,
    }
