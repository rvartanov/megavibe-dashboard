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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from mvd.core.storage import Store
from mvd.monitoring.registry import Check, Registry, RegistryError, System
from mvd.monitoring.store import ts

# A check measured this recently counts as running now: an import that lacks it is refused.
RUNNING = timedelta(days=7)


class AlreadyInDatabase(ValueError):
    """The registry was imported before; the database decides."""

    def __init__(self) -> None:
        super().__init__("the checks are in the database already")


class ChecksLeftOut(ValueError):
    """Checks that are measured now are not in the file."""

    def __init__(self, checks: list[str]) -> None:
        super().__init__("measured now but not in the file: " + ", ".join(checks))
        self.checks = checks


@dataclass(frozen=True)
class ImportReport:
    applied: bool
    systems: int
    checks: int
    # Checks measured in the last days that are not in the file: they would stop.
    left_out: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "systems": self.systems,
            "checks": self.checks,
            "left_out": self.left_out,
        }


def _settings_text(check: Check) -> str:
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
                "SELECT id, system, type, interval_seconds, severity, settings"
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
                )
                for r in checks
            },
        )

    def left_out(self, registry: Registry, now: datetime) -> list[str]:
        """Checks measured (or reported) in the last days that this registry does not hold."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT DISTINCT check_id FROM monitoring_observation"
                " WHERE COALESCE(received_at, observed_at) >= ? ORDER BY check_id",
                (ts(now - RUNNING),),
            ).fetchall()
        return [str(r[0]) for r in rows if r[0] not in registry.checks]

    def fill(self, registry: Registry, by: str, at: datetime) -> None:
        """Write the whole registry and let the database decide from now on, in one
        transaction. What was written is read back and compared, so nothing is lost."""
        with self._store.unit() as conn:
            if self.active():
                raise AlreadyInDatabase
            conn.executemany(
                "INSERT INTO monitoring_system (id, kind, name, parent) VALUES (?, ?, ?, ?)",
                [(s.id, s.kind, s.name, s.parent) for s in registry.systems.values()],
            )
            conn.executemany(
                "INSERT INTO monitoring_check"
                " (id, system, type, interval_seconds, severity, settings)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (c.id, c.system, c.type, c.interval_seconds, c.severity, _settings_text(c))
                    for c in registry.checks.values()
                ],
            )
            conn.execute(
                "INSERT INTO monitoring_registry (id, since, by) VALUES (1, ?, ?)", (ts(at), by)
            )
            if self.read() != registry:
                raise RegistryError("the registry did not come back from the database unchanged")
