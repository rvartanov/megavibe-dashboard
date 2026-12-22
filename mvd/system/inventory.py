"""What runs on a machine, and telling when something new is there (issue 161).

The agent reports the names and states of services, timers and containers and the versions of
the estate's own apps, next to the listening ports. Here MVD remembers which names it has seen
per machine. The first report of a kind is the starting point; a name that comes later is
**new** until a person marks it as expected or it is gone again. States and versions never
make something new, so a restart or an update gives no notice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.core.storage import utc_now

KINDS = ("service", "timer", "container", "app", "port")
PARTS = {"service": "services", "timer": "timers", "container": "containers", "app": "apps"}
# From here up, programs get a port by chance, so there the program counts and not the number.
CHANCE_PORTS = 32768
# A name that was gone this long is new when it comes back.
FORGET_AFTER = timedelta(days=90)
# The row that says a kind was reported before, also when that was an empty list.
START = ""


def _loopback(bind: str) -> bool:
    return bind.startswith("127.") or bind in ("::1", "::ffff:127.0.0.1")


def names(report: dict[str, Any]) -> dict[str, set[str]]:
    """The names per kind; a kind the agent could not read is left out."""
    found: dict[str, set[str]] = {}
    inventory = report.get("inventory")
    if not isinstance(inventory, dict):
        return found
    for kind, part in PARTS.items():
        items = inventory.get(part)
        if items is not None:
            found[kind] = {str(item["name"]) for item in items}
    ports = report.get("listeners") or []
    if ports:  # a machine without a single port is one whose ports could not be read
        found["port"] = {
            str(p["port"]) if p["port"] < CHANCE_PORTS else f"{p['process'] or '?'} (32768+)"
            for p in ports
            if not _loopback(p["bind"])
        }
    return found


def without_states(report: dict[str, Any]) -> dict[str, Any]:
    """The report as it counts for "did something change": a service that starts, stops or
    fails is for monitoring and would fill the audit log here."""
    inventory = report.get("inventory")
    if not isinstance(inventory, dict):
        return report
    quiet = {
        part: items
        if items is None
        else [{key: value for key, value in item.items() if key != "state"} for item in items]
        for part, items in inventory.items()
    }
    return {**report, "inventory": quiet}


class Inventory:
    """The names seen per machine (table ``system_machine_seen``)."""

    def __init__(self, core: Core) -> None:
        self._store = core.store

    def update(self, machine: str, report: dict[str, Any]) -> dict[str, Any]:
        """Compare a report with what was seen before: ``added`` holds the names that are new
        now, ``cleared`` is true when the last new name was gone again."""
        now = utc_now()
        limit = (datetime.now(UTC) - FORGET_AFTER).isoformat(timespec="seconds")
        added: list[dict[str, str]] = []
        gone_new = 0
        with self._store.unit() as conn:
            conn.execute(
                "DELETE FROM system_machine_seen WHERE machine = ? AND gone_at < ?",
                (machine, limit),
            )
            for kind, present in names(report).items():
                rows = conn.execute(
                    "SELECT name, expected, gone_at FROM system_machine_seen"
                    " WHERE machine = ? AND kind = ?",
                    (machine, kind),
                ).fetchall()
                seen = {str(name): (bool(ok), gone) for name, ok, gone in rows}
                first = START not in seen
                for name in sorted((present | {START} if first else present) - set(seen)):
                    conn.execute(
                        "INSERT INTO system_machine_seen (machine, kind, name, first_seen,"
                        " expected) VALUES (?, ?, ?, ?, ?)",
                        (machine, kind, name, now, int(first)),
                    )
                    if not first:
                        added.append({"kind": kind, "name": name})
                for name, (expected, gone) in seen.items():
                    if name == START:
                        continue
                    if name in present and gone is not None:
                        conn.execute(
                            "UPDATE system_machine_seen SET gone_at = NULL"
                            " WHERE machine = ? AND kind = ? AND name = ?",
                            (machine, kind, name),
                        )
                    elif name not in present and not expected:
                        # Never marked as expected: when it comes back it is new again.
                        gone_new += conn.execute(
                            "DELETE FROM system_machine_seen"
                            " WHERE machine = ? AND kind = ? AND name = ?",
                            (machine, kind, name),
                        ).rowcount
                    elif name not in present and gone is None:
                        conn.execute(
                            "UPDATE system_machine_seen SET gone_at = ?"
                            " WHERE machine = ? AND kind = ? AND name = ?",
                            (now, machine, kind, name),
                        )
            left = len(self.new(machine))
        return {"added": added, "new": left, "cleared": gone_new > 0 and left == 0}

    def new(self, machine: str) -> list[dict[str, str]]:
        """What is there now and was not marked as expected, oldest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kind, name, first_seen FROM system_machine_seen"
                " WHERE machine = ? AND expected = 0 ORDER BY first_seen, kind, name",
                (machine,),
            ).fetchall()
        return [{"kind": str(k), "name": str(n), "first_seen": str(at)} for k, n, at in rows]

    def expect(self, machine: str, items: list[tuple[str, str]]) -> dict[str, int]:
        """Mark names as expected; how many were marked and how many new ones are left."""
        with self._store.unit() as conn:
            marked = sum(
                conn.execute(
                    "UPDATE system_machine_seen SET expected = 1"
                    " WHERE machine = ? AND kind = ? AND name = ? AND expected = 0",
                    (machine, kind, name),
                ).rowcount
                for kind, name in items
            )
            left = len(self.new(machine))
        return {"marked": marked, "left": left}
