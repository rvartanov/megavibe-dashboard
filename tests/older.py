"""What a server from before rights added up (ADR 0028 step 4) has after the change-over."""

from __future__ import annotations

from mvd.core.storage import Store


def as_before(store: Store) -> None:
    """Every role and single right given so far counts only as it did then."""
    with store.transaction() as conn:
        conn.execute("UPDATE assignment SET adds_up = 0")
        conn.execute("UPDATE grant_entry SET adds_up = 0")
