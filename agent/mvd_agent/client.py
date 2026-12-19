"""Talking to MVD: HTTPS only (plain HTTP to loopback for tests), the token in a private file.

The token file holds only the token, is created with mode 0600 and is refused when anyone
but its owner can read it. The token is never printed or logged.
"""

from __future__ import annotations

import json
import os
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TIMEOUT = 30


class AgentError(Exception):
    """Something the operator should know; the message never holds the token."""


def check_url(url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise AgentError("the MVD address must use https")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise AgentError("the MVD address takes no user, query or fragment")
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
        raise AgentError(f"cannot read the token file ({type(exc).__name__})") from None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise AgentError("the token file must be a regular file of this user with mode 0600")
    token = path.read_text(encoding="ascii").strip()
    if not token:
        raise AgentError("the token file is empty")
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
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310
            return json.loads(answer.read(1024 * 1024) or b"null")
    except urllib.error.HTTPError as exc:
        code = ""
        try:
            detail = json.loads(exc.read(64 * 1024)).get("detail")
            if isinstance(detail, dict):
                code = str(detail.get("code") or "")
        except (ValueError, AttributeError):
            pass
        raise AgentError(f"MVD answered {exc.code} {code}".strip()) from None
    except (OSError, ValueError) as exc:
        raise AgentError(f"cannot reach MVD ({type(exc).__name__})") from None
