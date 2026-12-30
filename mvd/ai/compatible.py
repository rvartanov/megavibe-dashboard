"""A model at an address of the maintainer's own that speaks the older API of OpenAI, chat
completions, as Ollama and many other programs do (ADR 0029)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from mvd.ai import openrouter, wire
from mvd.ai.patience import patiently
from mvd.core.aiport import Answer, Listed, Message, ModelError

MAX_TOKENS = 16_000
MAX_CALLS = 64
# The ways an answer ends well. Any other word means that something went wrong halfway.
WHOLE = {"stop", "tool_calls", "function_call"}


def most(price: tuple[float, float], size: int) -> int:
    """The most a request of this size can cost, in millionths of a dollar. ``price``: dollars per
    million tokens in and out, as the maintainer filled in."""
    return int((size / 2 + 1000) * price[0] + MAX_TOKENS * price[1])


def _items(
    messages: Sequence[Message], by: str, unsigned: Mapping[str, Any] | None = None
) -> Iterable[dict[str, Any]]:
    for message in messages:
        said = message["content"]
        blocks = [{"type": "text", "text": said}] if isinstance(said, str) else said
        texts = [block["text"] for block in blocks if block["type"] == "text"]
        calls = [
            {
                "id": block["id"],
                "type": "function",
                "function": {
                    "name": block["name"],
                    "arguments": json.dumps(block["input"], ensure_ascii=False),
                },
            }
            for block in blocks
            if block["type"] == "tool_use"
        ]
        for block in blocks:
            if block["type"] == "tool_result":
                yield {
                    "role": "tool",
                    "tool_call_id": block["tool_use_id"],
                    "content": block["content"],
                }
        if texts or calls:
            item: dict[str, Any] = {"role": message["role"], "content": "\n\n".join(texts)}
            own = message.get("own")
            if by and own and own["by"] == by:
                if thoughts := own["content"]["reasoning_details"]:
                    item["reasoning_details"] = thoughts
                for call in calls:
                    if signed := own["content"]["signed"].get(call["id"]):
                        call["extra_content"] = signed
            elif calls and unsigned:
                calls[0]["extra_content"] = unsigned
            yield {**item, "tool_calls": calls} if calls else item


def ask(
    address: str,
    key: str,
    model: str,
    *,
    level: str,
    price: tuple[float, float] | None,
    system: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    messages: Sequence[Message],
    last: bool,
    may_go_on: Callable[[], bool],
    by: str = "",
    more: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
    cost: Callable[[Any, Any], int | None] | None = None,
    unsigned: Mapping[str, Any] | None = None,
) -> Answer:
    """One answer of the model; see :meth:`mvd.core.aiport.AiPort.ask`. ``more`` and ``extra``:
    headers and fields of this provider only. ``cost``: instead of ``price``, for a provider that
    says it in its usage or its bill. ``unsigned``: goes with a call that another model asked."""
    first = {"role": "system", "content": "\n\n".join(part["text"] for part in system)}
    request: dict[str, Any] = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": MAX_TOKENS,
        "messages": [first, *_items(messages, by, unsigned)],
    }
    # Not every program knows ``tool_choice``, so without tools is the way to say: no tool now.
    if tools and not last:
        request["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["input_schema"],
                },
            }
            for tool in tools
        ]
    if level:
        request["reasoning_effort"] = level
    request.update(extra or {})
    return patiently(
        lambda given_up: _request(address, key, price, request, given_up, by, more, cost), may_go_on
    )


def _request(
    address: str,
    key: str,
    price: tuple[float, float] | None,
    request: Mapping[str, Any],
    given_up: threading.Event,
    by: str,
    more: Mapping[str, str] | None,
    counted: Callable[[Any, Any], int | None] | None,
) -> Answer:
    text, refused, finish = "", False, ""
    calls: list[dict[str, Any]] = []
    places: dict[int, dict[str, Any]] = {}  # the call each place in the answer is about now
    usage: Mapping[str, Any] | None = None
    bill: Any = None
    thoughts: list[Any] = []
    for event in wire.events(f"{address}/chat/completions", key, request, given_up, more):
        if event.get("error"):
            raise ModelError(wire.code_of(0, event["error"]))
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        bill = event.get("gs", bill)
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        # Google can say why behind it: "content_filter: RECITATION".
        finish = str(choices[0].get("finish_reason") or finish).partition(":")[0]
        delta = choices[0].get("delta") or {}
        text += str(delta.get("content") or "")
        refused = refused or bool(delta.get("refusal"))
        thoughts += delta.get("reasoning_details") or []
        for at, part in enumerate(delta.get("tool_calls") or []):
            place = part.get("index")
            _add(calls, places, place if isinstance(place, int) else at, part)
    if finish not in {*WHOLE, "length", "content_filter"}:
        raise ModelError("provider_failed")  # it broke off
    asked = tuple(
        (call["id"] or f"call_{place}", call["name"], wire.arguments(call["arguments"]))
        for place, call in enumerate(calls)
    )
    # Google signs a call, and wants that back with what the tool gave.
    signed = {
        made[0]: call["signed"] for made, call in zip(asked, calls, strict=True) if call["signed"]
    }
    if refused or finish == "content_filter":
        stop = "refusal"
    elif finish == "length":
        stop, asked = "max_tokens", ()  # one of them can be cut off
    else:
        # Some programs say "stop" with a call as well.
        stop = "tool_use" if asked else "end_turn"
    tokens_in = wire.count(usage, "prompt_tokens")
    tokens_out = wire.count(usage, "completion_tokens")
    cost: int | None
    if price is None:
        cost = counted(usage, bill) if counted else None
    elif price == (0, 0):
        cost = 0
    elif tokens_in is None or tokens_out is None:
        cost = None
    else:
        cost = int(tokens_in * price[0] + tokens_out * price[1]) + 1
    counts = (cost, tokens_in or 0, tokens_out or 0)
    if not thoughts and not (by and signed):  # then the blocks are all there is, for any model
        return Answer(stop, None, text.strip(), asked, *counts)
    # With the rest of the answer, so that its size is that of what goes back.
    own = {
        "reasoning_details": openrouter.join(thoughts),
        "signed": signed,
        "text": text,
        "calls": asked,
    }
    return Answer(stop, own, text.strip(), asked, *counts, by)


def _add(
    calls: list[dict[str, Any]],
    places: dict[int, dict[str, Any]],
    place: int,
    part: Mapping[str, Any],
) -> None:
    """A piece of a call: the name comes first, the arguments in parts. Not every program numbers
    its calls, so another id or name at the same place begins another call."""
    function = part.get("function") or {}
    this, name = str(part.get("id") or ""), str(function.get("name") or "")
    call = places.get(place)
    other = this and this != (call or {}).get("id")
    if call is not None and name and not call["name"] and not other:
        call["name"] = name  # some give the id first
    elif call is None or (name and (other or name != call["name"])):
        if len(calls) >= MAX_CALLS:
            raise ModelError("provider_failed")
        call = places[place] = {"id": this, "name": name, "arguments": "", "signed": None}
        calls.append(call)
    if isinstance(part.get("extra_content"), dict):
        call["signed"] = part["extra_content"]
    given = function.get("arguments")
    call["arguments"] += given if isinstance(given, str) else json.dumps(given) if given else ""


def models(address: str, key: str) -> list[Listed]:
    return [Listed(name, name) for name in wire.names(wire.get(f"{address}/models", key, 15.0))]


def check(address: str, key: str, model: str) -> str:
    """Whether there is an answer at the address, and the model with it. Free."""
    try:
        found = wire.names(wire.get(f"{address}/models", key, 5.0))
    except ModelError as exc:
        # Not every program has a list: then only a question can tell.
        return "" if exc.code == "model_missing" else exc.code
    return "" if not found or model in found else "model_missing"
