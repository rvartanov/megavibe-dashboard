"""Speech to text at OpenAI (ADR 0022 decision 5). Request form checked against the provider's
documentation on 22-12-2026."""

from __future__ import annotations

import json

from mvd.ai import provider
from mvd.ai.provider import ProviderError

URL = "https://api.openai.com/v1/audio/transcriptions"
MODEL = "gpt-transcribe"
MAX_ANSWER = 256 * 1024


def transcribe(key: str, wav: bytes, languages: tuple[str, ...]) -> str:
    """The words in a WAV file."""
    end = provider.deadline()
    data: dict[str, str | list[str]] = {"model": MODEL, "response_format": "json"}
    if languages:
        data["languages[]"] = list(languages)
    try:
        raw = provider.post(
            URL,
            {"Authorization": f"Bearer {key}", "Accept": "application/json"},
            end=end,
            limit=MAX_ANSWER,
            data=data,
            files={"file": ("turn.wav", provider.Upload(wav, end), "audio/wav")},
        )
    except ProviderError as exc:
        raise ProviderError("provider_failed" if exc.code == "not_found" else exc.code) from None
    try:
        text = json.loads(raw)["text"]
    except (ValueError, KeyError, TypeError):
        raise ProviderError("provider_failed") from None
    if not isinstance(text, str):
        raise ProviderError("provider_failed")
    return text
