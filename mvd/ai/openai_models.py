"""A model of OpenAI through its Responses API (ADR 0029): nothing is kept there (``store``), the
functions are those of MVD, and what it cost is worked out from the provider's own count."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from mvd.ai import wire
from mvd.ai.patience import patiently
from mvd.core.aiport import Answer, Listed, Message, ModelError

ADDRESS = "https://api.openai.com/v1"
MAX_TOKENS = 16_000  # thinking included
LONG = 272_000  # above this many tokens in, the whole request costs more


@dataclass(frozen=True)
class Price:
    """Millionths of a dollar per token (so: dollars per million tokens). From the provider's
    price list, checked on 29-12-2026. Writing to the cache costs a quarter more."""

    input: float
    cached: float
    output: float


ASTRA, SOL = Price(8, 0.4, 40), Price(2, 0.1, 10)
PRICES: Mapping[str, Price] = {
    "gpt-6.3-astra": ASTRA,
    "gpt-6.2-astra": ASTRA,
    "gpt-6-astra": Price(10, 1, 50),
    "gpt-6.2-sol": SOL,
    "gpt-6.1-sol": SOL,
    "gpt-6-sol": Price(2, 0.2, 10),
    "gpt-6.1-terra": Price(1, 0.05, 5),
    "gpt-6-luna": Price(0.1, 0.01, 0.5),
    "gpt-5.6-sol": Price(5, 0.5, 30),
    "gpt-5.6-terra": Price(2, 0.2, 12),
    "gpt-5.6-luna": Price(0.2, 0.02, 1.2),
    "gpt-5.5": Price(5, 0.5, 30),
    "gpt-5.5-pro": Price(30, 30, 180),
    "gpt-5.4": Price(2.5, 0.25, 15),
    "gpt-5.4-pro": Price(30, 30, 180),
    "gpt-5.4-mini": Price(0.75, 0.075, 4.5),
    "gpt-5.4-nano": Price(0.2, 0.02, 1.25),
    "gpt-5.2": Price(1.75, 0.175, 14),
    "gpt-5.2-pro": Price(21, 21, 168),
    "gpt-5.1": Price(1.25, 0.125, 10),
    "gpt-4.1": Price(2, 0.5, 8),
    "gpt-4.1-mini": Price(0.4, 0.1, 1.6),
    "gpt-4o": Price(2.5, 1.25, 10),
    "gpt-4o-mini": Price(0.15, 0.075, 0.6),
    "gpt-6.2-cyber": Price(40, 2, 200),
    # No longer in the list: what they cost last.
    "gpt-4.5-preview": Price(75, 37.5, 150),
    "o1-pro": Price(150, 150, 600),
}
# A model without a price here counts as the dearest of today's list, so rather too much.
OTHER = Price(40, 40, 200)
_DATED = re.compile(r"-20\d\d-\d\d-\d\d$")  # one version of a model costs what the model does


def _price(model: str) -> Price:
    return PRICES.get(_DATED.sub("", model), OTHER)


def most(model: str, size: int) -> int:
    """The most a request of this size can cost, in millionths of a dollar: a token is taken as
    two bytes, everything is written to the cache and the answer is as long as it may be."""
    price, tokens = _price(model), size / 2 + 1000
    more, longer = (2.0, 1.5) if tokens > LONG else (1.0, 1.0)
    return int(tokens * price.input * 1.25 * more + MAX_TOKENS * price.output * longer) + 1


def _cost(usage: Mapping[str, Any] | None, model: str) -> tuple[int | None, int, int]:
    """``(millionths of a dollar, tokens in, tokens out)``; None when it does not say."""
    tokens_in = wire.count(usage, "input_tokens")
    tokens_out = wire.count(usage, "output_tokens")
    if tokens_in is None or tokens_out is None:
        return None, tokens_in or 0, tokens_out or 0
    read = min(wire.count(usage, "input_tokens_details", "cached_tokens") or 0, tokens_in)
    written = wire.count(usage, "input_tokens_details", "cache_write_tokens") or 0
    written = min(written, tokens_in - read)
    price = _price(model)
    more, longer = (2.0, 1.5) if tokens_in > LONG else (1.0, 1.0)
    total = (
        (tokens_in - read - written) * price.input
        + written * price.input * 1.25
        + read * price.cached
    ) * more + tokens_out * price.output * longer
    return int(total) + 1, tokens_in, tokens_out


def _items(messages: Sequence[Message], by: str) -> Iterable[dict[str, Any]]:
    """The conversation as the items of this API. What this model said goes back as it gave it."""
    for message in messages:
        own = message.get("own")
        if own and own["by"] == by:
            yield from own["content"]
            continue
        said = message["content"]
        blocks = [{"type": "text", "text": said}] if isinstance(said, str) else said
        for block in blocks:
            if block["type"] == "text":
                yield {"role": message["role"], "content": block["text"]}
            elif block["type"] == "tool_use":
                yield {
                    "type": "function_call",
                    "call_id": block["id"],
                    "name": block["name"],
                    "arguments": json.dumps(block["input"], ensure_ascii=False),
                }
            elif block["type"] == "tool_result":
                yield {
                    "type": "function_call_output",
                    "call_id": block["tool_use_id"],
                    "output": block["content"],
                }


def ask(
    key: str,
    model: str,
    *,
    by: str,
    level: str,
    system: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    messages: Sequence[Message],
    last: bool,
    may_go_on: Callable[[], bool],
    address: str = ADDRESS,
    extra: Mapping[str, Any] | None = None,
    cost: Callable[[Mapping[str, Any] | None], int | None] | None = None,
) -> Answer:
    """One answer of the model; see :meth:`mvd.core.aiport.AiPort.ask`. ``address``, ``extra`` (more
    fields) and ``cost`` (from its usage) are for another provider that speaks this API."""
    request: dict[str, Any] = {
        "model": model,
        "store": False,
        "service_tier": "default",  # the one the prices here are of
        "stream": True,
        "max_output_tokens": MAX_TOKENS,
        "instructions": "\n\n".join(part["text"] for part in system),
        "input": list(_items(messages, by)),
    }
    if tools:
        request["tools"] = [
            {
                "type": "function",
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
                # Else the provider makes the fields that may be left out required.
                "strict": False,
            }
            for tool in tools
        ]
        request["tool_choice"] = "none" if last else "auto"
    if level:
        request["reasoning"] = {"effort": level}
    request.update(extra or {})

    def its(given_up: threading.Event) -> Answer:
        response, whole = _request(address, key, request, given_up)
        answer = _answer(response, model, by, whole=whole)
        return answer if cost is None else replace(answer, cost=cost(response.get("usage")))

    return patiently(its, may_go_on)


def _request(
    address: str, key: str, request: Mapping[str, Any], given_up: threading.Event
) -> tuple[Mapping[str, Any], bool]:
    """What came at the end, and whether that was the whole answer."""
    for event in wire.events(f"{address}/responses", key, request, given_up):
        kind = event.get("type")
        if kind == "error":
            raise ModelError(wire.code_of(0, event.get("error") or event))
        if kind not in ("response.completed", "response.incomplete", "response.failed"):
            continue
        response = event.get("response")
        if not isinstance(response, dict):
            break
        if kind == "response.failed":
            raise ModelError(wire.code_of(0, response.get("error")))
        return response, kind == "response.completed"
    raise ModelError("provider_failed")  # it ended without an end


def _answer(response: Mapping[str, Any], model: str, by: str, *, whole: bool) -> Answer:
    output = [item for item in response.get("output") or [] if isinstance(item, dict)]
    texts, calls, refused = [], [], False
    for item in output:
        if item.get("type") == "function_call":
            given = wire.arguments(item.get("arguments"))
            calls.append((str(item.get("call_id")), str(item.get("name")), given))
        elif item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    texts.append(str(part.get("text") or ""))
                refused = refused or part.get("type") == "refusal"
    why = (response.get("incomplete_details") or {}).get("reason")
    if refused or why == "content_filter":
        stop = "refusal"
    elif not whole:
        stop = "max_tokens"
        calls = []  # one of them can be cut off
    else:
        stop = "tool_use" if calls else "end_turn"
    cost, tokens_in, tokens_out = _cost(response.get("usage"), model)
    text = "\n\n".join(texts).strip()
    return Answer(stop, output, text, tuple(calls), cost, tokens_in, tokens_out, by)


def models(key: str) -> list[Listed]:
    """The models this key can use, the newest first. The provider does not say which of them
    talk, nor how much each can be told to think."""
    return [Listed(name, name) for name in wire.names(wire.get(f"{ADDRESS}/models", key, 15.0))]


def check(key: str, model: str) -> str:
    """Whether the provider takes this key for this model: empty, or the code why not. Free."""
    try:
        found = wire.names(wire.get(f"{ADDRESS}/models", key, 5.0))
    except ModelError as exc:
        return exc.code
    return "" if model in found else "model_missing"
