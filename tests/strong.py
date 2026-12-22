"""A synthetic passkey for a browser session a test started with a token."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from mvd.core.context import Core
from mvd.core.sessions import COOKIE


def _add_passkey(core: Core, sid: str) -> None:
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


def make_strong(core: Core, browser: TestClient) -> None:
    """The browser's session now counts as one its person started with a passkey."""
    sid = browser.cookies.get(COOKIE)
    assert sid is not None
    _add_passkey(core, sid)


def strong_headers(core: Core, token: str) -> dict[str, str]:
    """The headers of a fresh browser session its person started with a passkey, for a client
    without cookies of its own; ``token`` is that person's token."""
    sid = core.sessions.start_with_token(token)[0]
    _add_passkey(core, sid)
    origins = core.origins.all()
    return {"Cookie": f"{COOKIE}={sid}", "Origin": origins[0] if origins else "http://testserver"}
