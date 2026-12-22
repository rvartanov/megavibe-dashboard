"""One request to a speech provider (ADR 0022 decision 5): to an address fixed in the code, with
one time limit for all of it, no redirects and no proxy from the environment."""

from __future__ import annotations

import time
from io import BytesIO
from typing import Any

import httpx

SECONDS = 60.0  # for all of it; no single wait is longer than PATIENCE
PATIENCE = 25.0
MAX_REFUSAL = 16 * 1024
# Replaced in tests; None is the real network.
TRANSPORT: httpx.BaseTransport | None = None


class ProviderError(Exception):
    """The provider gave no answer; ``code`` says why, never with its words or the key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Upload(BytesIO):
    """A file to send, that stops when the time is up: a slow way out ends too."""

    def __init__(self, data: bytes, end: float) -> None:
        super().__init__(data)
        self._end = end

    def read(self, size: int | None = -1, /) -> bytes:
        if time.monotonic() > self._end:
            raise ProviderError("provider_unreachable")
        return super().read(size)


def deadline() -> float:
    return time.monotonic() + SECONDS


def _code(status: int, said: bytes) -> str:
    # ElevenLabs answers 401 also when the credit is used up.
    if status in (402, 429) or b'"quota_exceeded"' in said:
        return "provider_limit"
    if status in (401, 403):
        return "key_refused"
    if status == 404 or b'"voice_not_found"' in said:
        return "not_found"
    return "provider_failed"


def _read(answer: httpx.Response, limit: int, end: float) -> bytes | None:
    """The body, or None when it is longer than ``limit``."""
    raw = bytearray()
    for chunk in answer.iter_bytes():
        raw += chunk
        if len(raw) > limit:
            return None
        if time.monotonic() > end:
            raise ProviderError("provider_unreachable")
    return bytes(raw)


def post(url: str, headers: dict[str, str], *, end: float, limit: int, **body: Any) -> bytes:
    """What the provider answers to ``body`` (httpx's ``data``, ``files``, ``json``), at most
    ``limit`` bytes."""
    try:
        with (
            httpx.Client(
                timeout=httpx.Timeout(PATIENCE, connect=10.0),
                follow_redirects=False,
                trust_env=False,
                transport=TRANSPORT,
            ) as http,
            # Not packed: a small packed answer could unpack to far more than the limit at once.
            http.stream(
                "POST", url, headers={**headers, "Accept-Encoding": "identity"}, **body
            ) as answer,
        ):
            if answer.headers.get("content-encoding", "identity") != "identity":
                raise ProviderError("provider_failed")
            if answer.status_code != 200:
                said = _read(answer, MAX_REFUSAL, end) or b""
                raise ProviderError(_code(answer.status_code, said))
            raw = _read(answer, limit, end)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        # UnicodeError: a key with characters that cannot be in a header.
        raise ProviderError("provider_unreachable") from None
    if raw is None:
        raise ProviderError("provider_failed")
    return raw
