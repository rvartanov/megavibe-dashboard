"""The certificates the machines' agents reported, in the same shape as the own Caddy's.

What an agent says is data: a date that cannot be read is an unknown expiry, never an error.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from mvd.core.storage import Store
from mvd.system.runtime import expiry_state


def when(value: object) -> datetime | None:
    """A date or time as an agent writes it, in UTC and whole seconds (so every reader can
    show it); without a zone it is UTC. None if unreadable."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value).replace(microsecond=0)
        return found.astimezone(UTC) if found.tzinfo else found.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None


def of_machines(store: Store, now: datetime) -> list[dict[str, Any]]:
    """Every certificate in the last report of each enrolled machine."""
    with store.reading() as conn:
        rows = conn.execute(
            "SELECT name, report FROM system_machine WHERE enrolled_at IS NOT NULL ORDER BY name"
        ).fetchall()
    return [c for name, body in rows if body for c in of_report(str(name), json.loads(body), now)]


def of_report(machine: str, report: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """The certificates in one machine's report."""
    found: list[dict[str, Any]] = []
    for cert in report.get("certificates") or []:
        expires = when(cert.get("not_after"))
        starts = when(cert.get("not_before"))  # not sent by an older agent
        found.append(
            {
                "domain": cert["host"],
                "issuer": cert.get("issuer"),
                "state": "unknown" if expires is None else expiry_state(expires, now, starts),
                "expires": None if expires is None else expires.isoformat(),
                "days_left": None if expires is None else (expires - now).days,
                "machine": machine,
                "verified": cert.get("verified") is not False,
            }
        )
    return found


def soonest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The certificate that ends first on top; those without a known end last."""
    return sorted(
        rows,
        key=lambda c: (
            c["days_left"] is None,
            c["days_left"] or 0,
            c["domain"],
            c["machine"] or "",
        ),
    )
