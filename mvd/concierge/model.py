"""One request to the model that answers as the Concierge (ADR 0023), through the provider's own
SDK: to an address fixed in the code, with no proxy or key taken from the environment, never with
the conversation in the server's log, and with what it cost worked out from the provider's count."""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2

# At DEBUG these write the whole request, so the conversation, to the log.
for _name in ("anthropic", "httpx2"):
    logging.getLogger(_name).setLevel(logging.INFO)

ADDRESS = "https://api.anthropic.com"
OPUS = "claude-opus-5-6"
SONNET = "claude-sonnet-5-6"
MODELS = (OPUS, SONNET)
# When the provider's safety check declines a request, the provider itself runs it on another
# of its models; which one depends on why.
BETAS = ("server-side-fallback-2026-07-01",)
MAX_TOKENS = 16_000
SECONDS = 300.0  # for one request, start to end
PATIENCE = 60.0  # without a word from the provider
CHECK_PATIENCE = 5.0  # the server may have to stop meanwhile
LOOK_AGAIN = 1.0  # how often is looked whether a running request must stop

# Replaced in tests; None is the real network.
TRANSPORT: httpx2.BaseTransport | None = None


@dataclass(frozen=True)
class Price:
    """Millionths of a dollar per token (so: dollars per million tokens). From the provider's
    price list, checked on 22-12-2026."""

    input: float
    output: float
    cache_write: float
    cache_read: float


PRICES: Mapping[str, Price] = {
    OPUS: Price(4, 20, 5, 0.2),
    SONNET: Price(2, 10, 2.5, 0.1),
}
# A model without a price here (a fallback): the highest price the provider asks for one.
OTHER = Price(10, 50, 12.5, 1)


class ModelError(Exception):
    """The provider gave no answer; ``code`` says why, never with its words or the key.
    ``free``: the provider refused it, or it never got there, so nothing is charged."""

    def __init__(self, code: str, *, free: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.free = free


class Stopped(Exception):
    """The request was broken off because it may not go on. What it cost is not known."""


@dataclass(frozen=True)
class Answer:
    stop_reason: str
    # What the model said and asked, to send back unchanged with the next request.
    content: Any
    text: str
    calls: tuple[tuple[str, str, Any], ...]  # (id, tool, arguments)
    cost: int  # in millionths of a dollar
    input_tokens: int
    output_tokens: int


def size(*parts: Any) -> int:
    """How large the parts of a request are, in bytes: text in any script counts for enough."""
    return sum(len(json.dumps(p, ensure_ascii=False, default=str).encode()) for p in parts)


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


def _code(exc: anthropic.APIStatusError) -> str:
    if exc.status_code in (401, 403):
        return "key_refused"
    if exc.status_code in (402, 429, 529):
        return "provider_limit"
    return "provider_failed"


def ask(
    key: str,
    model: str,
    *,
    system: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    messages: Sequence[Mapping[str, Any]],
    last: bool,
    may_go_on: Callable[[], bool],
) -> Answer:
    """One answer of the model. ``last``: it may not ask for another tool. ``may_go_on`` is asked
    every second, also while the provider is silent; at a no nobody waits for the answer any more
    (:class:`Stopped`). The request runs in a thread of its own that only does the network."""
    request = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "betas": list(BETAS),
        "fallbacks": "default",
        "output_config": {"effort": "medium"},
        "cache_control": {"type": "ephemeral"},
        "system": list(system),
        "tools": list(tools),
        "tool_choice": {"type": "none"} if last else {"type": "auto"},
        "messages": list(messages),
    }
    done: queue.Queue[Answer | ModelError] = queue.Queue(1)
    given_up = threading.Event()

    def run() -> None:
        try:
            done.put(_request(key, request, given_up))
        except ModelError as exc:
            done.put(exc)
        except Exception:  # noqa: BLE001 (its text could hold the conversation)
            done.put(ModelError("provider_failed"))

    end = time.monotonic() + SECONDS
    threading.Thread(target=run, name="concierge-model", daemon=True).start()
    try:
        while True:
            try:
                got = done.get(timeout=LOOK_AGAIN)
            except queue.Empty:
                if time.monotonic() > end:
                    raise ModelError("provider_unreachable") from None
                if not may_go_on():
                    raise Stopped from None
                continue
            if isinstance(got, ModelError):
                raise got
            return got
    finally:
        given_up.set()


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


def _request(key: str, request: Mapping[str, Any], given_up: threading.Event) -> Answer:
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
        raise ModelError(_code(exc), free=not begun) from None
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
    )
