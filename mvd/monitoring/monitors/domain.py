"""Monitor type `domain`: is the domain registered, active, and not about to expire.

Uses RDAP, the public successor of whois: read-only, no account or token. The RDAP
server per top-level domain comes from the IANA bootstrap file.

Settings: name (required), warn_days (30), fail_days (7), rdap_base (override the
server, for tests), timeout_seconds (10). Some registries, such as the one for .nl,
publish no expiry date; then only the status is judged.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors.common import result, setting_int, timeout
from mvd.monitoring.monitors.tls import judge
from mvd.monitoring.registry import Check

BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
MAX_BODY = 2_000_000
# RDAP statuses (RFC 8056) that mean the domain does not work or is being removed.
BAD_STATUSES = frozenset(
    {
        "client hold",
        "server hold",
        "redemption period",
        "pending delete",
        "pending restore",
        "inactive",
    }
)
_bootstrap: dict[str, str] = {}
# Registries rate-limit RDAP (the .nl registry answers 429 to quick bursts). Space the
# requests and retry once after a 429, waiting at most MAX_WAIT seconds.
SPACING = 2.0
MAX_WAIT = 15.0
_last_request = 0.0
_sleep = time.sleep


def validate(check: Check) -> None:
    name = check.settings.get("name")
    if not isinstance(name, str) or "." not in name or "/" in name or ":" in name:
        raise ValueError(f"check {check.id}: name must be a domain name like example.test")
    warn = setting_int(check, "warn_days", 30)
    fail = setting_int(check, "fail_days", 7)
    if not 0 <= fail < warn:
        raise ValueError(f"check {check.id}: need 0 <= fail_days < warn_days")


def _get_json(url: str, seconds: float) -> Any:
    global _last_request
    for attempt in (1, 2):
        pause = SPACING - (time.monotonic() - _last_request)
        if pause > 0:
            _sleep(pause)
        _last_request = time.monotonic()
        try:
            return _fetch(url, seconds)
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 2:
                raise
            try:
                wait = float(exc.headers.get("Retry-After", 5))
            except ValueError:
                wait = 5.0
            _sleep(min(max(wait, 0.0), MAX_WAIT))
    raise AssertionError("unreachable")


def _fetch(url: str, seconds: float) -> Any:
    request = urllib.request.Request(  # noqa: S310 - https URLs from IANA or the register
        url, headers={"Accept": "application/rdap+json, application/json"}
    )
    with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
        return json.loads(response.read(MAX_BODY))


def rdap_base(tld: str, seconds: float) -> str | None:
    if not _bootstrap:
        data = _get_json(BOOTSTRAP_URL, seconds)
        for tlds, urls in data.get("services", []):
            https = [u for u in urls if u.startswith("https://")]
            for t in tlds:
                if https:
                    _bootstrap[t.lower()] = https[0]
    return _bootstrap.get(tld.lower())


def judge_rdap(
    data: dict[str, Any], now: datetime, warn: int, fail: int
) -> tuple[Status, str, str, dict[str, float], dict[str, str | int | float | bool]]:
    statuses = {str(s).lower() for s in data.get("status", [])}
    facts: dict[str, str | int | float | bool] = {"rdap_status": ", ".join(sorted(statuses))}
    bad = statuses & BAD_STATUSES
    if bad:
        text = ", ".join(sorted(bad))
        return Status.FAILED, f"Domain status: {text}", f"Domeinstatus: {text}", {}, facts
    expiry = next(
        (
            e.get("eventDate")
            for e in data.get("events", [])
            if e.get("eventAction") == "expiration"
        ),
        None,
    )
    if expiry is None:
        return (
            Status.HEALTHY,
            "Registered and active (registry publishes no expiry date)",
            "Geregistreerd en actief (register geeft geen verloopdatum)",
            {},
            facts,
        )
    expires = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
    days = round((expires - now).total_seconds() / 86400, 1)
    date = expires.date().isoformat()
    facts["expires"] = date
    return (
        judge(days, warn, fail),
        f"Registered until {date} ({days:.0f} days)",
        f"Geregistreerd tot {date} (nog {days:.0f} dagen)",
        {"days_left": days},
        facts,
    )


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    name = str(check.settings["name"]).rstrip(".").lower()
    seconds = timeout(check)
    try:
        base = check.settings.get("rdap_base") or rdap_base(name.rsplit(".", 1)[1], seconds)
        if base is None:
            return result(
                check,
                now,
                Status.UNKNOWN,
                "No RDAP server for this domain",
                "Geen RDAP-server voor dit domein",
            )
        data = _get_json(f"{str(base).rstrip('/')}/domain/{name}", seconds)
    except (OSError, ValueError) as exc:
        return result(
            check,
            now,
            Status.UNKNOWN,
            f"Registry not reachable: {exc}",
            f"Register niet bereikbaar: {exc}",
        )
    status, en, nl, metrics, facts = judge_rdap(
        data, now, setting_int(check, "warn_days", 30), setting_int(check, "fail_days", 7)
    )
    return result(check, now, status, en, nl, metrics, facts)
