"""What runs on a machine, and telling when something new is there (issue 161).

The agent reports the names and states of services, timers and containers and the versions of
the estate's own apps, next to the listening ports. Here MVD remembers which names it has seen
per machine. The first report of a kind is the starting point; a name that comes later is
**new** until a person marks it as expected or it stays away. States and versions never
make something new, so a restart or an update gives no notice.

Errors in the logs work the same way (issue 163): a kind of error is a fingerprint per service,
and a clear jump is new until it is over.

Whoever may mark a name as expected can also say it **ahead** (issue 268): the exact name may
come within a day and is expected from then on.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.system.errors import StateError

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
# Something new that left again stays listed for a while: a job that runs every night is then
# one case, and a person still has time to mark it.
LINGER = dict.fromkeys(("service", "timer", "container", "port"), timedelta(days=8))
# The unit of one order that mvd-agent-runner carries out (its ``unit``): a new number every time.
# The name alone proves nothing: only a number MVD gave to that machine is its own.
OWN_ORDER = re.compile(r"mvd-order-([1-9][0-9]{0,17})\.service")
# How long the unit of an order that ended may still be in a report.
ORDER_ENDED = timedelta(days=1)
# How long a name that was said ahead may take to come, and how many wait per machine: enough for
# one job, too few to open the door wide.
AHEAD = timedelta(days=1)
MAX_AHEAD = 10
# The name as the agent reports it. One that can never match would give a false sense of quiet.
AHEAD_NAMES = {
    "service": re.compile(r"[^\s/]+\.service"),
    "timer": re.compile(r"[^\s/]+\.timer"),
    "container": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
    "port": re.compile(r"[1-9][0-9]{0,4}|\S+ \(32768\+\)"),
}
# The row that says a kind was reported before, also when that was an empty list.
START = ""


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
        now = moment.isoformat(timespec="seconds")
        dropped: set[str] = set()
        with self._store.unit() as conn:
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
                ahead = self._said_ahead(conn, machine, kind, now)
                for name in sorted((present | {START} if first else present) - set(seen)):
                    conn.execute(
                        "INSERT INTO system_machine_seen (machine, kind, name, first_seen,"
                        " expected, told) VALUES (?, ?, ?, ?, ?, 0)",
                        (machine, kind, name, now, int(first or name in ahead)),
                    )
                # It came, now or with the starting point: said once is for one name, one time.
                for name in ahead & present:
                    conn.execute(
                        "DELETE FROM system_machine_ahead"
                        " WHERE machine = ? AND kind = ? AND name = ?",
                        (machine, kind, name),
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

    @staticmethod
    def _said_ahead(conn: sqlite3.Connection, machine: str, kind: str, now: str) -> set[str]:
        """The names of this kind that may come now; what did not come in time is forgotten."""
        conn.execute("DELETE FROM system_machine_ahead WHERE until <= ?", (now,))
        rows = conn.execute(
            "SELECT name FROM system_machine_ahead WHERE machine = ? AND kind = ?",
            (machine, kind),
        )
        return {str(name) for (name,) in rows}

    def ahead(self, machine: str) -> list[dict[str, str]]:
        """What was said ahead and did not come yet."""
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT kind, name, said_by, until FROM system_machine_ahead"
                " WHERE machine = ? AND until > ? ORDER BY kind, name",
                (machine, now),
            ).fetchall()
        return [
            {"kind": str(k), "name": str(n), "said_by": str(by), "until": str(until)}
            for k, n, by, until in rows
        ]

    def expect_ahead(self, machine: str, items: list[tuple[str, str]], by: str) -> dict[str, Any]:
        """Mark names as expected that may still have to come. One that is there already is
        marked at once; the others have a day (:data:`AHEAD`)."""
        for kind, name in items:
            shape = AHEAD_NAMES.get(kind)
            if shape is None or not name.isprintable() or not shape.fullmatch(name):
                raise StateError("ahead_invalid")
        moment = datetime.now(UTC)
        now, until = (at.isoformat(timespec="seconds") for at in (moment, moment + AHEAD))
        with self._store.unit() as conn:
            done = self.expect(machine, items)
            conn.execute("DELETE FROM system_machine_ahead WHERE until <= ?", (now,))
            waiting = 0
            for kind, name in dict.fromkeys(items):
                known = conn.execute(
                    "SELECT 1 FROM system_machine_seen WHERE machine = ? AND kind = ? AND name = ?",
                    (machine, kind, name),
                ).fetchone()
                if known is None:
                    conn.execute(
                        "INSERT OR REPLACE INTO system_machine_ahead"
                        " (machine, kind, name, said_by, until) VALUES (?, ?, ?, ?, ?)",
                        (machine, kind, name, by, until),
                    )
                    waiting += 1
            (total,) = conn.execute(
                "SELECT COUNT(*) FROM system_machine_ahead WHERE machine = ?", (machine,)
            ).fetchone()
            if total > MAX_AHEAD:
                raise StateError("ahead_too_many")
        return {**done, "waiting": waiting, "until": until if waiting else None}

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

    def expect(self, machine: str, items: list[tuple[str, str]]) -> dict[str, Any]:
        """Mark names as expected; how many were marked, how many new ones are left, and the
        topics in which that was the last one."""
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
            left = self.left(machine)
        settled = [topic for topic, number in before.items() if number and not left[topic]]
        return {"marked": marked, "left": sum(left.values()), "settled": settled}
