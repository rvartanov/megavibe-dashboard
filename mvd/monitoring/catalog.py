"""The registry in the database (ADR 0011; plan step 16): which systems and checks are watched.

Until the registry file is imported, the file decides. The import runs once; from then on
the row in ``monitoring_registry`` says that the database decides, also when it holds no
checks, and the file is never read again. There is no synchronisation in either direction.

Ids are kept, so observations, day counts, states and incidents stay attached to their check.
What is written here was validated by the caller; reading does not validate the settings
again, so one check that this version cannot measure never stops the others (the runner
notes it as ``unknown``).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from mvd.core.storage import Store
from mvd.monitoring.registry import Check, Registry, RegistryError, System
from mvd.monitoring.store import ts


class AlreadyInDatabase(ValueError):
    """The registry was imported before; the database decides."""

    def __init__(self) -> None:
        super().__init__("the checks are in the database already")


class OtherList(ValueError):
    """The file is not the list that the scheduled run uses."""

    def __init__(self) -> None:
        super().__init__(
            "the last scheduled run did not use this list; let it run once more with the same"
            " file (an older version did not record it), then try again"
        )


@dataclass(frozen=True)
class ImportReport:
    applied: bool
    systems: int
    checks: int
    # Whether the file is what the last scheduled run used (also true before the first run).
    # If not, checks could stop or change without anyone noticing, so the import is refused.
    same_as_last_run: bool

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def settings_text(check: Check) -> str:
    try:
        return json.dumps(check.settings, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RegistryError(
            f"check {check.id}: a setting is not a text, number, flag, list or table"
        ) from exc


class Catalog:
    """The registry tables in one core store. Writers join an open transaction."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def active(self) -> bool:
        """Whether the database decides what is watched."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT 1 FROM monitoring_registry").fetchone()
        return row is not None

    def read(self) -> Registry | None:
        """The registry, in the order it was written; None while the database does not decide."""
        with self._store.reading() as conn:
            if conn.execute("SELECT 1 FROM monitoring_registry").fetchone() is None:
                return None
            systems = conn.execute(
                "SELECT id, kind, name, parent FROM monitoring_system ORDER BY rowid"
            ).fetchall()
            checks = conn.execute(
                "SELECT id, system, type, interval_seconds, severity, settings, paused_until, via"
                " FROM monitoring_check ORDER BY rowid"
            ).fetchall()
        return Registry(
            {r[0]: System(id=r[0], kind=r[1], name=r[2], parent=r[3]) for r in systems},
            {
                r[0]: Check(
                    id=r[0],
                    system=r[1],
                    type=r[2],
                    interval_seconds=r[3],
                    severity=r[4],
                    settings=json.loads(r[5]),
                    paused_until=None if r[6] is None else datetime.fromisoformat(r[6]),
                    via=r[7],
                )
                for r in checks
            },
        )

    def fill(self, registry: Registry, by: str, at: datetime) -> None:
        """Write the whole registry and let the database decide from now on, in one
        transaction. What was written is read back and compared, so nothing is lost."""
        with self._store.unit() as conn:
            if self.active():
                raise AlreadyInDatabase
            for system in registry.systems.values():
                self.save_system(system)
            for check in registry.checks.values():
                self.save_check(check)
            conn.execute(
                "INSERT INTO monitoring_registry (id, since, by) VALUES (1, ?, ?)", (ts(at), by)
            )
            if self.read() != registry:
                raise RegistryError("the registry did not come back from the database unchanged")

    # -- one at a time (the caller validated the result as a whole) ------------------------

    def save_system(self, system: System) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_system (id, kind, name, parent) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET kind = excluded.kind, name = excluded.name,"
                " parent = excluded.parent",
                (system.id, system.kind, system.name, system.parent),
            )

    def save_check(self, check: Check) -> None:
        until = check.paused_until
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO monitoring_check"
                " (id, system, type, interval_seconds, severity, settings, paused_until, via)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET"
                " interval_seconds = excluded.interval_seconds, severity = excluded.severity,"
                " settings = excluded.settings, paused_until = excluded.paused_until,"
                " via = excluded.via",
                (
                    check.id,
                    check.system,
                    check.type,
                    check.interval_seconds,
                    check.severity,
                    settings_text(check),
                    None if until is None else ts(until),
                    check.via,
                ),
            )

    def remove_system(self, system_id: str) -> None:
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM monitoring_system WHERE id = ?", (system_id,))

    def remove_check(self, check_id: str) -> None:
        """The check and its streaks go; its measurements and incidents stay."""
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM monitoring_check WHERE id = ?", (check_id,))
            conn.execute("DELETE FROM monitoring_check_state WHERE check_id = ?", (check_id,))
