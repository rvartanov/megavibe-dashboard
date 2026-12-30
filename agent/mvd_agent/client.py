"""Talking to MVD: HTTPS only (plain HTTP to loopback for tests), the token in a private file.

The token file holds only the token, is created with mode 0600 and is refused when anyone
but its owner can read it. The token is never printed or logged.
"""

from __future__ import annotations

import http.client
import json
import os
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mvd_agent.messages import text

TIMEOUT = 30


class AgentError(Exception):
    """Something the operator should know; the message never holds the token.

    It carries a catalogue key and its parameters; ``str()`` gives the text in the
    operator's language.
    """

    def __init__(self, key: str, **params: object) -> None:
        super().__init__(key)
        self.key = key
        self.params = params

    @property
    def away(self) -> bool:
        """MVD did not answer or is not working now; it did not refuse anything."""
        status = self.params.get("status")
        return self.key == "error.unreachable" or (isinstance(status, int) and status >= 500)

    def __str__(self) -> str:
        return text(self.key, **self.params)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the bearer token must not reach another address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def check_url(url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise AgentError("error.url_scheme")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise AgentError("error.url_parts")
    return url.rstrip("/")


def write_token(path: Path, token: str) -> None:
    """Write the token atomically, readable by the owner only."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(token + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_token(path: Path) -> str:
    try:
        info = path.lstat()
    except OSError as exc:
        raise AgentError("error.token_unreadable", kind=type(exc).__name__) from None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise AgentError("error.token_mode")
    token, problem = "", None
    try:
        token = path.read_text(encoding="ascii").strip()
    except (OSError, ValueError) as exc:
        problem = type(exc).__name__
    if problem is not None:
        # Raised out here: a decoding error holds the whole file, token included.
        raise AgentError("error.token_unreadable", kind=problem)
    if not token:
        raise AgentError("error.token_empty")
    return token


def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
    """One JSON request; an HTTP error becomes :class:`AgentError` with its status and code."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, method=method)  # noqa: S310
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read(1024 * 1024) or b"null")
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise AgentError("error.redirect") from None
        code = ""
        try:
            detail = json.loads(exc.read(64 * 1024)).get("detail")
            if isinstance(detail, dict):
                code = str(detail.get("code") or "")
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            pass  # not our answer, or it broke off: the status alone says enough
        raise AgentError("error.http", status=exc.code, code=code) from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise AgentError("error.unreachable", kind=type(exc).__name__) from None
