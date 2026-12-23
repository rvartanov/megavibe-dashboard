"""What runs on a machine, and telling when something new is there (issue 161).

The agent reports the names and states of services, timers and containers and the versions of
the estate's own apps, next to the listening ports. Here MVD remembers which names it has seen
per machine. The first report of a kind is the starting point; a name that comes later is
**new** until a person marks it as expected or it stays away. States and versions never
make something new, so a restart or an update gives no notice.

Errors in the logs work the same way (issue 163): a kind of error is a fingerprint per service,
and a clear jump is new until it is over.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core

# Two topics, each with its own case: what is there, and what goes wrong in the logs.
TOPICS = {
    "service": "inventory",
    "timer": "inventory",
    "container": "inventory",
    "port": "inventory",
    "error": "errors",
    "jump": "errors",
}
# A jump is always news, also in the first report, and nobody can mark it as normal.
ALWAYS_NEW = frozenset({"jump"})
PARTS = {"service": "services", "timer": "timers", "container": "containers"}
# From here up, programs get a port by chance, so there the program counts and not the number.
CHANCE_PORTS = 32768
# A name that was gone this long is new when it comes back.
FORGET_AFTER = timedelta(days=90)
# How long a name that somebody announced may take to come.
AHEAD = timedelta(days=1)
# Something new that left again stays listed for a while: a job that runs every night is then
# one case, and a person still has time to mark it.
LINGER = dict.fromkeys(("service", "timer", "container", "port"), timedelta(days=8))
# The unit of one order that mvd-agent-runner carries out (its ``unit``): a new number every time.
# The name alone proves nothing: only a number MVD gave to that machine is its own.
OWN_ORDER = re.compile(r"mvd-order-([1-9][0-9]{0,17})\.service")
# How long the unit of an order that ended may still be in a report.
ORDER_ENDED = timedelta(days=1)
# The row that says a kind was reported before, also when that was an empty list.
START = ""


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _loopback(bind: str) -> bool:
    return bind.startswith("127.") or bind in ("::1", "::ffff:127.0.0.1")


def names(report: dict[str, Any]) -> dict[str, set[str]]:
    """The names per kind; a kind the agent could not read is left out."""
    found: dict[str, set[str]] = {}
    errors = report.get("errors")
    if errors is not None:
        found["error"] = {f"{e['service']} {k['id']}" for e in errors for k in e["kinds"]}
        found["jump"] = {str(e["service"]) for e in errors if e["jump_at"] is not None}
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


def own_orders(conn: sqlite3.Connection, machine: str, services: Iterable[str]) -> set[str]:
    """The services that are an order MVD gave to this machine and that runs or ended lately.
    Any other with such a name is told like everything new: a unit that takes the name of an
    old order must not stay unseen."""
    since = (datetime.now(UTC) - ORDER_ENDED).isoformat(timespec="microseconds")
    return {
        name
        for name in services
        if (match := OWN_ORDER.fullmatch(name))
        and conn.execute(
            "SELECT 1 FROM system_order WHERE machine = ? AND number = ? AND (status = 'running'"
            " OR COALESCE(finished_at, offered_at, created_at) >= ?)",
            (machine, int(match[1]), since),
        ).fetchone()
    }


def without_states(
    report: dict[str, Any], own: Callable[[set[str]], set[str]] = lambda services: set()
) -> dict[str, Any]:
    """The report as it counts for "did something change": a service that starts, stops or
    fails is for monitoring and would fill the audit log here. The same goes for how often a
    known error came by, and for MVD's own orders (``own`` picks
    them from the services)."""
    errors = report.get("errors")
    if errors is not None:
        quiet_errors = [
            (e["service"], e["jump_at"] is not None, [k["id"] for k in e["kinds"]])
            for e in errors
            if e["kinds"] or e["jump_at"] is not None
        ]
        report = {**report, "errors": quiet_errors}
    inventory = report.get("inventory")
    if not isinstance(inventory, dict):
        return report
    orders = own({str(item["name"]) for item in inventory.get("services") or []})
    quiet = {
        part: items
        if items is None
        else [
            {key: value for key, value in item.items() if key != "state"}
            for item in items
            if part != "services" or item["name"] not in orders
        ]
        for part, items in inventory.items()
    }
    return {**report, "inventory": quiet}


class Inventory:
    """The names seen per machine (table ``system_machine_seen``)."""

    def __init__(self, core: Core) -> None:
        self._store = core.store

    def update(self, machine: str, report: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Compare a report with what was seen before. Per topic: ``untold`` holds the new names
        nobody was told about yet (see :meth:`told`), ``new`` how many there are in total, and
        ``cleared`` is true when the last new name went away."""
        moment = datetime.now(UTC)
        now = _stamp(moment)
        dropped: set[str] = set()
        with self._store.unit() as conn:
            # Forgotten first, so what comes too late is new, also in a report after a silence.
            conn.execute(
                "DELETE FROM system_machine_seen"
                " WHERE machine = ? AND expected = 1 AND gone_at <= ?",
                (machine, _stamp(moment - FORGET_AFTER)),
            )
            for kind, reported in names(report).items():
                own = own_orders(conn, machine, reported) if kind == "service" else set()
                present = reported - own
                rows = conn.execute(
                    "SELECT name, expected, gone_at FROM system_machine_seen"
                    " WHERE machine = ? AND kind = ?",
                    (machine, kind),
                ).fetchall()
                seen = {str(name): (bool(ok), gone) for name, ok, gone in rows}
                first = START not in seen and kind not in ALWAYS_NEW
                for name in sorted((present | {START} if first else present) - set(seen)):
                    conn.execute(
                        "INSERT INTO system_machine_seen (machine, kind, name, first_seen,"
                        " expected, told) VALUES (?, ?, ?, ?, ?, 0)",
                        (machine, kind, name, now, int(first)),
                    )
                for name, (expected, gone) in seen.items():
                    if name == START:
                        continue
                    if name in present:
                        if gone is not None:
                            conn.execute(
                                "UPDATE system_machine_seen SET gone_at = NULL"
                                " WHERE machine = ? AND kind = ? AND name = ?",
                                (machine, kind, name),
                            )
                        continue
                    keep = FORGET_AFTER if expected else LINGER.get(kind, timedelta(0))
                    if gone is None and keep:
                        conn.execute(
                            "UPDATE system_machine_seen SET gone_at = ?"
                            " WHERE machine = ? AND kind = ? AND name = ?",
                            (now, machine, kind, name),
                        )
                    elif gone is None or moment - datetime.fromisoformat(gone) >= keep:
                        conn.execute(
                            "DELETE FROM system_machine_seen"
                            " WHERE machine = ? AND kind = ? AND name = ?",
                            (machine, kind, name),
                        )
                        if not expected:
                            dropped.add(TOPICS[kind])
            left = self.left(machine)
            untold = conn.execute(
                "SELECT kind, name FROM system_machine_seen"
                " WHERE machine = ? AND expected = 0 AND told = 0 ORDER BY kind, name",
                (machine,),
            ).fetchall()
        return {
            topic: {
                "untold": [{"kind": k, "name": n} for k, n in untold if TOPICS[k] == topic],
                "new": number,
                "cleared": topic in dropped and number == 0,
            }
            for topic, number in left.items()
        }

    def told(self, machine: str, items: list[dict[str, str]]) -> None:
        """The notice about these names went out. Kept, so a restart in between loses none."""
        with self._store.unit() as conn:
            for item in items:
                conn.execute(
                    "UPDATE system_machine_seen SET told = 1"
                    " WHERE machine = ? AND kind = ? AND name = ?",
                    (machine, item["kind"], item["name"]),
                )

    def left(self, machine: str) -> dict[str, int]:
        """How many new names there are per topic."""
        found = dict.fromkeys(TOPICS.values(), 0)
        for item in self.new(machine):
            found[TOPICS[item["kind"]]] += 1
        return found

    def new(self, machine: str) -> list[dict[str, Any]]:
        """What came later and was not marked as expected, oldest first; ``gone`` when it is
        not there at the moment."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kind, name, first_seen, gone_at FROM system_machine_seen"
                " WHERE machine = ? AND expected = 0 ORDER BY first_seen, kind, name",
                (machine,),
            ).fetchall()
        return [
            {"kind": str(k), "name": str(n), "first_seen": str(at), "gone": gone is not None}
            for k, n, at, gone in rows
        ]

    def expect(
        self, machine: str, items: list[tuple[str, str]], *, ahead: bool = False
    ) -> dict[str, Any]:
        """Mark names as expected; how many were marked, how many new ones are left, and the
        topics in which that was the last one. With ``ahead`` also names that are not there yet
        (``announced``): they are kept as expected and gone, for :data:`AHEAD` and no longer.
        A name that was there before is simply marked."""
        moment = datetime.now(UTC)
        announced: list[str] = []
        with self._store.unit() as conn:
            before = self.left(machine)
            marked = sum(
                conn.execute(
                    "UPDATE system_machine_seen SET expected = 1"
                    " WHERE machine = ? AND kind = ? AND name = ? AND expected = 0",
                    (machine, kind, name),
                ).rowcount
                for kind, name in items
            )
            # The row is forgotten after FORGET_AFTER, so this one a day from now.
            until = _stamp(moment - FORGET_AFTER + AHEAD)
            for kind, name in items if ahead else ():
                if conn.execute(
                    "INSERT INTO system_machine_seen (machine, kind, name, first_seen,"
                    " expected, told, gone_at) VALUES (?, ?, ?, ?, 1, 0, ?)"
                    " ON CONFLICT (machine, kind, name) DO UPDATE"
                    " SET gone_at = excluded.gone_at WHERE gone_at < excluded.gone_at",
                    (machine, kind, name, _stamp(moment), until),
                ).rowcount:
                    announced.append(f"{kind} {name}")
            left = self.left(machine)
        settled = [topic for topic, number in before.items() if number and not left[topic]]
        return {
            "marked": marked,
            "announced": announced,
            "left": sum(left.values()),
            "settled": settled,
        }
