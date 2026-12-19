"""Import a running Argos's history into the monitoring domain.

Step 6 of moving Argos into MVD (``docs/domains/monitoring.md``, "Migrating a running
Argos"). Reads a copy of the Argos database (schema version 2), read-only, and carries over:

- observations into ``monitoring_observation`` (same JSON body, checked against the
  observation contract; the receipt time is the measurement time, and Argos's own
  measurements are marked as made by the domain);
- day counts into ``monitoring_daily``, so the 90-day uptime bars continue;
- the state per check into ``monitoring_check_state`` (streaks and the last notice time, so
  nothing is announced twice);
- incidents into ``monitoring_incident`` with their own ids; the system and severity come
  from the registry, and a closed one counts as recovered, the only way Argos closes one.

Only checks that are in the registry are imported; the others are listed and skipped. The
import runs once, into empty monitoring tables, in one transaction; a dry run (the default)
reads everything, shows what would happen and changes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mvd.core.context import Core
from mvd.monitoring.model import Observation, ObservationError, Status
from mvd.monitoring.registry import Registry
from mvd.monitoring.store import RECOVERY_ACTOR

ARGOS_SCHEMA = 2
ACTOR = "operator:cli"
TABLES = (
    "monitoring_observation",
    "monitoring_daily",
    "monitoring_check_state",
    "monitoring_incident",
)
# Sources of measurements Argos made itself (pull checks and notes of silence).
GENERATED_PREFIX = "argos."


class ArgosImportError(ValueError):
    """The Argos database or the MVD side is not fit for the import; nothing was written."""


@dataclass
class Report:
    applied: bool
    observations: int = 0
    days: int = 0
    states: int = 0
    incidents: int = 0
    open_incidents: int = 0
    unreadable: int = 0
    skipped_checks: list[str] = field(default_factory=list)


@dataclass
class _Rows:
    observations: list[tuple[Any, ...]] = field(default_factory=list)
    days: list[tuple[Any, ...]] = field(default_factory=list)
    states: list[tuple[Any, ...]] = field(default_factory=list)
    incidents: list[tuple[Any, ...]] = field(default_factory=list)


def _open(source: Path) -> sqlite3.Connection:
    if not source.is_file():
        raise ArgosImportError("the Argos database file does not exist")
    try:
        conn = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as exc:
        raise ArgosImportError(f"the Argos database cannot be read: {exc}") from None
    if version != ARGOS_SCHEMA:
        conn.close()
        raise ArgosImportError(
            f"the Argos database has schema version {version}; this import reads {ARGOS_SCHEMA}"
        )
    return conn


def _status(value: object) -> str:
    try:
        return Status(str(value)).value
    except ValueError:
        raise ArgosImportError(f"unknown status {value!r} in the Argos database") from None


def _read(conn: sqlite3.Connection, registry: Registry, report: Report) -> _Rows:
    rows = _Rows()
    skipped: set[str] = set()

    def known(check_id: str) -> bool:
        if check_id in registry.checks:
            return True
        skipped.add(check_id)
        return False

    for check_id, observed_at, status, body in conn.execute(
        "SELECT check_id, observed_at, status, body FROM observation ORDER BY id"
    ):
        if not known(check_id):
            continue
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ObservationError("an observation is a JSON object")
            obs = Observation.from_dict(data)
        except (ValueError, TypeError, ObservationError):
            report.unreadable += 1
            continue
        generated = int(obs.source.startswith(GENERATED_PREFIX))
        rows.observations.append(
            (check_id, observed_at, _status(status), body, generated, observed_at)
        )
    for check_id, day, status, n in conn.execute(
        "SELECT check_id, day, status, n FROM daily ORDER BY check_id, day, status"
    ):
        if known(check_id):
            rows.days.append((check_id, day, _status(status), int(n)))
    for row in conn.execute(
        "SELECT check_id, bad_streak, good_streak, incident_open, incident_status,"
        " last_notified FROM check_state ORDER BY check_id"
    ):
        if known(row[0]):
            rows.states.append(
                (row[0], int(row[1]), int(row[2]), int(row[3]), _status(row[4]), row[5])
            )
    for incident_id, check_id, opened_at, closed_at, status in conn.execute(
        "SELECT id, check_id, opened_at, closed_at, status FROM incident ORDER BY id"
    ):
        if not known(check_id):
            continue
        check = registry.checks[check_id]
        closed = closed_at is not None
        rows.incidents.append(
            (
                int(incident_id),
                check_id,
                check.system,
                check.severity,
                opened_at,
                closed_at,
                _status(status),
                RECOVERY_ACTOR if closed else None,
                "recovered" if closed else None,
                # Argos keeps only the latest status of an incident.
                _status(status),
            )
        )
    report.skipped_checks = sorted(skipped)
    report.observations = len(rows.observations)
    report.days = len(rows.days)
    report.states = len(rows.states)
    report.incidents = len(rows.incidents)
    report.open_incidents = sum(1 for r in rows.incidents if r[5] is None)
    return rows


def run_import(core: Core, registry: Registry, source: Path, *, apply: bool = False) -> Report:
    """Import the Argos database at ``source``. Refuses, before writing anything, another
    schema version, an unknown status, or monitoring tables that already hold data."""
    report = Report(applied=apply)
    conn = _open(source)
    try:
        try:
            rows = _read(conn, registry, report)
        except sqlite3.Error as exc:
            raise ArgosImportError(f"the Argos database cannot be read: {exc}") from None
    finally:
        conn.close()
    with core.store.reading() as db:
        filled = [
            t
            for t in TABLES
            if db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()  # noqa: S608 - fixed names
        ]
    if filled:
        raise ArgosImportError(
            "the monitoring tables already hold data (" + ", ".join(filled) + ");"
            " the import runs once, into a fresh install"
        )
    if not apply:
        return report
    with core.store.atomic() as db:
        db.executemany(
            "INSERT INTO monitoring_observation"
            " (check_id, observed_at, status, body, generated, received_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            rows.observations,
        )
        db.executemany(
            "INSERT INTO monitoring_daily (check_id, day, status, n) VALUES (?, ?, ?, ?)",
            rows.days,
        )
        db.executemany("INSERT INTO monitoring_check_state VALUES (?, ?, ?, ?, ?, ?)", rows.states)
        db.executemany(
            "INSERT INTO monitoring_incident (id, check_id, system_id, severity, opened_at,"
            " closed_at, status, closed_by, close_reason, opened_status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows.incidents,
        )
        core.audit.append(
            ACTOR,
            "monitoring.import",
            f"argos observations={report.observations} days={report.days}"
            f" states={report.states} incidents={report.incidents}",
            "ok",
        )
    return report
