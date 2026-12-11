"""Monitor type `http`: is a web address answering as expected, seen from outside.

Settings: url (required), expect_status (200), contains (text that must be in the
body), slow_ms (3000; slower is degraded), timeout_seconds (10). Redirects are not
followed: a redirect is a status code like any other, so a moved site is noticed.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from datetime import datetime
from email.message import Message
from typing import IO

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors.common import result, setting_int, timeout
from mvd.monitoring.registry import Check

MAX_BODY = 1_000_000
USER_AGENT = "mvd-monitoring/0"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def validate(check: Check) -> None:
    url = check.settings.get("url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError(f"check {check.id}: url must start with https:// or http://")


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    url = str(check.settings["url"])
    expect = setting_int(check, "expect_status", 200)
    slow_ms = setting_int(check, "slow_ms", 3000)
    contains = check.settings.get("contains")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    started = time.monotonic()
    body = b""
    try:
        with _OPENER.open(request, timeout=timeout(check)) as response:
            code = int(response.status)
            if contains is not None:
                body = response.read(MAX_BODY)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return result(
            check,
            now,
            Status.FAILED,
            f"No answer: {reason}",
            f"Geen antwoord: {reason}",
        )
    ms = round((time.monotonic() - started) * 1000, 1)
    metrics = {"response_ms": ms}
    facts: dict[str, str | int | float | bool] = {"status_code": code}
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
