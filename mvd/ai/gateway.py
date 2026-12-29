"""What is different about GatewaySynergy, a gateway of the maintainer's own in front of several
providers (ADR 0029). It speaks chat completions, says itself what an answer cost, and has tools of
its own that MVD never lets the model use."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from mvd.core.aiport import Listed

LEVELS = ("low", "medium", "high", "xhigh", "max")
OFF = "off"  # a level there too, but MVD has no choice for it
# A model that runs on a plan or on a machine of one's own costs no dollars; its name says so.
FREE = ("sub-", "local-")
# These connections go to the provider itself, so its prices hold.
OFFICIAL = ("api-openai-", "api-anthropic-")
UNPAID = {"plan", "local"}


def headers() -> dict[str, str]:
    """No tools of the gateway: what the Concierge may do is the same with every provider. And a
    key per question, so that one that is asked again is not taken for a repeat."""
    return {"GS-Tools": "none", "Idempotency-Key": uuid.uuid4().hex}


def free(model: str) -> bool:
    return model.startswith(FREE)


def behind(name: str) -> str:
    """The provider's own name of the model, without the connection and the level; empty when the
    connection is with somebody who can ask another price for it."""
    connection, _, model = name.partition("/")
    if not connection.startswith(OFFICIAL):
        return ""
    rest, _, level = model.rpartition("/")
    return rest if rest and level in (*LEVELS, OFF) else model


def cost(bill: Any) -> int | None:
    """Millionths of a dollar by the gateway's own count, or None when it does not say."""
    if not isinstance(bill, Mapping):
        return None
    amount = bill.get("cost")
    if str(bill.get("payment")) in UNPAID and not amount:
        return 0
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 <= amount < 1e6:
        return None
    return int(amount * 1_000_000) + 1 if bill.get("currency") == "USD" else None


def models(names: Sequence[str]) -> list[Listed]:
    """Its list has every model again for each level: here once, with the levels it has."""
    known = set(names)
    levels: dict[str, list[str]] = {}
    for name in names:
        model, _, level = name.rpartition("/")
        if level in (*LEVELS, OFF) and model in known:
            levels.setdefault(model, []).append(level)
        else:
            levels.setdefault(name, [])
    return [
        Listed(name, name, tuple(level for level in LEVELS if level in found))
        for name, found in levels.items()
    ]
