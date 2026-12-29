"""The way to a provider that speaks the API of OpenAI (ADR 0029): one address, no redirects, no
proxy or key from the environment, limits on what comes back, and its refusals as fixed words."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Mapping
from typing import Any

import httpx

from mvd.core.aiport import ModelError

PATIENCE = 60.0  # without a word from the provider
MAX_ANSWER = 8 * 1024 * 1024
MAX_LINE = 4 * 1024 * 1024
MAX_REFUSAL = 64 * 1024
MAX_LIST = 4 * 1024 * 1024
# Replaced in tests; None is the real network.
TRANSPORT: httpx.BaseTransport | None = None

NO_CREDIT = {
    "credit_balance_exhausted",
    "insufficient_quota",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
}
BUSY = {"rate_limit_exceeded", "slow_down", "server_is_overloaded", "overloaded_error"}
TOO_LONG = {"context_length_exceeded", "string_above_max_length"}


def code_of(status: int, error: Any) -> str:
    """The word of MVD for a refusal. ``error`` is what the provider said, never passed on."""
    said = error if isinstance(error, Mapping) else {}
    words = {str(said.get(name) or "") for name in ("code", "type")}
    if words & NO_CREDIT or status == 402:
        return "provider_limit"
    if words & {"unsupported_value", "unsupported_parameter"} and any(
        name in str(said.get("param")) for name in ("reasoning", "effort")
    ):
        return "level_refused"
    if words & TOO_LONG or status == 413:
        return "too_long"
    if "model_not_found" in words or status == 404:
        return "model_missing"
    if status in (401, 403):
        return "key_refused"
    if words & BUSY or status in (429, 503, 529):
        return "provider_busy"
    return "provider_failed"


def _client(patience: float) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(patience, connect=10.0),
        follow_redirects=False,
        trust_env=False,
        transport=TRANSPORT,
    )


def _headers(key: str) -> dict[str, str]:
    # Not packed: a small packed answer could unpack to far more than the limit at once.
    headers = {"Accept-Encoding": "identity"}
    return {**headers, "Authorization": f"Bearer {key}"} if key else headers


def _refusal(answer: httpx.Response) -> str:
    raw = bytearray()
    for chunk in answer.iter_raw():
        raw += chunk
        if len(raw) > MAX_REFUSAL:
            break
    try:
        said = json.loads(bytes(raw[:MAX_REFUSAL]))
    except ValueError:
        said = {}
    return code_of(answer.status_code, said.get("error") if isinstance(said, dict) else None)


def _unreachable(exc: Exception) -> ModelError:
    # Without a connection nothing was sent. Once there was one, it may have been charged.
    never = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol))
    return ModelError("provider_unreachable", free=never)


def events(
    url: str, key: str, body: Mapping[str, Any], given_up: threading.Event
) -> Iterator[dict[str, Any]]:
    """The events of a streamed answer, as they come."""
    try:
        with (
            _client(PATIENCE) as http,
            http.stream("POST", url, headers=_headers(key), json=dict(body)) as answer,
        ):
            if answer.status_code != 200:
                raise ModelError(_refusal(answer), free=True)
            if answer.headers.get("content-encoding", "identity") != "identity":
                raise ModelError("provider_failed")
            yield from _events(answer, given_up)
    except httpx.HTTPError as exc:
        raise _unreachable(exc) from None
    except (httpx.InvalidURL, UnicodeError):
        # An address that is none, or a key with characters that cannot be in a header.
        raise ModelError("provider_unreachable", free=True) from None


def _events(answer: httpx.Response, given_up: threading.Event) -> Iterator[dict[str, Any]]:
    size, rest = 0, b""
    for chunk in answer.iter_raw():
        if given_up.is_set():
            raise ModelError("provider_unreachable")
        size += len(chunk)
        rest += chunk
        if size > MAX_ANSWER or len(rest) > MAX_LINE:
            raise ModelError("provider_failed")
        *lines, rest = rest.split(b"\n")
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            try:
                event = json.loads(data)
            except ValueError:
                raise ModelError("provider_failed") from None
            if isinstance(event, dict):
                yield event


def get(url: str, key: str, patience: float) -> dict[str, Any]:
    """What the provider answers to a question that costs nothing."""
    try:
        with _client(patience) as http, http.stream("GET", url, headers=_headers(key)) as answer:
            if answer.status_code != 200:
                raise ModelError(_refusal(answer), free=True)
            raw = bytearray()
            for chunk in answer.iter_raw():
                raw += chunk
                if len(raw) > MAX_LIST:
                    raise ModelError("provider_failed", free=True)
            found = json.loads(bytes(raw))
    except httpx.HTTPError:
        raise ModelError("provider_unreachable", free=True) from None
    except (httpx.InvalidURL, UnicodeError):
        raise ModelError("provider_unreachable", free=True) from None
    except ValueError:
        raise ModelError("provider_failed", free=True) from None
    if not isinstance(found, dict):
        raise ModelError("provider_failed", free=True)
    return found


def names(found: Mapping[str, Any]) -> list[str]:
    """The models in a list in the form of OpenAI, the newest first where it says when."""
    listed = found.get("data")
    rows = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []

    def made(row: Mapping[str, Any]) -> float:
        at = row.get("created")
        return float(at) if isinstance(at, (int, float)) else 0.0

    rows.sort(key=made, reverse=True)
    return [m["id"] for m in rows if isinstance(m.get("id"), str) and 0 < len(m["id"]) <= 200]


def arguments(text: Any) -> Any:
    """The arguments of a call. What is no object stays text: the tool then refuses it in words
    the model can use."""
    if text in (None, ""):
        return {}
    try:
        given = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return text
    return given if isinstance(given, dict) else text


def count(usage: Mapping[str, Any] | None, *path: str) -> int | None:
    """A number in the provider's count, or None when it does not say."""
    here: Any = usage
    for name in path:
        here = here.get(name) if isinstance(here, Mapping) else None
    return here if isinstance(here, int) and not isinstance(here, bool) and here >= 0 else None
