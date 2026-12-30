"""What is different about Google (ADR 0029). Its Gemini models speak chat completions at an address
of their own. A call of a tool has a signature that must go back with its result, and what an
answer cost is worked out here. Read on 30-12-2026: aistudio.google.com/docs (openai, pricing,
thought-signatures) and api-reference/models."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from mvd.ai import wire
from mvd.ai.openai_models import Price
from mvd.core.aiport import Listed, ModelError

HOME = "https://generativelanguage.googleapis.com/v1beta"
ADDRESS = f"{HOME}/openai"
# Dollars per million tokens, thinking included in the answer. The two that become dearer on
# 01-01-2027 have the price from then on.
PRICES: Mapping[str, Price] = {
    "gemini-helium": Price(1.5, 0.075, 7.5),
    "gemini-4-carbon": Price(4, 0.2, 20),
    "gemini-4-neon": Price(3, 0.15, 15),
    "gemini-4-hydrogen": Price(1.5, 0.075, 7.5),
    "gemini-3.8-flash": Price(1.5, 0.15, 7.5),
    "gemini-3.6-flash": Price(1.5, 0.15, 7.5),
}
# A model without a price here counts as the dearest of the list, so rather too much.
OTHER = Price(4, 4, 20)
# For a call that another model asked: without a signature the whole question is refused.
UNSIGNED: Mapping[str, Any] = {"google": {"thought_signature": "skip_thought_signature_validator"}}
# From 12-01-2027 writing to the cache costs a quarter more, and it does not say when it did.
WRITING = 1.25
_NAME = re.compile(r"models/([\w.-]{1,190})")
# These make pictures or sound, or only listen and speak; they take no tools.
_OTHER_WORK = re.compile(r"-(image|tts|audio|live|embedding)\b")


def most(model: str, size: int, answer: int) -> int:
    price = PRICES.get(model, OTHER)
    return int((size / 2 + 1000) * price.input * WRITING + answer * price.output) + 1


def cost(usage: Mapping[str, Any] | None, model: str) -> int | None:
    """Millionths of a dollar, or None when it does not say what was used."""
    tokens_in = wire.count(usage, "prompt_tokens")
    tokens_out = wire.count(usage, "completion_tokens")
    if tokens_in is None or tokens_out is None:
        return None
    # The thinking is paid too, and may stand in the total only.
    tokens_out = max(tokens_out, (wire.count(usage, "total_tokens") or 0) - tokens_in)
    read = min(wire.count(usage, "prompt_tokens_details", "cached_tokens") or 0, tokens_in)
    price = PRICES.get(model, OTHER)
    paid = (tokens_in - read) * price.input * WRITING + read * price.cached
    return int(paid + tokens_out * price.output) + 1


def _rows(key: str, patience: float) -> list[str]:
    more = {"x-goog-api-key": key}
    found = wire.get(f"{HOME}/models?pageSize=1000", "", patience, more).get("models")
    names = []
    for row in found if isinstance(found, list) else []:
        does = row.get("supportedGenerationMethods") if isinstance(row, dict) else None
        if not isinstance(does, list) or "generateContent" not in does:
            continue
        name = _NAME.fullmatch(str(row.get("name")))
        if name and not _OTHER_WORK.search(name[1]):
            names.append(name[1])
    return names


def models(key: str) -> list[Listed]:
    """The models that talk. The list does not say which levels of thinking each one takes."""
    return [Listed(name, name) for name in _rows(key, 15.0)]


def check(key: str, model: str) -> str:
    """Whether the provider takes this key for this model: empty, or the code why not. Free."""
    try:
        found = _rows(key, 5.0)
    except ModelError as exc:
        return exc.code
    return "" if model in found else "model_missing"
