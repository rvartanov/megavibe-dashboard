"""Which sign-in methods of a person work now, so the last one is never removed (issue 5,
interface rule 47).

Only what can really sign the person in counts: a passkey made for an address this server
still answers for and whose token is alive, or a password with a second step that works now.
A link by mail or from ``mvd link`` is a way back in, not a method, so it does not count.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable

from mvd.core.storage import utc_now


class WorkingMethods:
    """Reads inside the caller's transaction, so the check and the removal see one state."""

    def __init__(self, rp_ids: Iterable[str], mail: Callable[[], bool]) -> None:
        self._rp_ids = frozenset(rp_ids)
        # Whether the server sends mail now. Call it before the transaction and pass the
        # answer to :meth:`password`: the mail settings are read from the store, and
        # transactions do not nest.
        self.mail = mail

    def passkeys(self, conn: sqlite3.Connection, principal_id: str) -> set[str]:
        """The ids of the person's passkeys that work."""
        rows = conn.execute(
            "SELECT p.id, p.rp_id FROM passkey p JOIN token t ON t.id = p.token"
            " WHERE p.principal = ? AND t.revoked_at IS NULL"
            " AND (t.expires_at IS NULL OR t.expires_at > ?)",
            (principal_id, utc_now()),
        ).fetchall()
        return {str(r[0]) for r in rows if str(r[1]) in self._rp_ids}

    @staticmethod
    def has_any(conn: sqlite3.Connection, principal_id: str) -> bool:
        """Whether the person has a passkey or password at all, working or not. For what gets
        stricter with a method: a mail outage or a moved address must not loosen it."""
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM passkey WHERE principal = ?)"
            " OR EXISTS (SELECT 1 FROM person_password WHERE principal = ?)",
            (principal_id, principal_id),
        ).fetchone()
        return bool(row[0])

    @staticmethod
    def drop_pending(conn: sqlite3.Connection, principal_id: str) -> None:
        """Forget half-finished setups: called with the person's first method, so nothing a
        weaker session started is finished later."""
        conn.execute("DELETE FROM totp_setup WHERE principal = ?", (principal_id,))
        conn.execute(
            "UPDATE person_email SET pending = NULL, pending_code = NULL,"
            " pending_expires = NULL, pending_tries = 0 WHERE principal = ?",
            (principal_id,),
        )

    def password(self, conn: sqlite3.Connection, principal_id: str, mail: bool) -> bool:
        """Whether the person has a password and a second step for it (mail only counts when
        the server sends mail)."""
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM person_totp WHERE principal = pw.principal),"
            " EXISTS (SELECT 1 FROM person_email WHERE principal = pw.principal"
            " AND address IS NOT NULL AND confirmed_at IS NOT NULL)"
            " FROM person_password pw WHERE pw.principal = ?",
            (principal_id,),
        ).fetchone()
        return row is not None and bool(row[0] or (row[1] and mail))
