"""Who was told by mail of an open request, for approvals and for proposals.

A round takes a request for a while (a lease, so a crashed round is taken over), and keeps to
whom a notice went, so a retry after a mail failure never mails someone twice.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from mvd.core.storage import Store, utc_now

# A round of notices holds a request this long; after a mail failure or a crash, a later round
# takes it over and tells whoever was not told yet.
NOTICE_LEASE = timedelta(minutes=5)
# For a query of the requests whose people were not all told yet and that no round holds now.
UNTOLD = "notified_at IS NULL AND (notice_claimed_at IS NULL OR notice_claimed_at < ?)"
_TABLES = ("approval", "proposal")


def cutoff(now: datetime | None = None) -> str:
    """The value for :data:`UNTOLD`."""
    return ((now or datetime.now(UTC)) - NOTICE_LEASE).isoformat(timespec="seconds")


class Notices:
    """The notices about the requests in one table."""

    def __init__(self, store: Store, table: str) -> None:
        if table not in _TABLES:
            raise ValueError("unknown table")
        self._store = store
        self._table = table

    def claim(self, request_id: str, now: datetime | None = None) -> set[str] | None:
        """Take one request for a round of notices, unless another round holds it or it was
        decided meanwhile: the ids already told, or None when not taken."""
        at = now or datetime.now(UTC)
        with self._store.transaction() as conn:
            changed = conn.execute(
                f"UPDATE {self._table} SET notice_claimed_at = ? WHERE id = ? AND {UNTOLD}"  # noqa: S608 (constants)
                " AND status IN ('pending', 'escalated')",
                (at.isoformat(timespec="seconds"), request_id, cutoff(at)),
            ).rowcount
            if changed != 1:
                return None
            row = conn.execute(
                f"SELECT notified_to FROM {self._table} WHERE id = ?",  # noqa: S608 (constants)
                (request_id,),
            ).fetchone()
        return set(json.loads(row[0])) if row and row[0] else set()

    def done(self, request_id: str, told: set[str], complete: bool) -> None:
        """Record who was told; when ``complete``, the request needs no more notices. When
        not, the claim stays until its lease ends, and a later round tells the rest."""
        with self._store.transaction() as conn:
            conn.execute(
                f"UPDATE {self._table} SET notified_to = ?, notified_at = ? WHERE id = ?",  # noqa: S608 (constants)
                (json.dumps(sorted(told)), utc_now() if complete else None, request_id),
            )
