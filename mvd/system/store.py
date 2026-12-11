"""Storage on the core store: the routes with one rollback point, domains and the status.

Every table is prefixed ``system_``. The schema is a core :class:`Schema`; migrations only
add. ``system_state`` holds two slots: ``current`` (the routes that are applied) and
``previous`` (the one rollback point). Writers join an open transaction, so a change commits
together with its audit entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.system import model
from mvd.system.errors import RouteError, StateError

SCHEMA = Schema(
    "system",
    (
        Migration(
            1,
            "routes with a rollback point, domains and status",
            (
                """CREATE TABLE system_state (
                    slot     TEXT PRIMARY KEY CHECK (slot IN ('current', 'previous')),
                    revision INTEGER NOT NULL,
                    body     TEXT NOT NULL,
                    saved_at TEXT NOT NULL,
                    saved_by TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE system_domain (
                    domain TEXT PRIMARY KEY,
                    mode   TEXT NOT NULL CHECK (mode IN ('existing', 'new')),
                    status TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE system_status (
                    id            INTEGER PRIMARY KEY CHECK (id = 1),
                    last_ok       INTEGER,
                    last_at       TEXT,
                    last_error    TEXT,
                    frozen_reason TEXT
                ) STRICT""",
            ),
        ),
    ),
)


@dataclass(frozen=True)
class Status:
    """The outcome of the last apply and whether changes are paused."""

    last_ok: bool | None = None
    last_at: str | None = None
    last_error: str | None = None
    frozen_reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "last_ok": self.last_ok,
            "last_at": self.last_at,
            "last_error": self.last_error,
            "frozen": self.frozen_reason is not None,
        }


def _state(row: tuple[Any, ...] | None) -> model.State | None:
    if row is None:
        return None
    routes = tuple(model.Route(**item) for item in json.loads(row[1]))
    return model.State(int(row[0]), routes)


class Ledger:
    """The system tables in one core store."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the system schema")
        self._store = store

    # -- routes ---------------------------------------------------------------------------

    def _slot(self, slot: str) -> model.State | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT revision, body FROM system_state WHERE slot = ?", (slot,)
            ).fetchone()
        return _state(row)

    def current(self) -> model.State:
        return self._slot("current") or model.State()

    def previous(self) -> model.State | None:
        return self._slot("previous")

    def commit(self, new: model.State, by: str) -> None:
        """Make ``new`` the current routes and keep the replaced ones as the rollback point.

        Refused when the current revision is not the one ``new`` was made from, so two
        writers never overwrite each other.
        """
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT revision, body, saved_at, saved_by FROM system_state WHERE slot = 'current'"
            ).fetchone()
            have = 0 if row is None else int(row[0])
            if have != new.revision - 1:
                raise StateError("stale")
            if row is not None:
                conn.execute(
                    "INSERT INTO system_state (slot, revision, body, saved_at, saved_by)"
                    " VALUES ('previous', ?, ?, ?, ?) ON CONFLICT (slot) DO UPDATE SET"
                    " revision = excluded.revision, body = excluded.body,"
                    " saved_at = excluded.saved_at, saved_by = excluded.saved_by",
                    tuple(row),
                )
            body = json.dumps([r.stored() for r in new.routes], sort_keys=True)
            conn.execute(
                "INSERT INTO system_state (slot, revision, body, saved_at, saved_by)"
                " VALUES ('current', ?, ?, ?, ?) ON CONFLICT (slot) DO UPDATE SET"
                " revision = excluded.revision, body = excluded.body,"
                " saved_at = excluded.saved_at, saved_by = excluded.saved_by",
                (new.revision, body, utc_now(), by),
            )

    # -- domains --------------------------------------------------------------------------

    def domains(self) -> list[dict[str, str]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT domain, mode, status FROM system_domain ORDER BY domain"
            ).fetchall()
        return [{"domain": r[0], "mode": r[1], "status": r[2]} for r in rows]

    def save_domain(self, name: str, mode: str) -> dict[str, str]:
        name = model.host(name)
        if mode not in model.DOMAIN_MODES:
            raise RouteError("domain_mode_invalid")
        status = "existing" if mode == "existing" else "registrar_needed"
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO system_domain (domain, mode, status) VALUES (?, ?, ?)"
                " ON CONFLICT (domain) DO UPDATE SET mode = excluded.mode,"
                " status = excluded.status",
                (name, mode, status),
            )
        return {"domain": name, "mode": mode, "status": status}

    def remove_domain(self, name: str) -> None:
        name = model.host(name)
        used = any(r.domain == name for r in self.current().routes)
        with self._store.transaction() as conn:
            if used:
                raise RouteError("domain_in_use")
            if conn.execute("DELETE FROM system_domain WHERE domain = ?", (name,)).rowcount == 0:
                raise RouteError("domain_unknown")

    # -- status ---------------------------------------------------------------------------

    def status(self) -> Status:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT last_ok, last_at, last_error, frozen_reason FROM system_status WHERE id = 1"
            ).fetchone()
        if row is None:
            return Status()
        return Status(None if row[0] is None else bool(row[0]), row[1], row[2], row[3])

    def record_apply(self, ok: bool, error: str | None = None) -> None:
        with self._store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO system_status (id) VALUES (1)")
            conn.execute(
                "UPDATE system_status SET last_ok = ?, last_at = ?, last_error = ? WHERE id = 1",
                (int(ok), utc_now(), error),
            )

    def set_frozen(self, reason: str | None) -> None:
        with self._store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO system_status (id) VALUES (1)")
            conn.execute("UPDATE system_status SET frozen_reason = ? WHERE id = 1", (reason,))
