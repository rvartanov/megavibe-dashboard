"""Storage on the core store: observations, the state per check and incidents.

Every table is prefixed ``monitoring_``. The schema is a core :class:`Schema`; migrations
only add. The app assembly registers it with the other schemas, so one database holds
everything and an action commits together with its audit entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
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
        Migration(
            2,
            "generated flag, receipt time and the notice outbox",
            (
                "ALTER TABLE monitoring_observation"
                " ADD COLUMN generated INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE monitoring_observation ADD COLUMN received_at TEXT",
                # Rows the domain made itself before the flag existed.
                "UPDATE monitoring_observation SET generated = 1"
                " WHERE json_extract(body, '$.source') IN"
                " ('monitoring.silence', 'argos.silence', 'monitoring.http', 'monitoring.tls',"
                " 'monitoring.domain', 'monitoring.dns')",
                """CREATE TABLE monitoring_notice (
                    id         INTEGER PRIMARY KEY,
                    check_id   TEXT NOT NULL,
                    incident_id INTEGER,
                    kind       TEXT NOT NULL,
                    severity   INTEGER NOT NULL,
                    status     TEXT NOT NULL,
                    summary_en TEXT NOT NULL,
                    summary_nl TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    claimed_at TEXT,
                    sent_at    TEXT
                ) STRICT""",
                "CREATE INDEX monitoring_notice_pending"
                " ON monitoring_notice (id) WHERE sent_at IS NULL",
            ),
        ),
        Migration(
            3,
            "day counts per check for the uptime history; the status an incident opened with",
            (
                # A count per check, UTC day and status, kept much longer than the
                # observations; filled from the observations that are still there.
                """CREATE TABLE monitoring_daily (
                    check_id TEXT NOT NULL,
                    day      TEXT NOT NULL,
                    status   TEXT NOT NULL,
                    n        INTEGER NOT NULL,
                    PRIMARY KEY (check_id, day, status)
                ) STRICT, WITHOUT ROWID""",
                "INSERT INTO monitoring_daily (check_id, day, status, n)"
                " SELECT check_id, substr(observed_at, 1, 10), status, COUNT(*)"
                " FROM monitoring_observation"
                " GROUP BY check_id, substr(observed_at, 1, 10), status",
                "CREATE INDEX monitoring_incident_opened ON monitoring_incident (opened_at)",
                # ``status`` follows an incident as it worsens; the timeline shows how it
                # began. Older incidents only know their latest status.
                "ALTER TABLE monitoring_incident ADD COLUMN opened_status TEXT",
                "UPDATE monitoring_incident SET opened_status = status",
            ),
        ),
        Migration(
            4,
            "the runner's heartbeat",
            (
                # One row: when the scheduled run last went through, whether or not a check
                # was due. Measurement age cannot tell a stopped runner from slow checks.
                """CREATE TABLE monitoring_runner (
                    id      INTEGER PRIMARY KEY CHECK (id = 1),
                    beat_at TEXT NOT NULL
                ) STRICT""",
                # A notice finished while no mail was set up: nobody was told. The page must
                # not say "mailed" for it.
                "ALTER TABLE monitoring_notice ADD COLUMN dropped INTEGER NOT NULL DEFAULT 0",
                # What was wrong, kept on the incident: observations are pruned after 30
                # days, the incident and its story stay.
                "ALTER TABLE monitoring_incident ADD COLUMN bad_en TEXT",
                "ALTER TABLE monitoring_incident ADD COLUMN bad_nl TEXT",
            ),
        ),
        Migration(
            5,
            "the registry: systems and checks",
            (
                # The same fields as the registry file. A file may name a child before its
                # parent, so the parent is checked when the transaction ends.
                """CREATE TABLE monitoring_system (
                    id     TEXT PRIMARY KEY,
                    kind   TEXT NOT NULL,
                    name   TEXT NOT NULL,
                    parent TEXT REFERENCES monitoring_system (id)
                           DEFERRABLE INITIALLY DEFERRED
                ) STRICT""",
                # ``settings`` is a JSON object: the settings of the monitor type, so a new
                # type needs no migration. ``via`` is the machine that measures (#54);
                # ``paused_until`` is not used yet.
                """CREATE TABLE monitoring_check (
                    id               TEXT PRIMARY KEY,
                    system           TEXT NOT NULL REFERENCES monitoring_system (id),
                    type             TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    severity         INTEGER NOT NULL,
                    settings         TEXT NOT NULL,
                    via              TEXT,
                    paused_until     TEXT
                ) STRICT""",
                "CREATE INDEX monitoring_check_system ON monitoring_check (system)",
                # One row once the database decides what is watched, instead of the file.
                """CREATE TABLE monitoring_registry (
                    id    INTEGER PRIMARY KEY CHECK (id = 1),
                    since TEXT NOT NULL,
                    by    TEXT NOT NULL
                ) STRICT""",
                # The digest of the registry that the last scheduled run used, so an import
                # of another file is noticed. Empty for a run of an older version.
                "ALTER TABLE monitoring_runner ADD COLUMN registry TEXT",
            ),
        ),
        Migration(
            6,
            "the visitors of the public sites, per site and day",
            (
                # Totals only, as the machine counted them (``mvd.core.visits``).
                """CREATE TABLE monitoring_visits (
                    machine     TEXT NOT NULL,
                    site        TEXT NOT NULL,
                    day         TEXT NOT NULL,
                    visitors    INTEGER NOT NULL,
                    views       INTEGER NOT NULL,
                    downloads   INTEGER NOT NULL,
                    bots        INTEGER NOT NULL,
                    own         INTEGER NOT NULL,
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (site, day, machine)
                ) STRICT, WITHOUT ROWID""",
                "CREATE INDEX monitoring_visits_day ON monitoring_visits (day)",
                """CREATE TABLE monitoring_visits_top (
                    machine TEXT NOT NULL,
                    site    TEXT NOT NULL,
                    day     TEXT NOT NULL,
                    kind    TEXT NOT NULL,
                    name    TEXT NOT NULL,
                    n       INTEGER NOT NULL,
                    PRIMARY KEY (site, kind, day, machine, name)
                ) STRICT, WITHOUT ROWID""",
            ),
        ),
        Migration(
            7,
            "the devices at home, found by the agent of a machine",
            (
                # ``since`` stays NULL for a phone or another personal device: only the last
                # time it was seen is kept.
                """CREATE TABLE monitoring_device (
                    id        TEXT PRIMARY KEY,
                    machine   TEXT NOT NULL,
                    address   TEXT NOT NULL,
                    heard     TEXT,
                    name      TEXT,
                    kind      TEXT,
                    added     INTEGER NOT NULL DEFAULT 0,
                    last_seen TEXT NOT NULL,
                    since     TEXT,
                    check_id  TEXT
                ) STRICT""",
                """CREATE TABLE monitoring_device_mac (
                    mac    TEXT PRIMARY KEY,
                    device TEXT NOT NULL
                ) STRICT, WITHOUT ROWID""",
                "CREATE INDEX monitoring_device_mac_device ON monitoring_device_mac (device)",
                # Every check a device ever had, to erase what they measured.
                """CREATE TABLE monitoring_device_check (
                    check_id TEXT PRIMARY KEY,
                    device   TEXT NOT NULL,
                    system   TEXT NOT NULL
                ) STRICT, WITHOUT ROWID""",
            ),
        ),
        Migration(
            8,
            "when MVD last measured something itself, without reading the whole history",
            (
                "CREATE INDEX monitoring_observation_generated"
                " ON monitoring_observation (observed_at) WHERE generated = 1",
            ),
        ),
    ),
)


def ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


# A clock may run a little ahead; more than this is a clock fault, not a fact.
MAX_CLOCK_SKEW = timedelta(seconds=300)
# How many rows show whether the newest ones were stored by a clock that ran ahead: more than
# a check gives in twice that time.
LOOK_BACK = 50
MOST_OPEN = 1000  # open incidents read at once

RECOVERY_ACTOR = "monitoring"
"""Who closes an incident when its check recovers; any other closer closed it by hand."""


# Not a result that an agent sent afterwards: it is history, and tells nothing about an
# incident. It has no time of receipt, while the check does have results with one.
NOT_LATE = (
    " AND (received_at IS NOT NULL OR generated = 1 OR NOT EXISTS (SELECT 1 FROM"
    " monitoring_observation AS r WHERE r.check_id = monitoring_observation.check_id"
    " AND r.received_at IS NOT NULL))"
)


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
    opened_status: Status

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
    "id, check_id, system_id, severity, opened_at, closed_at, status, closed_by, close_reason,"
    " opened_status"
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
        opened_status=Status(row[9] or row[6]),
    )


# The source of a note that the settings of a pull check changed: it is due at once.
CHANGED = "monitoring.changed"


@dataclass(frozen=True)
class Notice:
    """One queued notice: an incident event (``opened``, ``worsened``, ``recovered``) or a
    ``reminder`` that an incident is still open."""

    id: int
    check_id: str
    incident_id: int | None
    kind: str
    severity: int
    status: Status
    summary_en: str
    summary_nl: str
    created_at: datetime


_NOTICE_COLUMNS = (
    "id, check_id, incident_id, kind, severity, status, summary_en, summary_nl, created_at"
)


def _notice(row: tuple[Any, ...]) -> Notice:
    return Notice(
        id=int(row[0]),
        check_id=str(row[1]),
        incident_id=None if row[2] is None else int(row[2]),
        kind=str(row[3]),
        severity=int(row[4]),
        status=Status(row[5]),
        summary_en=str(row[6]),
        summary_nl=str(row[7]),
        created_at=datetime.fromisoformat(row[8]),
    )


class Ledger:
    """The monitoring tables in one core store. Writers join an open transaction."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the monitoring schema")
        self._store = store

    def note_change(self, check_id: str, note: Observation) -> None:
        """Put a note of changed settings (source :data:`CHANGED`) over the last reading. It
        is no measurement: it counts for no day and is left out of the history."""
        last = self.latest(check_id, note.observed_at)
        if last is not None and last.source != CHANGED:
            self.add_observation(check_id, note, count=False)

    def add_observation(
        self,
        check_id: str,
        obs: Observation,
        received_at: datetime | None = None,
        *,
        count: bool = True,
    ) -> None:
        """Store an observation with the moment the domain received it (the sender's own
        date is only what the sender claims)."""
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_observation"
                " (check_id, observed_at, status, body, generated, received_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    check_id,
                    ts(obs.observed_at),
                    obs.status.value,
                    json.dumps(obs.to_dict()),
                    int(obs.generated),
                    None if received_at is None else ts(received_at),
                ),
            )
            if not count:
                return
            conn.execute(
                "INSERT INTO monitoring_daily (check_id, day, status, n) VALUES (?, ?, ?, 1)"
                " ON CONFLICT (check_id, day, status) DO UPDATE SET n = n + 1",
                (check_id, ts(obs.observed_at)[:10], obs.status.value),
            )

    def latest(self, check_id: str, now: datetime | None = None) -> Observation | None:
        """The last observation of a check; with ``now`` not one that was stored while the
        clock of this machine ran ahead: that would put off the next one. It lies in the
        future, or a row that came in later was received before its time."""
        until = "9" if now is None else ts(now + MAX_CLOCK_SKEW)
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, observed_at, received_at, body, generated"
                " FROM monitoring_observation WHERE check_id = ? AND observed_at <= ?"
                " ORDER BY observed_at DESC, id DESC LIMIT ?",
                (check_id, until, 1 if now is None else LOOK_BACK),
            ).fetchall()
        for row in rows:
            # A late result of an agent has no moment of receipt: it says nothing about the clock.
            if not any(later[0] > row[0] and (later[2] or "9") < row[1] for later in rows):
                found = Observation.from_dict(json.loads(row[3]))
                return replace(found, generated=bool(row[4]))
        return None  # no rows: the one that was stored last is never passed over

    def knows(self, check_id: str) -> bool:
        """Whether anything is kept about a check, also one that is no longer there."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM monitoring_daily WHERE check_id = :id)"
                " OR EXISTS (SELECT 1 FROM monitoring_observation WHERE check_id = :id)"
                " OR EXISTS (SELECT 1 FROM monitoring_incident WHERE check_id = :id)",
                {"id": check_id},
            ).fetchone()
        return bool(row[0])

    def last_received(self, check_id: str, since: datetime, now: datetime) -> datetime | None:
        """When the domain last received an observation of a check, if that was after ``since``.

        Read backwards from the newest row to the first one received before ``since``: this is
        asked for every report, and a check keeps a month of rows."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT MAX(received_at) FROM monitoring_observation WHERE +check_id = :check"
                " AND generated = 0 AND received_at > :since AND received_at <= :now"
                " AND id > COALESCE((SELECT id FROM monitoring_observation"
                " WHERE received_at <= :since ORDER BY id DESC LIMIT 1), 0)",
                {"check": check_id, "since": ts(since), "now": ts(now)},
            ).fetchone()
        return None if row[0] is None else datetime.fromisoformat(row[0])

    def silent_at(
        self, check_id: str, at: datetime, silence: timedelta, distance: timedelta
    ) -> bool:
        """Whether ``at`` lies between two received observations more than ``silence`` apart,
        with no measurement within ``distance`` of it."""
        received = (
            "SELECT observed_at FROM monitoring_observation WHERE check_id = ?"
            " AND generated = 0 AND received_at IS NOT NULL AND observed_at"
        )
        with self._store.reading() as conn:
            near = conn.execute(
                "SELECT 1 FROM monitoring_observation WHERE check_id = ? AND generated = 0"
                " AND observed_at > ? AND observed_at < ? LIMIT 1",
                (check_id, ts(at - distance), ts(at + distance)),
            ).fetchone()
            if near is not None:
                return False
            before = conn.execute(
                received + " <= ? ORDER BY observed_at DESC LIMIT 1", (check_id, ts(at))
            ).fetchone()
            after = conn.execute(
                received + " > ? ORDER BY observed_at LIMIT 1", (check_id, ts(at))
            ).fetchone()
        if before is None or after is None:
            return False
        return datetime.fromisoformat(after[0]) - datetime.fromisoformat(before[0]) > silence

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
                "INSERT INTO monitoring_incident"
                " (check_id, system_id, severity, opened_at, status, opened_status)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (check_id, system_id, severity, ts(at), status.value, status.value),
            )
            return int(cursor.lastrowid or 0)

    def note_bad(self, check_id: str, obs: Observation) -> None:
        """Keep a bad reading's text on the check's open incident."""
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE monitoring_incident SET bad_en = ?, bad_nl = ?"
                " WHERE check_id = ? AND closed_at IS NULL",
                (obs.summary_en, obs.summary_nl, check_id),
            )

    def bad_text(self, incident_id: int) -> tuple[str, str] | None:
        """The last bad reading's text kept on an incident, if any."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT bad_en, bad_nl FROM monitoring_incident WHERE id = ?", (incident_id,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return str(row[0]), str(row[1] or row[0])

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
        return _incident((*row[:5], ts(at), row[6], by, reason, *row[9:]))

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
        return self.incidents("open", MOST_OPEN)

    def incidents(self, which: str, limit: int) -> list[Incident]:
        """Incidents newest first; ``which`` is ``open``, ``closed`` or ``all``. Closed ones
        come by when they ended, so a long problem that ended today is among the first."""
        where = {
            "open": "WHERE closed_at IS NULL",
            "closed": "WHERE closed_at IS NOT NULL",
            "all": "",
        }[which]
        order = "closed_at DESC, id DESC" if which == "closed" else "opened_at DESC, id DESC"
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident {where}"  # noqa: S608
                f" ORDER BY {order} LIMIT ?",
                (limit,),
            ).fetchall()
        return [_incident(r) for r in rows]

    def prune(self, before: datetime) -> int:
        """Drop observations older than ``before``, but always keep the latest per check."""
        with self._store.transaction() as conn:
            cursor = conn.execute(
                # Per check, along the index on its time: this runs every minute, and all rows
                # together are millions.
                "DELETE FROM monitoring_observation WHERE id IN ("
                "WITH RECURSIVE known (check_id) AS ("
                " SELECT MIN(check_id) FROM monitoring_observation UNION ALL"
                " SELECT (SELECT MIN(check_id) FROM monitoring_observation"
                " WHERE check_id > known.check_id) FROM known WHERE known.check_id IS NOT NULL)"
                " SELECT old.id FROM known CROSS JOIN monitoring_observation AS old"
                " ON old.check_id = known.check_id AND old.observed_at < ?"
                # Newest by its own time: a late result is stored after a newer one.
                " WHERE EXISTS (SELECT 1 FROM monitoring_observation AS newer"
                " WHERE newer.check_id = old.check_id"
                " AND (newer.observed_at, newer.id) > (old.observed_at, old.id)))",
                (ts(before),),
            )
            return int(cursor.rowcount)

    def forget(self, check_id: str) -> None:
        """Everything that was measured for a removed check, with its incidents and notices."""
        with self._store.transaction() as conn:
            for table in ("observation", "check_state", "incident", "notice", "daily"):
                conn.execute(
                    f"DELETE FROM monitoring_{table} WHERE check_id = ?",  # noqa: S608 - fixed names
                    (check_id,),
                )

    # -- history -------------------------------------------------------------------

    def daily(self, check_ids: list[str], since: datetime) -> dict[str, dict[str, int]]:
        """Counts per UTC day (``YYYY-MM-DD``) and status from ``since``'s day on, summed
        over the checks."""
        out: dict[str, dict[str, int]] = {}
        if not check_ids:
            return out
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT day, status, SUM(n) FROM monitoring_daily WHERE check_id IN"
                " (SELECT value FROM json_each(?)) AND day >= ? GROUP BY day, status",
                (json.dumps(check_ids), ts(since)[:10]),
            ).fetchall()
        for day, status, n in rows:
            out.setdefault(str(day), {})[str(status)] = int(n)
        return out

    def since(
        self, check_ids: list[str], since: datetime, limit: int
    ) -> list[tuple[str, Observation]]:
        """Observations of these checks from ``since`` on, newest first."""
        if not check_ids:
            return []
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT check_id, body, generated FROM monitoring_observation WHERE check_id IN"
                " (SELECT value FROM json_each(?)) AND observed_at >= ?"
                " AND json_extract(body, '$.source') <> ?"
                " ORDER BY observed_at DESC, id DESC LIMIT ?",
                (json.dumps(check_ids), ts(since), CHANGED, limit),
            ).fetchall()
        return [
            (str(r[0]), replace(Observation.from_dict(json.loads(r[1])), generated=bool(r[2])))
            for r in rows
        ]

    def incidents_since(self, since: datetime) -> list[Incident]:
        """Incidents opened or closed from ``since`` on, newest opening first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_INCIDENT_COLUMNS} FROM monitoring_incident"  # noqa: S608
                " WHERE opened_at >= ? OR closed_at >= ? ORDER BY opened_at DESC, id DESC",
                (ts(since), ts(since)),
            ).fetchall()
        return [_incident(r) for r in rows]

    def prune_daily(self, before: datetime) -> int:
        """Drop day counts of days before ``before``'s day."""
        with self._store.transaction() as conn:
            cursor = conn.execute("DELETE FROM monitoring_daily WHERE day < ?", (ts(before)[:10],))
            return int(cursor.rowcount)

    # -- the notice outbox ----------------------------------------------------------

    def add_notice(
        self,
        check_id: str,
        incident_id: int | None,
        kind: str,
        severity: int,
        obs: Observation,
        at: datetime,
    ) -> None:
        """Queue a notice. Call it in the transaction that changes the incident, so a notice
        is never lost to quiet hours or a mail failure and never queued for a change that
        was rolled back."""
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_notice (check_id, incident_id, kind, severity, status,"
                " summary_en, summary_nl, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    check_id,
                    incident_id,
                    kind,
                    severity,
                    obs.status.value,
                    obs.summary_en,
                    obs.summary_nl,
                    ts(at),
                ),
            )

    def pending_notices(self, check_id: str | None = None) -> list[Notice]:
        """Notices not sent yet, oldest first (claimed ones included)."""
        where = "" if check_id is None else " AND check_id = ?"
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_NOTICE_COLUMNS} FROM monitoring_notice"  # noqa: S608
                f" WHERE sent_at IS NULL{where} ORDER BY id",
                () if check_id is None else (check_id,),
            ).fetchall()
        return [_notice(r) for r in rows]

    def claim_notices(self, ids: list[int], at: datetime, stale_after: timedelta) -> list[int]:
        """Take notices for sending. Only notices that are unsent and not claimed by someone
        else (or claimed longer ago than ``stale_after``, or by a clock that ran ahead) are
        taken; the rest of the ids are left out of the answer, so two senders never mail the
        same notice."""
        taken = []
        with self._store.transaction() as conn:
            for notice_id in ids:
                cursor = conn.execute(
                    "UPDATE monitoring_notice SET claimed_at = ? WHERE id = ? AND sent_at IS NULL"
                    " AND (claimed_at IS NULL OR claimed_at < ? OR claimed_at > ?)",
                    (ts(at), notice_id, ts(at - stale_after), ts(at + stale_after)),
                )
                if cursor.rowcount:
                    taken.append(notice_id)
        return taken

    def finish_notices(
        self, ids: list[int], at: datetime, *, sent: bool, dropped: bool = False
    ) -> None:
        """Mark claimed notices as sent (or, with ``dropped``, as done without any mail), or
        give the claim back so the next run retries. This touches the notice rows only,
        never the state of a check or an incident."""
        with self._store.transaction() as conn:
            for notice_id in ids:
                if sent:
                    conn.execute(
                        "UPDATE monitoring_notice SET sent_at = ?, dropped = ?"
                        " WHERE id = ? AND sent_at IS NULL",
                        (ts(at), int(dropped), notice_id),
                    )
                else:
                    conn.execute(
                        "UPDATE monitoring_notice SET claimed_at = NULL WHERE id = ?"
                        " AND sent_at IS NULL",
                        (notice_id,),
                    )

    def beat(self, at: datetime, registry: str) -> None:
        """The scheduled run went through at ``at``, with the registry of this digest."""
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_runner (id, beat_at, registry) VALUES (1, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET beat_at = excluded.beat_at,"
                " registry = excluded.registry",
                (ts(at), registry),
            )

    def last_beat(self) -> datetime | None:
        with self._store.reading() as conn:
            row = conn.execute("SELECT beat_at FROM monitoring_runner WHERE id = 1").fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def last_registry(self) -> str | None:
        """The digest of the registry of the last scheduled run; empty when an older version
        ran it, None before the first run."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT registry FROM monitoring_runner WHERE id = 1").fetchone()
        return None if row is None else str(row[0] or "")

    def last_generated(self) -> datetime | None:
        """When the domain last measured something itself (not a pushed report)."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT MAX(observed_at) FROM monitoring_observation WHERE generated = 1"
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def first_day(self, check_ids: list[str]) -> str | None:
        """The first UTC day (``yyyy-mm-dd``) with a measurement of any of these checks."""
        if not check_ids:
            return None
        marks = ",".join("?" * len(check_ids))
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT MIN(day) FROM monitoring_daily WHERE check_id IN ({marks})",  # noqa: S608 (placeholders only)
                check_ids,
            ).fetchone()
        return str(row[0]) if row and row[0] else None

    def told_at(self, incident_id: int) -> datetime | None:
        """When people last got a notice of this incident; None when they never did."""
        sent = [s for _, _, s, dropped in self.notices_of(incident_id) if s and not dropped]
        return max(map(datetime.fromisoformat, sent), default=None)

    def notices_of(self, incident_id: int) -> list[tuple[str, str, str | None, bool]]:
        """``(kind, created_at, sent_at, dropped)`` of an incident's notices, oldest first.
        ``dropped`` notices were finished without telling anybody: no mail was set up, nobody
        wanted it, or it was not needed (:mod:`mvd.monitoring.first`)."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kind, created_at, sent_at, dropped FROM monitoring_notice"
                " WHERE incident_id = ? ORDER BY id",
                (incident_id,),
            ).fetchall()
        return [
            (str(r[0]), str(r[1]), None if r[2] is None else str(r[2]), bool(r[3])) for r in rows
        ]

    def last_bad_until(self, check_id: str, until: str) -> Observation | None:
        """The last measurement of a check that was not healthy, at or before ``until``:
        what was wrong during an incident that has since ended."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT body, generated FROM monitoring_observation WHERE check_id = ?"  # noqa: S608 - fixed text
                " AND observed_at <= ? AND status <> 'healthy'"
                " AND json_extract(body, '$.source') <> ?"
                + NOT_LATE
                + " ORDER BY observed_at DESC, id DESC LIMIT 1",
                (check_id, until, CHANGED),
            ).fetchone()
        if row is None:
            return None
        return replace(Observation.from_dict(json.loads(row[0])), generated=bool(row[1]))

    def first_bad_before(self, check_id: str, opened_at: str) -> str | None:
        """When the run of bad measurements that opened an incident began: the first
        measurement that was not healthy after the last healthy one before ``opened_at``."""
        with self._store.reading() as conn:
            good = conn.execute(
                "SELECT MAX(observed_at) FROM monitoring_observation"  # noqa: S608 - fixed text
                " WHERE check_id = ? AND observed_at <= ? AND status = 'healthy'" + NOT_LATE,
                (check_id, opened_at),
            ).fetchone()
            row = conn.execute(
                "SELECT MIN(observed_at) FROM monitoring_observation"  # noqa: S608 - fixed text
                " WHERE check_id = ? AND observed_at <= ? AND observed_at > ?"
                " AND status <> 'healthy' AND json_extract(body, '$.source') <> ?" + NOT_LATE,
                (check_id, opened_at, good[0] if good and good[0] else "", CHANGED),
            ).fetchone()
        return str(row[0]) if row and row[0] else None

    def prune_notices(self, before: datetime) -> int:
        with self._store.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM monitoring_notice WHERE sent_at IS NOT NULL AND sent_at < ?",
                (ts(before),),
            )
            return int(cursor.rowcount)
