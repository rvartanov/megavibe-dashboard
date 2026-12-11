"""Observations in the LED observation contract, schema version 2.

An observation is one dated fact about one resource from one source. Status is one of
healthy, degraded, failed or unknown; "stale" is derived when the freshness window has
passed. Neither unknown nor stale ever counts as healthy. An observation dated more than
a few minutes in the future is refused (see ``engine``): a clock fault is not a fact.
"""

from __future__ import annotations

import enum
import math
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 2
# Freshness has a ceiling: a source cannot declare itself fresh for a week.
MAX_FRESH_SECONDS = 2 * 24 * 3600
# Limits that keep one observation small, whoever sent it.
MAX_NAME = 128
MAX_TEXT = 500
MAX_ENTRIES = 50
# The most that may be sent for one observation (the API and the command line).
MAX_BODY_BYTES = 16 * 1024
# An observation may be a little old (a queued report) but not ancient.
MAX_AGE_SECONDS = 7 * 24 * 3600
_LINE_BREAKS = frozenset({"Cc", "Zl", "Zp"})
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def has_control(text: str) -> bool:
    """True when the text holds a control character (newline and tab too), a line or
    paragraph separator, or a text direction override: all of them can fake a line of a
    plain-text mail."""
    return any(unicodedata.category(c) in _LINE_BREAKS or c in _BIDI for c in text)


def clean(text: str) -> str:
    """The text with every such character turned into a space (for text we did not write)."""
    return "".join(
        " " if unicodedata.category(c) in _LINE_BREAKS or c in _BIDI else c for c in text
    )


def local_text(value: datetime, timezone: str) -> str:
    """A moment as people read it: dd-mm-yyyy and 24-hour time in the given zone."""
    return value.astimezone(ZoneInfo(timezone)).strftime("%d-%m-%Y %H:%M")


class Status(enum.StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILED = "failed"
    UNKNOWN = "unknown"

    @property
    def rank(self) -> int:
        """Higher is worse. Unknown ranks between degraded and failed."""
        return {"healthy": 0, "degraded": 1, "unknown": 2, "failed": 3}[self.value]

    @property
    def is_healthy(self) -> bool:
        return self is Status.HEALTHY


def worst(statuses: list[Status]) -> Status:
    """The worst status of a list; an empty list is unknown, never healthy."""
    if not statuses:
        return Status.UNKNOWN
    return max(statuses, key=lambda s: s.rank)


class ObservationError(ValueError):
    """An observation that does not follow the contract."""


@dataclass(frozen=True)
class Observation:
    resource_id: str
    source: str
    observed_at: datetime
    fresh_for_seconds: int
    status: Status
    summary_en: str
    summary_nl: str
    metrics: dict[str, float] = field(default_factory=dict)
    facts: dict[str, str | int | float | bool] = field(default_factory=dict)
    # Made by the domain itself (a pull measurement or a note of silence), never by a sender.
    # It is not part of the contract: ``from_dict`` never reads it, ``to_dict`` never writes it.
    generated: bool = False

    def __post_init__(self) -> None:
        if not self.resource_id or not self.source:
            raise ObservationError("resource_id and source are required")
        if len(self.resource_id) > MAX_NAME or len(self.source) > MAX_NAME:
            raise ObservationError(f"resource_id and source are at most {MAX_NAME} characters")
        for label, text in (
            ("resource_id", self.resource_id),
            ("source", self.source),
            ("a summary", self.summary_en),
            ("a summary", self.summary_nl),
        ):
            if has_control(text):
                raise ObservationError(f"{label} must not hold control characters or line breaks")
        if self.observed_at.tzinfo is None:
            raise ObservationError("observed_at must carry a time zone")
        if not 1 <= self.fresh_for_seconds <= MAX_FRESH_SECONDS:
            raise ObservationError(f"fresh_for_seconds must be between 1 and {MAX_FRESH_SECONDS}")
        if len(self.summary_en) > MAX_TEXT or len(self.summary_nl) > MAX_TEXT:
            raise ObservationError(f"a summary is at most {MAX_TEXT} characters")
        if len(self.metrics) > MAX_ENTRIES or len(self.facts) > MAX_ENTRIES:
            raise ObservationError(f"at most {MAX_ENTRIES} metrics and {MAX_ENTRIES} facts")
        for name, value in self.metrics.items():
            if not isinstance(name, str) or len(name) > MAX_NAME or has_control(name):
                raise ObservationError("a metric name is a short text without control characters")
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ObservationError(f"metric {name!r} is not a number")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ObservationError(f"metric {name!r} is not finite")
        for name, fact in self.facts.items():
            if not isinstance(name, str) or len(name) > MAX_NAME or has_control(name):
                raise ObservationError("a fact name is a short text without control characters")
            if not isinstance(fact, str | int | float | bool):
                raise ObservationError(f"fact {name!r} is not a text, number or flag")
            if isinstance(fact, float) and not math.isfinite(fact):
                raise ObservationError(f"fact {name!r} is not finite")
            if isinstance(fact, str) and len(fact) > MAX_TEXT:
                raise ObservationError(f"fact {name!r} is longer than {MAX_TEXT} characters")
            if isinstance(fact, str) and has_control(fact):
                raise ObservationError(f"fact {name!r} must not hold control characters")

    def is_stale(self, now: datetime) -> bool:
        return (now - self.observed_at).total_seconds() > self.fresh_for_seconds

    def effective_status(self, now: datetime) -> Status:
        """The status as it counts now: a stale observation is unknown."""
        return Status.UNKNOWN if self.is_stale(now) else self.status

    def summary(self, language: str) -> str:
        """The summary in a language, falling back to the other one when it is empty."""
        first, second = (
            (self.summary_nl, self.summary_en)
            if language == "nl"
            else (self.summary_en, self.summary_nl)
        )
        return first or second

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "resource_id": self.resource_id,
            "source": self.source,
            "observed_at": self.observed_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "fresh_for_seconds": self.fresh_for_seconds,
            "status": self.status.value,
            "summary": {"en": self.summary_en, "nl": self.summary_nl},
            "metrics": dict(self.metrics),
            "facts": dict(self.facts),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Observation:
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ObservationError(f"schema_version must be {SCHEMA_VERSION}")
        try:
            status = Status(data["status"])
        except (KeyError, ValueError) as exc:
            raise ObservationError("status must be healthy, degraded, failed or unknown") from exc
        summary = data.get("summary") or {}
        if not isinstance(summary, dict):
            raise ObservationError("summary must be an object with en and nl")
        try:
            observed_at = datetime.fromisoformat(str(data["observed_at"]).replace("Z", "+00:00"))
            fresh = int(data["fresh_for_seconds"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ObservationError("observed_at and fresh_for_seconds are required") from exc
        metrics = data.get("metrics") or {}
        facts = data.get("facts") or {}
        if not isinstance(metrics, dict) or not isinstance(facts, dict):
            raise ObservationError("metrics and facts must be objects")
        try:
            obs = cls(
                resource_id=str(data.get("resource_id", "")),
                source=str(data.get("source", "")),
                observed_at=observed_at,
                fresh_for_seconds=fresh,
                status=status,
                summary_en=str(summary.get("en", "")),
                summary_nl=str(summary.get("nl", "")),
                metrics=metrics,
                facts=facts,
            )
            obs.to_dict()  # a date out of range fails here, not later
        except (OverflowError, ValueError) as exc:
            if isinstance(exc, ObservationError):
                raise
            raise ObservationError(f"a value is out of range: {type(exc).__name__}") from exc
        return obs
