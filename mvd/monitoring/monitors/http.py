"""Monitor type `http`: is a web address answering as expected, seen from outside.

Settings: url (required), expect_status (200), contains (text that must be in the
body), health (false; true reads the answer as the health of one of our own apps, see
``health``), slow_ms (3000; slower is degraded), timeout_seconds (10). Redirects are not
followed: a redirect is a status code like any other, so a moved site is noticed.
"""

from __future__ import annotations

import time
from datetime import datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import health, net
from mvd.monitoring.monitors.common import (
    Field,
    plain_error,
    result,
    setting_int,
    slow_field,
    timeout,
    timeout_field,
)
from mvd.monitoring.registry import Check

MAX_BODY = 1_000_000
USER_AGENT = "mvd-monitoring/0"


FIELDS = (
    Field("url", "text", required=True),
    Field("contains", "text"),
    Field("health", "flag", default=False),
    Field("expect_status", "int", default=200, minimum=100, maximum=599),
    slow_field(3000),
    timeout_field(),
)


def validate(check: Check) -> None:
    url = check.settings.get("url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError(f"check {check.id}: url must start with https:// or http://")
    if not isinstance(check.settings.get("health", False), bool):
        raise ValueError(f"check {check.id}: health must be true or false")


def _reported(
    check: Check,
    now: datetime,
    told: health.Health,
    metrics: dict[str, float],
    facts: dict[str, str | int | float | bool],
) -> Observation:
    """The app itself says that something is wrong."""
    failed = told.status is Status.FAILED
    en = "The app reports a failure" if failed else "The app reports a warning"
    nl = "De app meldt een storing" if failed else "De app meldt een waarschuwing"
    parts = told.described()
    if parts:
        en, nl = f"{en}: {parts}", f"{nl}: {parts}"
    return result(check, now, told.status, en, nl, metrics, facts)


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    url = str(check.settings["url"])
    expect = setting_int(check, "expect_status", 200)
    slow_ms = setting_int(check, "slow_ms", 3000)
    contains = check.settings.get("contains")
    own_app = check.settings.get("health", False)
    started = time.monotonic()
    body = b""
    try:
        response = net.get(
            url,
            net.Deadline(timeout(check)),
            headers={"User-Agent": USER_AGENT},
            max_bytes=MAX_BODY if contains is not None or own_app else 0,
        )
        code = response.status
        body = response.body
    except (OSError, ValueError) as exc:  # includes timeouts and the deadline
        en, nl = plain_error(exc)
        return result(check, now, Status.FAILED, en, nl, facts={"error": type(exc).__name__})
    ms = round((time.monotonic() - started) * 1000, 1)
    metrics = {"response_ms": ms}
    facts: dict[str, str | int | float | bool] = {"status_code": code}
    told: health.Health | None = None
    if own_app:
        try:
            told = health.read(body)
        except health.HealthError:
            told = None
        else:
            facts["health"] = told.status.value
        if told is not None and told.status is Status.FAILED:
            # Whatever the status code: an app that reports a failure mostly answers 503.
            return _reported(check, now, told, metrics, facts)
    if code != expect:
        return result(
            check,
            now,
            Status.FAILED,
            f"Answered {code}, expected {expect}",
            f"Antwoordde {code}, verwacht {expect}",
            metrics,
            facts,
        )
    if contains is not None and str(contains).encode() not in body:
        return result(
            check,
            now,
            Status.FAILED,
            "Page answered, but the expected text is missing",
            "Pagina antwoordt, maar de verwachte tekst ontbreekt",
            metrics,
            facts,
        )
    if own_app and told is None:
        return result(
            check,
            now,
            Status.UNKNOWN,
            "Answered, but not with a health answer that can be read",
            "Antwoordt, maar niet met een leesbaar gezondheidsantwoord",
            metrics,
            facts,
        )
    if told is not None and told.status is Status.DEGRADED:
        return _reported(check, now, told, metrics, facts)
    if ms > slow_ms:
        return result(
            check,
            now,
            Status.DEGRADED,
            f"Slow: {ms:.0f} ms",
            f"Traag: {ms:.0f} ms",
            metrics,
            facts,
        )
    return result(
        check, now, Status.HEALTHY, f"OK in {ms:.0f} ms", f"OK in {ms:.0f} ms", metrics, facts
    )
