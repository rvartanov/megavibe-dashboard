"""Storage on the core store: observations, the state per check and incidents.

Every table is prefixed ``monitoring_``. The schema is a core :class:`Schema`; migrations
only add. The app assembly registers it with the other schemas, so one database holds
everything and an action commits together with its audit entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from mvd.core.storage import Migration, Schema, Store
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.rules import CheckState

SCHEMA = Schema(
    "monitoring",
    (
        Migration(
            1,
            "observations, check state and incidents",
            (
                """CREATE TABLE monitoring_observation (
                    id          INTEGER PRIMARY KEY,
                    check_id    TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    status      TEXT NOT NULL,
                    body        TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX monitoring_observation_check_time"
                " ON monitoring_observation (check_id, observed_at)",
                """CREATE TABLE monitoring_check_state (
                    check_id        TEXT PRIMARY KEY,
                    bad_streak      INTEGER NOT NULL,
                    good_streak     INTEGER NOT NULL,
                    incident_open   INTEGER NOT NULL,
                    incident_status TEXT NOT NULL,
                    last_notified   TEXT
                ) STRICT""",
                """CREATE TABLE monitoring_incident (
                    id           INTEGER PRIMARY KEY,
                    check_id     TEXT NOT NULL,
                    system_id    TEXT NOT NULL,
                    severity     INTEGER NOT NULL,
                    opened_at    TEXT NOT NULL,
                    closed_at    TEXT,
                    status       TEXT NOT NULL,
                    closed_by    TEXT,
                    close_reason TEXT
                ) STRICT""",
                "CREATE INDEX monitoring_incident_open"
                " ON monitoring_incident (check_id) WHERE closed_at IS NULL",
            ),
        ),
    ),
)


def ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class Incident:
    id: int
    check_id: str
    system_id: str
    severity: int
    opened_at: str
    closed_at: str | None
    status: Status
    closed_by: str | None
    close_reason: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "check": self.check_id,
            "system": self.system_id,
            "severity": self.severity,
            "status": self.status.value,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "closed_by": self.closed_by,
            "close_reason": self.close_reason,
        }


_INCIDENT_COLUMNS = (
    "id, check_id, system_id, severity, opened_at, closed_at, status, closed_by, close_reason"
)


def _incident(row: tuple[Any, ...]) -> Incident:
    return Incident(
        id=int(row[0]),
        check_id=str(row[1]),
        system_id=str(row[2]),
        severity=int(row[3]),
        opened_at=str(row[4]),
        closed_at=None if row[5] is None else str(row[5]),
        status=Status(row[6]),
        closed_by=row[7],
        close_reason=row[8],
    )


class Ledger:
    """The monitoring tables in one core store. Writers join an open transaction."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the monitoring schema")
        self._store = store

    def add_observation(self, check_id: str, obs: Observation) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_observation (check_id, observed_at, status, body)"
                " VALUES (?, ?, ?, ?)",
                (check_id, ts(obs.observed_at), obs.status.value, json.dumps(obs.to_dict())),
            )

    def latest(self, check_id: str) -> Observation | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT body FROM monitoring_observation WHERE check_id = ?"
                " ORDER BY observed_at DESC, id DESC LIMIT 1",
                (check_id,),
            ).fetchone()
        return None if row is None else Observation.from_dict(json.loads(row[0]))

    def state(self, check_id: str) -> CheckState:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT bad_streak, good_streak, incident_open, incident_status, last_notified"
                " FROM monitoring_check_state WHERE check_id = ?",
                (check_id,),
            ).fetchone()
        if row is None:
            return CheckState()
        return CheckState(
            bad_streak=row[0],
            good_streak=row[1],
            incident_open=bool(row[2]),
            incident_status=Status(row[3]),
            last_notified=None if row[4] is None else datetime.fromisoformat(row[4]),
        )

    def save_state(self, check_id: str, state: CheckState) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_check_state VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (check_id) DO UPDATE SET"
                " bad_streak = excluded.bad_streak, good_streak = excluded.good_streak,"
                " incident_open = excluded.incident_open,"
                " incident_status = excluded.incident_status,"
                " last_notified = excluded.last_notified",
                (
                    check_id,
                    state.bad_streak,
                    state.good_streak,
                    int(state.incident_open),
                    state.incident_status.value,
                    None if state.last_notified is None else ts(state.last_notified),
                ),
            )

    def open_incident(
        self, check_id: str, system_id: str, severity: int, status: Status, at: datetime
    ) -> int:
        with self._store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO monitoring_incident (check_id, system_id, severity, opened_at, status)"
                " VALUES (?, ?, ?, ?, ?)",
                (check_id, system_id, severity, ts(at), status.value),
            )
            return int(cursor.lastrowid or 0)

    def update_incident(self, check_id: str, status: Status) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE monitoring_incident SET status = ?"
                " WHERE check_id = ? AND closed_at IS NULL",
                (status.value, check_id),
            )

    def close_incident(
        self,
        check_id: str,
        at: datetime,
        *,
        by: str | None = None,
        reason: str | None = None,
    ) -> Incident | None:
        """Close the open incident of a check; returns it as closed, or None."""
        with self._store.transaction() as conn:
            row = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident"  # noqa: S608
                " WHERE check_id = ? AND closed_at IS NULL",
                (check_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE monitoring_incident SET closed_at = ?, closed_by = ?, close_reason = ?"
                " WHERE id = ?",
                (ts(at), by, reason, row[0]),
            )
        return _incident((*row[:5], ts(at), *row[6:7], by, reason))

    def open_incident_of(self, check_id: str) -> Incident | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident"  # noqa: S608
                " WHERE check_id = ? AND closed_at IS NULL",
                (check_id,),
            ).fetchone()
        return None if row is None else _incident(row)

    def incident(self, incident_id: int) -> Incident | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident WHERE id = ?",  # noqa: S608
                (incident_id,),
            ).fetchone()
        return None if row is None else _incident(row)

    def open_incidents(self) -> list[Incident]:
        return self.incidents("open", 1000)

    def incidents(self, which: str, limit: int) -> list[Incident]:
        """Incidents newest first; ``which`` is ``open``, ``closed`` or ``all``."""
        where = {
            "open": "WHERE closed_at IS NULL",
            "closed": "WHERE closed_at IS NOT NULL",
            "all": "",
        }[which]
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident {where}"  # noqa: S608
                " ORDER BY opened_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_incident(r) for r in rows]

    def prune(self, before: datetime) -> int:
        """Drop observations older than ``before``, but always keep the latest per check."""
        with self._store.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM monitoring_observation WHERE observed_at < ? AND id NOT IN"
                " (SELECT MAX(id) FROM monitoring_observation GROUP BY check_id)",
                (ts(before),),
            )
            return int(cursor.rowcount)

    def reset_notice(self, check_id: str) -> None:
        """Forget when a check was last announced, so the next run announces it again."""
        state = self.state(check_id)
        if state.last_notified is not None:
            self.save_state(check_id, replace(state, last_notified=None))
