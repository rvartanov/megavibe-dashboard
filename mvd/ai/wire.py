"""The way to a provider that speaks the API of OpenAI (ADR 0029): one address, no redirects, no
proxy or key from the environment, limits on what comes back, and its refusals as fixed words."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator, Mapping
from typing import Any

import httpx

from mvd.ai.patience import patiently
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
    # Of GatewaySynergy: a limit of this key, or a way to pay that is off.
    "limit",
    "limit_needed",
    "paid_off",
    "price_missing",
    "quota_exceeded",  # Google: of the day
    "payment_required",
}
BUSY = {
    "rate_limit_exceeded",
    "slow_down",
    "server_is_overloaded",
    "overloaded_error",
    "side_chat_busy",  # GatewaySynergy, with Muse behind it: one question at a time
}
NO_CHAT = {"side_chat_needed", "side_chat_blocked"}  # the same: a person has to choose one there
REFUSED = {"content_policy_violation", "refusal"}  # not the key but the question
DECLINED = ("violates usage guidelines", "safety_check_type")
WRONG_KEY = re.compile(r"(incorrect|invalid) api key|api key (is )?(not valid|invalid|expired)")
BAD_KEY = {"invalid_api_key", "invalid_key", "denied"}  # also when the answer already streams
# A gateway that gave up waiting: the model may have done the work, and charged for it.
GAVE_UP = {502, 504, *range(520, 528)}
TOO_LONG = {"context_length_exceeded", "string_above_max_length", "context_too_long"}
NAME = re.compile(r"[\w.:/@+-]{1,200}")  # as the setting takes it


def code_of(status: int, error: Any) -> str:
    """The word of MVD for a refusal. ``error`` is what the provider said, never passed on."""
    said = error if isinstance(error, Mapping) else {}
    words = {str(said.get(name) or "") for name in ("code", "type")}
    # OpenRouter gives its word apart, and in a stream the status as the code.
    about = said.get("metadata")
    apart = about if isinstance(about, Mapping) else {}
    words.add(str(apart.get("error_type") or ""))
    code = said.get("code")
    status = status or (code if isinstance(code, int) else 0)
    message = str(said.get("message") or "").lower()
    # xAI says this in words only, and names the key in them.
    declined = any(part in message for part in DECLINED)
    if declined or words & REFUSED or (status == 403 and apart.keys() & {"reasons", "patterns"}):
        return "refused"
    if words & NO_CREDIT or status == 402:
        return "provider_limit"
    if words & {"unsupported_value", "unsupported_parameter"} and any(
        name in str(said.get("param")) for name in ("reasoning", "effort")
    ):
        return "level_refused"
    if "effort_needed" in words:  # GatewaySynergy: this key has a highest level
        return "level_needed"
    # Other programs say it in words only. A request without a level is never refused for this.
    # xAI and Google call a wrong key a wrong question, and xAI an empty purse a wrong key.
    if status == 400 and WRONG_KEY.search(message):
        return "key_refused"
    if said.get("status") == "FAILED_PRECONDITION" and "billing" in message:  # Google
        return "provider_limit"
    if status == 403 and "credits" in message:
        return "provider_limit"
    if status == 400 and any(name in message for name in ("effort", "thinking", "reasoning")):
        return "level_refused"
    # GatewaySynergy says only "unsupported" for a level, and names the field for anything else.
    if "unsupported" in words and not said.get("param"):
        return "level_refused"
    if words & TOO_LONG or status == 413:
        return "too_long"
    if words & {"model_not_found", "unknown_model"} or status == 404:
        return "model_missing"
    if words & NO_CHAT:
        return "no_chat"
    if status in (401, 403) or words & BAD_KEY:
        return "key_refused"
    if words & BUSY or status in (429, 503, 529):
        return "provider_busy"
    if status >= 500 or "server_error" in words:
        return "provider_down"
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


def _refusal(answer: httpx.Response, given_up: threading.Event) -> str:
    raw = bytearray()
    for chunk in answer.iter_raw():
        raw += chunk
        if len(raw) > MAX_REFUSAL or given_up.is_set():
            break
    try:
        said = json.loads(bytes(raw[:MAX_REFUSAL]))
    except (ValueError, RecursionError):
        said = {}
    if isinstance(said, list) and said:  # Google puts it in a list
        said = said[0]
    error = said.get("error") if isinstance(said, dict) else None
    # Some programs give only the words.
    return code_of(answer.status_code, {"message": error} if isinstance(error, str) else error)


def _unreachable(exc: Exception) -> ModelError:
    # Without a connection nothing was sent. Once there was one, it may have been charged.
    never = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol))
    return ModelError("provider_unreachable", free=never)


def events(
    url: str,
    key: str,
    body: Mapping[str, Any],
    given_up: threading.Event,
    more: Mapping[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    """The events of a streamed answer, as they come. ``more``: headers of this provider."""
    headers = {**(more or {}), **_headers(key)}
    try:
        with (
            _client(PATIENCE) as http,
            http.stream("POST", url, headers=headers, json=dict(body)) as answer,
        ):
            if answer.status_code != 200:
                raise ModelError(_refusal(answer, given_up), free=answer.status_code not in GAVE_UP)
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


def get(
    url: str, key: str, patience: float, more: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """What the provider answers to a question that costs nothing, within ``patience`` seconds,
    also when it sends a little at a time."""
    headers = {**(more or {}), **_headers(key)}
    return patiently(
        lambda given_up: _get(url, headers, patience, given_up), _always, seconds=patience
    )


def _always() -> bool:
    return True


def _get(
    url: str, headers: Mapping[str, str], patience: float, given_up: threading.Event
) -> dict[str, Any]:
    try:
        with _client(patience) as http, http.stream("GET", url, headers=dict(headers)) as answer:
            if answer.status_code != 200:
                raise ModelError(_refusal(answer, given_up), free=True)
            raw = bytearray()
            for chunk in answer.iter_raw():
                raw += chunk
                if len(raw) > MAX_LIST or given_up.is_set():
                    raise ModelError("provider_failed", free=True)
            found = json.loads(bytes(raw))
    except httpx.HTTPError:
        raise ModelError("provider_unreachable", free=True) from None
    except (httpx.InvalidURL, UnicodeError):
        raise ModelError("provider_unreachable", free=True) from None
    except (ValueError, RecursionError):
        raise ModelError("provider_failed", free=True) from None
    if not isinstance(found, dict):
        raise ModelError("provider_failed", free=True)
    return found


def names(found: Mapping[str, Any]) -> list[str]:
    """The models in a list in the form of OpenAI, the newest first where it says when."""
    listed = found.get("data")
    rows = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []

    def made(row: Mapping[str, Any]) -> int:
        at = row.get("created")
        return at if isinstance(at, int) else 0

    rows.sort(key=made, reverse=True)
    return [m["id"] for m in rows if isinstance(m.get("id"), str) and NAME.fullmatch(m["id"])]


def arguments(text: Any) -> Any:
    """The arguments of a call. What is no object stays text: the tool then refuses it in words
    the model can use."""
    if text in (None, ""):
        return {}
    try:
        given = json.loads(text) if isinstance(text, str) else text
    except (ValueError, RecursionError):
        return text
    return given if isinstance(given, dict) else text


def count(usage: Mapping[str, Any] | None, *path: str) -> int | None:
    """A number in the provider's count, or None when it does not say."""
    here: Any = usage
    for name in path:
        here = here.get(name) if isinstance(here, Mapping) else None
    return here if isinstance(here, int) and not isinstance(here, bool) and here >= 0 else None
