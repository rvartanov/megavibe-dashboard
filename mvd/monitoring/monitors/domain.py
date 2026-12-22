"""Monitor type `domain`: is the domain registered, active, and not about to expire.

Uses RDAP, the public successor of whois: read-only, no account or token. The RDAP
server per top-level domain comes from the IANA bootstrap file.

Settings: name (required), warn_days (30), fail_days (7), rdap_base (override the
server, for tests), timeout_seconds (20, the total time for the whole check). Some
registries, such as the one for .nl, publish no expiry date; then only the status is judged.

The RDAP server named by the IANA list, and every redirect, must be https and resolve to
public addresses only; the connection goes to the checked address. A server the operator
names with ``rdap_base`` is used as written. An answer that is not an RDAP domain object
is ``unknown``, never healthy.
"""

from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime
from typing import Any

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import net
from mvd.monitoring.monitors.common import (
    EXPIRY_FIELDS,
    Field,
    result,
    setting_int,
    timeout,
    timeout_field,
)
from mvd.monitoring.monitors.tls import judge
from mvd.monitoring.registry import Check

BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
MAX_BODY = 2_000_000
DEFAULT_TIMEOUT = 20.0
MAX_STATUSES = 20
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


FIELDS = (
    Field("name", "text", required=True),
    *EXPIRY_FIELDS,
    timeout_field(DEFAULT_TIMEOUT),
    # Used as written, without the checks for a public address.
    Field("rdap_base", "text", server_only=True),
)


def validate(check: Check) -> None:
    name = check.settings.get("name")
    if not isinstance(name, str) or "." not in name or "/" in name or ":" in name:
        raise ValueError(f"check {check.id}: name must be a domain name like example.test")
    warn = setting_int(check, "warn_days", 30)
    fail = setting_int(check, "fail_days", 7)
    if not 0 <= fail < warn:
        raise ValueError(f"check {check.id}: need 0 <= fail_days < warn_days")


class HttpStatus(OSError):
    """The registry answered with a status that is not 200."""

    def __init__(self, code: int, retry_after: str | None = None) -> None:
        super().__init__(f"the registry answered {code}")
        self.code = code
        self.retry_after = retry_after


def _get_json(url: str, deadline: net.Deadline, *, trusted: bool = False) -> Any:
    """GET a JSON document; ``trusted`` is for an address the operator wrote down."""
    global _last_request
    for attempt in (1, 2):
        pause = SPACING - (time.monotonic() - _last_request)
        if pause > 0:
            deadline.remaining()
            _sleep(min(pause, deadline.remaining()))
        _last_request = time.monotonic()
        try:
            return _fetch(url, deadline, trusted)
        except HttpStatus as exc:
            if exc.code != 429 or attempt == 2:
                raise
            try:
                wait = float(exc.retry_after or 5)
            except ValueError:
                wait = 5.0
            if not math.isfinite(wait):
                wait = 5.0
            wait = min(max(wait, 0.0), MAX_WAIT)
            if wait >= deadline.remaining():
                raise  # waiting would only end at the time limit; give up now
            _sleep(wait)
    raise AssertionError("unreachable")


def _fetch(url: str, deadline: net.Deadline, trusted: bool) -> Any:
    response = net.get_following(
        url,
        deadline,
        headers={"Accept": "application/rdap+json, application/json"},
        max_bytes=MAX_BODY,
        first_public_only=not trusted,
    )
    if response.status != 200:
        raise HttpStatus(response.status, response.headers.get("retry-after"))
    if response.truncated:
        raise ValueError("the registry answer is too large")
    try:
        return json.loads(response.body)
    except RecursionError:
        raise ValueError("the registry answer is nested too deeply") from None


def rdap_base(tld: str, deadline: net.Deadline) -> str | None:
    if not _bootstrap:
        data = _get_json(BOOTSTRAP_URL, deadline)
        if not isinstance(data, dict) or not isinstance(data.get("services"), list):
            raise ValueError("the RDAP server list is not in the expected form")
        found: dict[str, str] = {}
        for service in data["services"]:
            if not (isinstance(service, list) and len(service) == 2):
                continue
            tlds, urls = service
            if not (isinstance(tlds, list) and isinstance(urls, list)):
                continue
            https = [u for u in urls if isinstance(u, str) and u.startswith("https://")]
            for t in tlds:
                if https and isinstance(t, str):
                    found[t.lower()] = https[0]
        _bootstrap.update(found)
    return _bootstrap.get(tld.lower())


class RdapError(ValueError):
    """The registry answer is not a usable RDAP domain object."""


def _expiry(data: dict[str, Any]) -> datetime | None:
    events = data.get("events", [])
    if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
        raise RdapError("events is not a list of objects")
    for event in events:
        if event.get("eventAction") == "expiration":
            try:
                expires = datetime.fromisoformat(str(event.get("eventDate")).replace("Z", "+00:00"))
            except ValueError:
                raise RdapError("the expiry date is not a date") from None
            return expires if expires.tzinfo else expires.replace(tzinfo=UTC)
    return None


def judge_rdap(
    data: Any, now: datetime, warn: int, fail: int
) -> tuple[Status, str, str, dict[str, float], dict[str, str | int | float | bool]]:
    """Judge an RDAP domain object. Raises :class:`RdapError` for an answer that is not one
    (an empty object, a wrong shape, a bad date): that is unknown, not healthy."""
    if not isinstance(data, dict):
        raise RdapError("the answer is not an object")
    raw = data.get("status")
    if raw is not None and not (isinstance(raw, list) and all(isinstance(s, str) for s in raw)):
        raise RdapError("status is not a list of texts")
    if not raw and not data.get("events"):
        raise RdapError("the answer holds no status and no events")
    statuses = {s.lower() for s in (raw or [])}
    shown = sorted(s[:50] for s in statuses)[:MAX_STATUSES]
    facts: dict[str, str | int | float | bool] = {"rdap_status": ", ".join(shown)}
    expires = _expiry(data)
    bad = statuses & BAD_STATUSES
    if bad:
        text = ", ".join(sorted(bad))
        return Status.FAILED, f"Domain status: {text}", f"Domeinstatus: {text}", {}, facts
    if expires is None:
        return (
            Status.HEALTHY,
            "Registered and active (registry publishes no expiry date)",
            "Geregistreerd en actief (register geeft geen verloopdatum)",
            {},
            facts,
        )
    try:
        days = round((expires - now).total_seconds() / 86400, 1)
        date = expires.date().isoformat()
    except (OverflowError, ValueError):
        raise RdapError("the expiry date is out of range") from None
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
    deadline = net.Deadline(timeout(check, DEFAULT_TIMEOUT))
    try:
        configured = check.settings.get("rdap_base")
        base = configured or rdap_base(name.rsplit(".", 1)[1], deadline)
        if base is None:
            return result(
                check,
                now,
                Status.UNKNOWN,
                "No RDAP server for this domain",
                "Geen RDAP-server voor dit domein",
            )
        data = _get_json(
            f"{str(base).rstrip('/')}/domain/{name}", deadline, trusted=bool(configured)
        )
    except (OSError, ValueError) as exc:  # includes the deadline and a bad JSON answer
        return result(
            check,
            now,
            Status.UNKNOWN,
            f"Registry not reachable: {exc}",
            f"Register niet bereikbaar: {exc}",
        )
    try:
        status, en, nl, metrics, facts = judge_rdap(
            data, now, setting_int(check, "warn_days", 30), setting_int(check, "fail_days", 7)
        )
    except RdapError as exc:
        return result(
            check,
            now,
            Status.UNKNOWN,
            f"Registry answer not understood: {exc}",
            f"Antwoord van het register niet begrepen: {exc}",
        )
    return result(check, now, status, en, nl, metrics, facts)
