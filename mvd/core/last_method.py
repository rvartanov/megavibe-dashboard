"""Which sign-in methods of a person work now, so the last one is never removed (issue 5,
interface rule 47).

Only what can really sign the person in counts: a passkey made for an address this server
still answers for and whose token is alive, or a password with a second step that works now.
A link by mail or from ``mvd link`` is a way back in, not a method, so it does not count.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from mvd.core.storage import utc_now


class WorkingMethods:
    """Reads inside the caller's transaction, so the check and the removal see one state."""

    def __init__(self, rp_ids: Iterable[str], mail: bool) -> None:
        self._rp_ids = frozenset(rp_ids)
        self._mail = mail

    def passkeys(self, conn: sqlite3.Connection, principal_id: str) -> set[str]:
        """The ids of the person's passkeys that work."""
        rows = conn.execute(
            "SELECT p.id, p.rp_id FROM passkey p JOIN token t ON t.id = p.token"
            " WHERE p.principal = ? AND t.revoked_at IS NULL"
            " AND (t.expires_at IS NULL OR t.expires_at > ?)",
            (principal_id, utc_now()),
        ).fetchall()
        return {str(r[0]) for r in rows if str(r[1]) in self._rp_ids}

    def any(self, conn: sqlite3.Connection, principal_id: str) -> bool:
        return bool(self.passkeys(conn, principal_id)) or self.password(conn, principal_id)

    def password(self, conn: sqlite3.Connection, principal_id: str) -> bool:
        """Whether the person has a password and a second step for it (mail only counts when
        the server sends mail)."""
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM person_totp WHERE principal = pw.principal),"
            " EXISTS (SELECT 1 FROM person_email WHERE principal = pw.principal"
            " AND address IS NOT NULL AND confirmed_at IS NOT NULL)"
            " FROM person_password pw WHERE pw.principal = ?",
            (principal_id,),
        ).fetchone()
        return row is not None and bool(row[0] or (row[1] and self._mail))
