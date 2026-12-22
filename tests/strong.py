"""A synthetic passkey for a browser session a test started with a token."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from mvd.core.context import Core
from mvd.core.sessions import COOKIE


def make_strong(core: Core, browser: TestClient) -> None:
    """The browser's session now counts as one its person started with a passkey."""
    sid = browser.cookies.get(COOKIE)
    assert sid is not None
    with core.store.transaction() as conn:
        row = conn.execute(
            "SELECT s.token, t.principal FROM web_session s JOIN token t ON t.id = s.token"
            " WHERE s.hash = ?",
            (hashlib.sha256(sid.encode()).hexdigest(),),
        ).fetchone()
        token, person = str(row[0]), str(row[1])
        conn.execute(
            "INSERT OR IGNORE INTO passkey (id, principal, credential_id, public_key,"
            " user_handle, rp_id, name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            ("pk_" + token, person, "cred-" + token, token),
        )
    live = core.sessions.lookup(sid)
    assert live is not None
    assert live.by_passkey
