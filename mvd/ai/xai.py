"""What is different about xAI (ADR 0029). It speaks the Responses API of OpenAI, gives the levels
of each model in its list, and says itself what an answer cost. Read on 30-12-2026:
docs.grok.com/docs/api-reference and docs.grok.com/developers/rest-api-reference."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mvd.ai import wire
from mvd.core.aiport import Listed, ModelError

ADDRESS = "https://api.grok.com/v1"
# Millionths of a dollar per token of the dearest text model, for a long question. Which model it
# is does not matter for what is set aside: afterwards the provider says what it cost.
INPUT, OUTPUT = 4.0, 12.0
# The limit on an answer does not count the thinking, so this is a wide guess.
THOUGHT = 48_000
# What it takes for a question that it declines before a model answered. It does not say so then.
DECLINED = 50_000
TICKS = 10_000  # in a millionth of a dollar
LEVELS = ("low", "medium", "high", "xhigh")
# Without this the thinking does not come back, and with it nothing has to be kept there.
MORE: Mapping[str, Any] = {"include": ["reasoning.encrypted_content"]}


def most(size: int, answer: int) -> int:
    return int((size / 2 + 1000) * INPUT + (answer + THOUGHT) * OUTPUT) + 1


def cost(usage: Mapping[str, Any] | None) -> int | None:
    """Millionths of a dollar by its own count, or None when it does not say."""
    ticks = wire.count(usage, "cost_in_usd_ticks")
    if ticks is None:
        return None
    return ticks // TICKS + 1 if ticks else 0


def _talks(row: Mapping[str, Any]) -> bool:
    """Not one for pictures or film, and not the one that takes no tools of others."""
    return bool(row.get("completion_text_token_price")) and "multi-agent" not in str(row.get("id"))


def models(key: str) -> list[Listed]:
    """The models that answer in text, the newest first, with the levels each says it takes."""
    found = wire.get(f"{ADDRESS}/models", key, 15.0)
    rows = found.get("data")
    by_name = {m.get("id"): m for m in rows if isinstance(m, dict)} if rows else {}
    listed = []
    for name in wire.names(found):
        row = by_name[name]
        if not _talks(row):
            continue
        about = row.get("capabilities")
        said = about.get("reasoning_effort") if isinstance(about, Mapping) else None
        levels = tuple(v for v in LEVELS if v in said) if isinstance(said, list) else ()
        listed.append(Listed(name, name, levels))
    return listed


def check(key: str, model: str) -> str:
    """Whether the provider takes this key for this model: empty, or the code why not. Free."""
    try:
        found = wire.get(f"{ADDRESS}/models", key, 5.0)
    except ModelError as exc:
        return exc.code
    rows = found.get("data")
    rows = [m for m in rows if isinstance(m, dict) and _talks(m)] if isinstance(rows, list) else []
    known = {m.get("id") for m in rows}
    for row in rows:  # "grok-x-latest" is another name of a model in the list
        others = row.get("aliases")
        known |= {a for a in others if isinstance(a, str)} if isinstance(others, list) else set()
    return "" if model in known else "model_missing"
