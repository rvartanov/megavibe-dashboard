"""What is different about OpenRouter, one address in front of many providers (ADR 0029). It speaks
chat completions, has the price and the levels of each model in its list, and says itself what an
answer cost. Read on 29-12-2026: openrouter.ai/docs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mvd.ai import openai_models, wire
from mvd.core.aiport import Listed, ModelError

ADDRESS = "https://openrouter.ai/api/v1"
LEVELS = ("low", "medium", "high", "xhigh", "max")
FREE = ":free"
# Text of a thought comes in parts, that together are one.
_TEXTS = {"text", "summary", "data"}


def most(model: str, size: int) -> int:
    """The most a request can cost: :func:`more` lets no dearer provider answer."""
    return 0 if model.endswith(FREE) else openai_models.most("", size)


def more(model: str, level: str) -> dict[str, Any]:
    """What goes along with a question: only to providers that do not keep what it says to learn
    from it, and that ask no more than was set aside."""
    dearest = openai_models.OTHER
    price = (0, 0) if model.endswith(FREE) else (dearest.input, dearest.output)
    asked: dict[str, Any] = {
        "provider": {
            "data_collection": "deny",
            "max_price": {"prompt": price[0], "completion": price[1], "request": 0},
        }
    }
    return {**asked, "reasoning": {"effort": level}} if level else asked


def cost(usage: Any) -> int | None:
    """Millionths of a dollar by its own count, or None when it does not say."""
    if not isinstance(usage, Mapping):
        return None
    amounts = [usage.get("cost")]
    if usage.get("is_byok"):  # the provider sends a bill of its own
        details = usage.get("cost_details")
        amounts.append(
            details.get("upstream_inference_cost") if isinstance(details, Mapping) else None
        )
    total = 0.0
    for amount in amounts:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            return None
        if not 0 <= amount < 1e6:
            return None
        total += amount
    return int(total * 1_000_000) + 1 if total else 0


def join(thoughts: Sequence[Any]) -> list[dict[str, Any]]:
    """The parts of the thoughts as one list. A model wants them back with the results of its
    tools."""
    joined: list[dict[str, Any]] = []
    for part in thoughts:
        if not isinstance(part, dict):
            continue
        before = joined[-1] if joined else {}
        same = before and all(before.get(k) == part.get(k) for k in ("type", "index"))
        if not same or part.get("index") is None:
            joined.append(dict(part))
            continue
        for key, value in part.items():
            if key in _TEXTS and isinstance(value, str) and isinstance(before.get(key), str):
                before[key] += value
            elif value is not None:
                before[key] = value
    return joined


def _rows(key: str, patience: float) -> dict[str, Any]:
    return wire.get(f"{ADDRESS}/models?supported_parameters=tools", key, patience)


def models(key: str) -> list[Listed]:
    found = _rows(key, 15.0)
    listed = found.get("data")
    rows = {
        row["id"]: row
        for row in (listed if isinstance(listed, list) else [])
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    return [
        Listed(name, str(rows[name].get("name") or name)[:200], _levels(rows[name]))
        for name in wire.names(found)
        # One without a price of its own picks another model for each question.
        if _price(rows[name]) != "-1"
    ]


def _price(row: Mapping[str, Any]) -> str:
    prices = row.get("pricing")
    return str(prices.get("prompt")) if isinstance(prices, Mapping) else ""


def _levels(row: Mapping[str, Any]) -> tuple[str, ...]:
    thinks = row.get("reasoning")
    known = thinks.get("supported_efforts") if isinstance(thinks, Mapping) else None
    return tuple(level for level in LEVELS if isinstance(known, list) and level in known)


def check(key: str, model: str) -> str:
    """Whether the key and the model are good, as a code. Free. The list asks for no key."""
    try:
        wire.get(f"{ADDRESS}/key", key, 5.0)
        found = wire.names(_rows(key, 10.0))
    except ModelError as exc:
        return exc.code
    return "" if model in found else "model_missing"
