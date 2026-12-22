"""Speech to text at OpenAI (ADR 0022 decision 5): one fixed address, so the key never goes
anywhere else. Request form checked against the provider's documentation on 22-12-2026."""

from __future__ import annotations

import json
import time
from io import BytesIO

import httpx

URL = "https://api.openai.com/v1/audio/transcriptions"
MODEL = "gpt-transcribe"
SECONDS = 60.0  # for all of it; no single wait is longer than PATIENCE
PATIENCE = 25.0
MAX_ANSWER = 256 * 1024
# Replaced in tests; None is the real network.
TRANSPORT: httpx.BaseTransport | None = None


class ProviderError(Exception):
    """The provider gave no text; ``code`` says why, never with its words or the key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Upload(BytesIO):
    """The file to send, that stops when the time is up: a slow way out ends too."""

    def __init__(self, data: bytes, end: float) -> None:
        super().__init__(data)
        self._end = end

    def read(self, size: int | None = -1, /) -> bytes:
        if time.monotonic() > self._end:
            raise ProviderError("provider_unreachable")
        return super().read(size)


def _code(status: int) -> str:
    if status in (401, 403):
        return "key_refused"
    if status == 429:
        return "provider_limit"
    return "provider_failed"


def transcribe(key: str, wav: bytes, languages: tuple[str, ...]) -> str:
    """The words in a WAV file. No redirects and no proxy from the environment."""
    end = time.monotonic() + SECONDS
    raw = bytearray()
    data: dict[str, str | list[str]] = {"model": MODEL, "response_format": "json"}
    if languages:
        data["languages[]"] = list(languages)
    try:
        with (
            httpx.Client(
                timeout=httpx.Timeout(PATIENCE, connect=10.0),
                follow_redirects=False,
                trust_env=False,
                transport=TRANSPORT,
            ) as http,
            http.stream(
                "POST",
                URL,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                data=data,
                files={"file": ("turn.wav", _Upload(wav, end), "audio/wav")},
            ) as answer,
        ):
            if answer.status_code != 200:
                raise ProviderError(_code(answer.status_code))
            for chunk in answer.iter_bytes():
                raw += chunk
                if len(raw) > MAX_ANSWER:
                    raise ProviderError("provider_failed")
                if time.monotonic() > end:
                    raise ProviderError("provider_unreachable")
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        # UnicodeError: a key with characters that cannot be in a header.
        raise ProviderError("provider_unreachable") from None
    try:
        text = json.loads(raw)["text"]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("provider_failed") from None
    if not isinstance(text, str):
        raise ProviderError("provider_failed")
    return text
