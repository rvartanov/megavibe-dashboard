"""The health answer of our own apps, read by the `http` type with ``health = true``.

The shape is that of ``application/health+json``, kept small::

    {"status": "warn", "checks": {"backup": [{"status": "warn", "output": "3 days old"}]}}

``status`` is pass, warn or fail; ``checks`` (optional) holds the parts by name, each a list of
results (or one result). The answer is untrusted: only the words we know count, and the texts
that reach an incident are short, plain and without control characters.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from mvd.monitoring.model import Status, clean

# The words of the format with the other spellings it allows, and "warning" and "degraded",
# which our own apps say.
WORDS = {
    "pass": Status.HEALTHY,
    "ok": Status.HEALTHY,
    "up": Status.HEALTHY,
    "warn": Status.DEGRADED,
    "warning": Status.DEGRADED,
    "degraded": Status.DEGRADED,
    "fail": Status.FAILED,
    "error": Status.FAILED,
    "down": Status.FAILED,
}
MAX_PARTS = 100
MAX_RESULTS = 20
# In an incident: how many parts are named, and how long a name or a text may be.
SHOWN_PARTS = 3
SHOWN_NAME = 40
SHOWN_TEXT = 80


class HealthError(ValueError):
    """Not a health answer of the agreed shape."""


@dataclass(frozen=True)
class Health:
    status: Status
    # The parts that are not healthy as ``(name, status, text)``, the worst first.
    parts: tuple[tuple[str, Status, str], ...] = ()

    def described(self) -> str:
        """The parts that are wrong, as one line of plain text (empty when none is named)."""
        shown = [f"{name} ({text})" if text else name for name, _, text in self.parts]
        more = len(shown) - SHOWN_PARTS
        return ", ".join(shown[:SHOWN_PARTS]) + (f" +{more}" if more > 0 else "")


def _status(value: Any) -> Status:
    word = value.get("status") if isinstance(value, dict) else None
    status = WORDS.get(word.lower()) if isinstance(word, str) else None
    if status is None:
        raise HealthError("no known status")
    return status


def _short(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(clean(value[: 4 * limit]).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def read(body: bytes) -> Health:
    """The health an answer tells; :class:`HealthError` when it has another shape."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise HealthError("not JSON") from exc
    status = _status(data)
    checks = data.get("checks", {})
    if not isinstance(checks, dict) or len(checks) > MAX_PARTS:
        raise HealthError("checks is not a set of parts by name")
    parts = []
    for name, results in checks.items():
        items = results if isinstance(results, list) else [results]
        if not 0 < len(items) <= MAX_RESULTS:
            raise HealthError("a part without a result, or with too many")
        worst, text = max(
            ((_status(item), item.get("output")) for item in items), key=lambda r: r[0].rank
        )
        if worst is not Status.HEALTHY:
            parts.append((_short(name, SHOWN_NAME) or "?", worst, _short(text, SHOWN_TEXT)))
    parts.sort(key=lambda p: p[1].rank, reverse=True)
    return Health(status, tuple(parts))
