"""Monitor types `usage` and `usage_push`: how much of an AI service is used up, seen before
the work stops.

`usage` asks a provider that officially reports it, with the key of Settings, AI services:

- ``openrouter``: the budget that blocks this key first (``GET /api/v1/key``);
- ``elevenlabs``: the characters of this period (``GET /v1/user/subscription``);
- ``deepseek``: the balance left (``GET /user/balance``); it has no limit to count towards.

A provider that does not report what is left is not guessed at and no page is scraped: there
an agent or script reports with `usage_push`, giving the metrics ``used`` and ``limit`` and,
when known, the fact ``resets_at``. The threshold is MVD's in both cases.

Settings: provider (`usage`, required), warn_percent (80), minimum (`usage` with ``deepseek``:
warn below this balance, 5), timeout_seconds (`usage`, 15).
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import httpx

from mvd.monitoring.model import MAX_TEXT, Observation, Status, worst
from mvd.monitoring.monitors.common import Field, result, setting_int, timeout, timeout_field
from mvd.monitoring.registry import Check

TYPE = "usage"
PUSH_TYPE = "usage_push"
MIN_INTERVAL = 300
MAX_ANSWER = 256 * 1024

# Tests put a stand-in for the providers here; None is the real ones.
TRANSPORT: httpx.BaseTransport | None = None


@dataclass(frozen=True)
class Usage:
    """What a provider says. ``limit`` None: it named no limit."""

    unit: str
    used: float | None = None
    limit: float | None = None
    left: float | None = None
    resets_at: datetime | None = None
    blocked: bool = False
    # Past the limit the service goes on, at a price.
    goes_on: bool = False


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise TypeError("not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("not a number")
    return number


def _maybe(value: object) -> float | None:
    return None if value is None else _number(value)


def _openrouter(body: Any) -> Usage:
    data = body["data"]
    budget = data.get("effective_budget")
    if isinstance(budget, dict):
        limit, left = _number(budget["limit_usd"]), _number(budget["remaining_usd"])
        resets = budget.get("resets_at")
        at = datetime.fromisoformat(resets) if resets else None
    else:
        limit_, left_ = _maybe(data["limit"]), _maybe(data["limit_remaining"])
        if limit_ is None or left_ is None:
            return Usage("USD", used=_number(data["usage"]))
        limit, left, at = limit_, left_, None
    return Usage("USD", limit - left, limit, left, at, blocked=left <= 0)


def _elevenlabs(body: Any) -> Usage:
    used, limit = _number(body["character_count"]), _number(body["character_limit"])
    resets = _maybe(body.get("next_character_count_reset_unix"))
    at = None if resets is None else datetime.fromtimestamp(resets, UTC)
    # Usage-based billing: allowed on this plan, and not capped at nothing.
    extra = body.get("max_credit_limit_extension")
    goes_on = body.get("can_extend_character_limit") is True and extra not in (None, 0)
    blocked = used >= limit and not goes_on
    return Usage("characters", used, limit, limit - used, at, blocked, goes_on)


def _deepseek(body: Any) -> Usage:
    # One account holds one currency in use; the other, if named, is empty.
    most = max(body["balance_infos"], key=lambda b: _number(b["total_balance"]))
    return Usage(
        str(most["currency"])[:8],
        left=_number(most["total_balance"]),
        blocked=body["is_available"] is not True,
    )


@dataclass(frozen=True)
class Provider:
    name: str
    url: str
    header: Callable[[str], dict[str, str]]
    read: Callable[[Any], Usage]


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


PROVIDERS: dict[str, Provider] = {
    "openrouter": Provider("OpenRouter", "https://openrouter.ai/api/v1/key", _bearer, _openrouter),
    "elevenlabs": Provider(
        "ElevenLabs",
        "https://api.elevenlabs.io/v1/user/subscription",
        lambda key: {"xi-api-key": key},
        _elevenlabs,
    ),
    "deepseek": Provider("DeepSeek", "https://api.deepseek.com/user/balance", _bearer, _deepseek),
}

# Which of the two thresholds counts depends on the provider, so neither is filled in.
FIELDS = (
    Field("provider", "text", required=True, choices=tuple(PROVIDERS)),
    Field("warn_percent", "int", minimum=1, maximum=100),
    Field("minimum", "number", minimum=0, maximum=1_000_000),
    timeout_field(15.0),
)
PUSH_FIELDS = (Field("warn_percent", "int", default=80, minimum=1, maximum=100),)

# The key for a provider, or None when there is none.
KeyOf = Callable[[str], str | None]


def _percent(check: Check) -> int:
    percent = setting_int(check, "warn_percent", 80)
    if not 1 <= percent <= 100:
        raise ValueError(f"check {check.id}: warn_percent must be 1 to 100")
    return percent


def _minimum(check: Check) -> float:
    value = check.settings.get("minimum", 5)
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < math.inf:
        raise ValueError(f"check {check.id}: minimum must be a number of 0 or more")
    return float(value)


def _only(check: Check, known: set[str]) -> None:
    unknown = sorted(set(check.settings) - known)
    if unknown:
        raise ValueError(f"check {check.id}: unknown setting {unknown[0]!r}")


def validate(check: Check) -> None:
    provider = check.settings.get("provider")
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError(f"check {check.id}: provider must be one of {', '.join(PROVIDERS)}")
    amount = "minimum" if provider == "deepseek" else "warn_percent"
    _only(check, {"provider", amount, "timeout_seconds"})
    _percent(check)
    _minimum(check)
    if check.interval_seconds < MIN_INTERVAL:
        raise ValueError(f"check {check.id}: interval_seconds must be {MIN_INTERVAL} or more")
    timeout(check)


def validate_push(check: Check) -> None:
    _only(check, {"warn_percent"})
    _percent(check)


# -- one threshold for both ----------------------------------------------------------------


def _amount(value: float) -> tuple[str, str]:
    """A number as people read it, ``(en, nl)``: whole when it is large."""
    text = f"{value:,.0f}" if abs(value) >= 1000 or value == round(value) else f"{value:,.2f}"
    return text, text.translate(str.maketrans(",.", ".,"))


def _level(used: float, limit: float, warn: int) -> tuple[Status, float]:
    # Rounded down, so that 100% is only said when it is really gone.
    percent = 100.0 if limit <= 0 else math.floor(min(max(0.0, used / limit), 99) * 1000) / 10
    if used >= limit:
        return Status.FAILED, percent
    return (Status.DEGRADED if percent >= warn else Status.HEALTHY), percent


def _judge(check: Check, usage: Usage) -> tuple[Status, str, str, dict[str, float]]:
    unit_nl = "tekens" if usage.unit == "characters" else usage.unit
    if usage.used is not None and usage.limit is not None:
        status, percent = _level(usage.used, usage.limit, _percent(check))
        if usage.goes_on and status is Status.FAILED:
            status = Status.DEGRADED
        used, limit, whole = _amount(usage.used), _amount(usage.limit), math.floor(percent)
        en = f"{whole}% used: {used[0]} of {limit[0]} {usage.unit}"
        nl = f"{whole}% gebruikt: {used[1]} van {limit[1]} {unit_nl}"
        metrics = {"used": usage.used, "limit": usage.limit, "used_percent": percent}
    elif usage.left is not None:
        left = _amount(usage.left)
        status = Status.DEGRADED if usage.left < _minimum(check) else Status.HEALTHY
        en, nl = f"{left[0]} {usage.unit} left", f"nog {left[1]} {unit_nl} tegoed"
        metrics = {"left": usage.left}
    else:
        spent = _amount(usage.used or 0.0)
        status = Status.HEALTHY
        en = (
            f"no limit set on this key; {spent[0]} {usage.unit} used so far; "
            "the credit of the account is not watched"
        )
        nl = (
            f"geen limiet op deze sleutel; tot nu toe {spent[1]} {unit_nl} gebruikt; "
            "het tegoed van het account wordt niet bewaakt"
        )
        metrics = {"used": usage.used or 0.0}
    if usage.blocked:
        status = Status.FAILED
        en, nl = f"used up, the service stops; {en}", f"op, de dienst stopt; {nl}"
    return status, en[0].upper() + en[1:] + ".", nl[0].upper() + nl[1:] + ".", metrics


def judge_push(check: Check, reported: Observation) -> Observation:
    """A report with ``used`` and ``limit`` gets the threshold of the check; the reporter can
    say it is worse, never better. The status stays as it was without those numbers."""
    try:
        used, limit = (_number(reported.metrics[name]) for name in ("used", "limit"))
    except (KeyError, OverflowError, TypeError, ValueError):
        return reported
    if limit <= 0:  # reported as "no limit"
        return reported
    status, percent = _level(used, limit, _percent(check))
    whole = math.floor(percent)
    en = f"{whole}% used. {reported.summary_en}".strip()
    nl = f"{whole}% gebruikt. {reported.summary_nl}".strip()
    return replace(
        reported,
        summary_en=en[:MAX_TEXT],
        summary_nl=nl[:MAX_TEXT],
        status=worst([status, reported.status]),
    )


# -- asking a provider ---------------------------------------------------------------------


def _ask(provider: Provider, key: str, seconds: float) -> tuple[int, bytes]:
    """No redirects and no proxy from the environment: the key goes to this host only. Each
    phase (connect, TLS, first answer) gets a third of the time, so together they fit."""
    end = time.monotonic() + seconds
    raw = bytearray()
    with (
        httpx.Client(
            timeout=seconds / 3, follow_redirects=False, trust_env=False, transport=TRANSPORT
        ) as http,
        http.stream(
            "GET",
            provider.url,
            headers={"Accept": "application/json", **provider.header(key)},
        ) as answer,
    ):
        for chunk in answer.iter_bytes():
            raw += chunk
            if len(raw) > MAX_ANSWER:
                raise ValueError("too large")
            if time.monotonic() > end:
                raise httpx.ReadTimeout("too slow")
        return answer.status_code, bytes(raw)


def monitor(key_of: KeyOf) -> Callable[[Check, datetime], Observation]:
    def run(check: Check, now: datetime) -> Observation:
        validate(check)
        name = str(check.settings["provider"])
        provider = PROVIDERS[name]

        def unknown(error: str, en: str, nl: str) -> Observation:
            return result(check, now, Status.UNKNOWN, en, nl, facts={"error": error})

        key = key_of(name)
        if not key:
            return unknown(
                "no_key",
                f"There is no key for {provider.name}: Settings, AI services.",
                f"Er is geen sleutel voor {provider.name}: Instellingen, AI-diensten.",
            )
        try:
            code, raw = _ask(provider, key, timeout(check, 15.0))
            if code in (401, 403):
                return unknown(
                    "refused",
                    f"{provider.name} refuses the key, or the key may not read the usage.",
                    f"{provider.name} weigert de sleutel, of die mag het verbruik niet lezen.",
                )
            if code != 200:
                raise ValueError("no usable answer")
            usage = provider.read(json.loads(raw))
            status, en, nl, metrics = _judge(check, usage)
        except (
            httpx.HTTPError,
            ArithmeticError,
            AttributeError,
            KeyError,
            OSError,
            RecursionError,
            TypeError,
            ValueError,
        ):
            return unknown(
                "no_answer",
                f"{provider.name} gave no usable answer.",
                f"{provider.name} gaf geen bruikbaar antwoord.",
            )
        facts: dict[str, str | int | float | bool] = {"unit": usage.unit}
        if usage.resets_at is not None:
            at = usage.resets_at.astimezone(UTC)
            facts["resets_at"] = at.isoformat(timespec="seconds").replace("+00:00", "Z")
        return result(check, now, status, en, nl, metrics=metrics, facts=facts)

    return run
