"""One request to a model of Anthropic (ADR 0023 and 0029), through the provider's own
SDK: to an address fixed in the code, with no proxy or key taken from the environment, never with
the conversation in the server's log, and with what it cost worked out from the provider's count."""

from __future__ import annotations

import contextlib
import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2

from mvd.ai.patience import patiently
from mvd.ai.wire import GAVE_UP
from mvd.core.aiport import Answer, Listed, ModelError, as_given

# At DEBUG these write the whole request, so the conversation, to the log.
for _name in ("anthropic", "httpx2"):
    logging.getLogger(_name).setLevel(logging.INFO)

ADDRESS = "https://api.anthropic.com"
OPUS = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"
# When the provider's safety check declines a request, the provider itself runs it on another
# of its models; which one depends on why.
BETAS = ("server-side-fallback-2026-07-01",)
MAX_TOKENS = 16_000
SECONDS = 300.0  # for one request, start to end
PATIENCE = 60.0  # without a word from the provider
CHECK_PATIENCE = 5.0  # the server may have to stop meanwhile
LIST_PATIENCE = 15.0
LOOK_AGAIN = 1.0  # how often is looked whether a running request must stop

# Replaced in tests; None is the real network.
TRANSPORT: httpx2.BaseTransport | None = None


@dataclass(frozen=True)
class Price:
    """Millionths of a dollar per token (so: dollars per million tokens). From the provider's
    price list, checked on 29-12-2026."""

    input: float
    output: float
    cache_write: float
    cache_read: float


PRICES: Mapping[str, Price] = {
    "claude-fable-5-2": Price(8, 40, 10, 0.2),
    "claude-fable-5-1": Price(10, 50, 12.5, 0.25),
    "claude-fable-5": Price(10, 50, 12.5, 1),
    OPUS: Price(4, 20, 5, 0.2),
    "claude-opus-5-5": Price(4, 20, 5, 0.2),
    "claude-opus-5": Price(5, 25, 6.25, 0.5),
    SONNET: Price(2, 10, 2.5, 0.1),
    "claude-sonnet-5-5": Price(2, 10, 2.5, 0.1),
    "claude-sonnet-5": Price(2, 10, 2.5, 0.2),
    # Its price for a long request; a short one costs a fifth of it.
    "claude-haiku-5-5": Price(0.5, 2.5, 0.625, 0.05),
}
# A model without a price here (a fallback): the highest price the provider asks for one.
OTHER = Price(10, 50, 12.5, 1)


def most(model: str, size: int) -> int:
    """The most a request of this size can cost, in millionths of a dollar: a token is taken as
    two bytes, everything is written to the cache, the answer is as long as it may be, and
    a second model does it all again."""
    tokens = size / 2 + 1000
    return int(
        sum(
            tokens * price.cache_write + MAX_TOKENS * price.output
            for price in (PRICES.get(model, OTHER), OTHER)
        )
    )


def _cost(usage: Any, model: str) -> tuple[int, int, int]:
    """``(millionths of a dollar, tokens in, tokens out)`` over every attempt of a request."""
    total, tokens_in, tokens_out = 0.0, 0, 0
    for part in getattr(usage, "iterations", None) or [usage]:
        price = PRICES.get(str(getattr(part, "model", None) or model), OTHER)
        written = int(part.cache_creation_input_tokens or 0)
        read = int(part.cache_read_input_tokens or 0)
        total += (
            part.input_tokens * price.input
            + written * price.cache_write
            + read * price.cache_read
            + part.output_tokens * price.output
        )
        tokens_in += int(part.input_tokens) + written + read
        tokens_out += int(part.output_tokens)
    return int(total) + 1, tokens_in, tokens_out


SPENT = "enforced_spend_limit_reached"  # the most the provider lets this account use a month
# Without a code of their own these are a 400 with only words: no credit, or a limit set there.
_NO_ROOM = re.compile(r"credit balance|usage limits?\b|spend(ing)? limit", re.IGNORECASE)


def _code(exc: anthropic.APIStatusError) -> str:
    """By the kind of error too: once an answer streams, the status stays 200."""
    status, kind, words = exc.status_code, exc.type, str(exc.message)
    if status == 400 and "effort" in words:
        return "level_refused"
    if status in (401, 403) or kind in ("authentication_error", "permission_error"):
        return "key_refused"
    if status == 404 or kind == "not_found_error":
        return "model_missing"
    if status == 402 or kind == "billing_error" or exc.error_code == SPENT:
        return "provider_limit"
    if status in (429, 529) or kind in ("rate_limit_error", "overloaded_error"):
        return "provider_busy"
    if status >= 500 or kind in ("api_error", "timeout_error"):
        return "provider_down"
    if _NO_ROOM.search(words):
        return "provider_limit"
    return "provider_failed"


def ask(
    key: str,
    model: str,
    *,
    by: str = "",
    level: str = "medium",
    system: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    messages: Sequence[Mapping[str, Any]],
    last: bool,
    may_go_on: Callable[[], bool],
) -> Answer:
    """One answer of the model. ``last``: it may not ask for another tool. ``may_go_on`` is asked
    every second, also while the provider is silent; at a no nobody waits for the answer any more
    (:class:`Stopped`). The request runs in a thread of its own that only does the network."""
    request: dict[str, Any] = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "betas": list(BETAS),
        "fallbacks": "default",
        "cache_control": {"type": "ephemeral"},
        "system": list(system),
        "tools": list(tools),
        "tool_choice": {"type": "none"} if last else {"type": "auto"},
        "messages": as_given(messages, by),
    }
    if level:  # else as much as the model does by itself
        request["output_config"] = {"effort": level}
    return patiently(
        lambda given_up: _request(key, request, by, given_up),
        may_go_on,
        seconds=SECONDS,
        look_again=LOOK_AGAIN,
    )


def check(key: str, model: str) -> str:
    """Whether the provider takes this key for this model: empty, or the code why not. Free."""
    try:
        with _client(key, httpx2.Timeout(CHECK_PATIENCE)) as client:
            client.models.retrieve(model)
    except anthropic.NotFoundError:
        return "model_missing"
    except anthropic.APIStatusError as exc:
        return _code(exc)
    except (anthropic.AnthropicError, httpx2.HTTPError):
        return "provider_unreachable"
    except (ValueError, TypeError):
        return "key_refused"  # it cannot even be in a header
    return ""


def models(key: str) -> list[Listed]:
    """The models of the provider now, with how much each can be told to think."""
    try:
        with _client(key, httpx2.Timeout(LIST_PATIENCE)) as client:
            found = list(client.models.list(limit=100))
    except anthropic.APIStatusError as exc:
        raise ModelError(_code(exc), free=True) from None
    except (anthropic.AnthropicError, httpx2.HTTPError):
        raise ModelError("provider_unreachable", free=True) from None
    except (ValueError, TypeError):
        raise ModelError("key_refused", free=True) from None
    return [Listed(m.id, m.display_name or m.id, _levels(m)) for m in found]


def _levels(model: Any) -> tuple[str, ...]:
    effort = getattr(getattr(model, "capabilities", None), "effort", None)
    return tuple(
        level
        for level in ("low", "medium", "high", "xhigh", "max")
        if getattr(getattr(effort, level, None), "supported", False)
    )


@contextlib.contextmanager
def _client(key: str, timeout: httpx2.Timeout) -> Iterator[anthropic.Anthropic]:
    def own_key(sent: httpx2.Request) -> None:
        # The SDK adds headers from the environment, also one with another key.
        sent.headers.pop("x-api-key", None)
        sent.headers["authorization"] = f"Bearer {key}"

    with (
        httpx2.Client(
            trust_env=False,
            follow_redirects=False,
            transport=TRANSPORT,
            timeout=timeout,
            event_hooks={"request": [own_key]},
        ) as http,
        anthropic.Anthropic(
            api_key=key,
            base_url=ADDRESS,
            http_client=http,
            # A second try could be charged as well, and only one is set aside.
            max_retries=0,
            timeout=timeout,
            open_telemetry=False,
        ) as client,
    ):
        yield client


def _request(key: str, request: Mapping[str, Any], by: str, given_up: threading.Event) -> Answer:
    begun = False
    try:
        with (
            _client(key, httpx2.Timeout(PATIENCE, connect=10.0)) as client,
            client.beta.messages.stream(**request) as stream,
        ):
            for _ in stream:
                begun = True
                if given_up.is_set():
                    raise ModelError("provider_unreachable")
            said = stream.get_final_message()
    except anthropic.APIStatusError as exc:
        # After a time-out the model can have worked, and that can be charged.
        late = exc.status_code in GAVE_UP or exc.type == "timeout_error"
        raise ModelError(_code(exc), free=not begun and not late) from None
    except (anthropic.AnthropicError, httpx2.HTTPError) as exc:
        # Without a connection nothing was sent. Once there was one, it may have been charged.
        never = (httpx2.ConnectError, httpx2.ConnectTimeout)
        unsent = isinstance(exc, never) or isinstance(exc.__cause__, never)
        raise ModelError("provider_unreachable", free=unsent) from None
    except (ValueError, TypeError):
        # An answer that cannot be read, or a key that cannot be in a header.
        raise ModelError("provider_failed") from None
    cost, tokens_in, tokens_out = _cost(said.usage, said.model)
    return Answer(
        str(said.stop_reason),
        said.content,
        "\n\n".join(b.text for b in said.content if b.type == "text").strip(),
        tuple((b.id, b.name, b.input) for b in said.content if b.type == "tool_use"),
        cost,
        tokens_in,
        tokens_out,
        by,
    )
