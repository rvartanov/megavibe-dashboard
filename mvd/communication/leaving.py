"""What conversations hold of an agent that is removed (:mod:`mvd.core.removal`): its place in
them, its old hub keys, and what waits for it. Its messages stay under its name."""

from __future__ import annotations

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.removal import Leaving
from mvd.core.storage import Store, utc_now

_GOES = {
    "conversations": "SELECT COUNT(*) FROM comm_member WHERE principal = :id",
    "hub_keys": "SELECT COUNT(*) FROM comm_hub_token WHERE principal = :id"
    " AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > :now)",
    "requests": "SELECT COUNT(*) FROM comm_request WHERE (asker = :id OR worker = :id)"
    " AND status = 'pending' AND closed_at IS NULL AND expires_at > :now",
    "permissions": "SELECT COUNT(*) FROM comm_request_rule WHERE (asker = :id OR worker = :id)"
    " AND ended_at IS NULL AND ends_at > :now",
}
_CLEAR = (
    "DELETE FROM comm_member WHERE principal = :id",
    "DELETE FROM comm_mute WHERE who = :id OR sender = :id",
    "DELETE FROM comm_stopped WHERE sender = :id",
    "UPDATE comm_hub_token SET revoked_at = :now WHERE principal = :id AND revoked_at IS NULL",
    # Nobody can answer these any more: off the person's list, and never a yes.
    "UPDATE comm_request SET closed_at = :now, closed_how = 'withdrawn',"
    " closed_note = 'agent removed' WHERE (asker = :id OR worker = :id)"
    " AND status = 'pending' AND closed_at IS NULL",
    "UPDATE comm_request_rule SET ended_at = :now WHERE (asker = :id OR worker = :id)"
    " AND ended_at IS NULL",
)


def leaving(core: Core) -> Leaving:
    store: Store = core.store

    def goes(agent: str) -> dict[str, int]:
        values = {"id": agent, "now": utc_now()}
        with store.reading() as conn:
            return {k: int(conn.execute(q, values).fetchone()[0]) for k, q in _GOES.items()}

    def stays(agent: str) -> dict[str, int]:
        with store.reading() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM comm_message WHERE author = ?", (agent,)
            ).fetchone()
        return {"messages": int(row[0])}

    def clear(agent: str, by: Principal) -> None:
        with store.unit() as conn:
            for sql in _CLEAR:
                conn.execute(sql, {"id": agent, "now": utc_now()})

    return Leaving(goes=goes, stays=stays, clear=clear)
