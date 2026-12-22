"""Reading what ``mvd-agent-facts`` left for the agent (:mod:`mvd_agent.facts`)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks.result import Result
from mvd_agent.facts import VERSION

MAX_AGE = 3600  # the timer runs every quarter of an hour
MAX_BYTES = 256 * 1024
CLOCK_SLACK = 300

FAILURES = {
    "facts_missing": (
        "Not measured: mvd-agent-facts has not run on this machine",
        "Niet gemeten: mvd-agent-facts heeft op deze machine niet gelopen",
    ),
    "facts_unreadable": (
        "Not measured: the file of mvd-agent-facts cannot be read",
        "Niet gemeten: het bestand van mvd-agent-facts is niet te lezen",
    ),
    "facts_old": (
        "Not measured: mvd-agent-facts stopped running",
        "Niet gemeten: mvd-agent-facts loopt niet meer",
    ),
}


class FactsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

    def result(self) -> Result:
        return Result("unknown", *FAILURES[self.code], facts={"error": self.code})


def read(path: Path, now: datetime) -> dict[str, Any]:
    """The facts, when they are there and recent; :class:`FactsError` otherwise."""
    try:
        with path.open("rb") as fh:
            data = json.loads(fh.read(MAX_BYTES))
    except FileNotFoundError:
        raise FactsError("facts_missing") from None
    except (OSError, ValueError):
        raise FactsError("facts_unreadable") from None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise FactsError("facts_unreadable")
    taken = data.get("taken_at")
    if isinstance(taken, bool) or not isinstance(taken, int):
        raise FactsError("facts_unreadable")
    if not -CLOCK_SLACK <= now.timestamp() - taken <= MAX_AGE:
        raise FactsError("facts_old")
    return data
