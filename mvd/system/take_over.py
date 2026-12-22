"""Taking over hand-written sites of a machine's Caddy (ADR 0006 decision 5).

The agent reports every host its Caddy serves, without saying where it is written. Which of
them MVD serves follows from the routes the agent applied; the rest is hand-written and stays
untouched until a person takes it over."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from mvd.system import model
from mvd.system.errors import RouteError

CADDY_PORTS = (80, 443)  # the default listeners of the machine's own Caddy
_HERE = ("127.0.0.1", "localhost", "")  # how a Caddyfile names a service on the machine


def _slots(conn: sqlite3.Connection, name: str) -> dict[str, tuple[int, set[str]]]:
    rows = conn.execute(
        "SELECT slot, revision, body FROM system_machine_route WHERE machine = ?", (name,)
    ).fetchall()
    return {str(s): (int(rev), {str(r["domain"]) for r in json.loads(b)}) for s, rev, b in rows}


def _served(conn: sqlite3.Connection, name: str) -> set[str]:
    """The names in the file the agent last applied."""
    row = conn.execute(
        "SELECT applied_revision FROM system_machine WHERE name = ?", (name,)
    ).fetchone()
    if row is None or row[0] is None:
        return set()
    kept = list(_slots(conn, name).values())
    for revision, domains in kept:
        if revision == row[0]:
            return domains
    # Several changes since then: the names every kept version has were there before them.
    return set.intersection(*(domains for _, domains in kept)) if kept else set()


def suggestion(host: str, upstreams: list[str]) -> dict[str, Any] | None:
    """The route that would serve this host, when it is one service on this machine. The
    report does not tell paths, headers or sign-in, so a person looks at the block."""
    if len(upstreams) != 1:
        return None
    where, _, port = upstreams[0].rpartition(":")
    if where not in _HERE or not port.isascii() or not port.isdigit():
        return None
    try:
        route = model.parse_route(
            {"domain": host, "port": int(port), "access": model.LOCAL_HTTP}, "0" * 32
        )
        model.check_state((route,))
    except RouteError:
        return None
    return None if route.port in CADDY_PORTS else {"domain": route.domain, "port": route.port}


def mark(conn: sqlite3.Connection, name: str, report: dict[str, Any] | None) -> None:
    """Say of every reported site whether MVD serves it, and else what taking it over gives."""
    sites = ((report or {}).get("caddy") or {}).get("sites") or []
    if not sites:
        return
    served = _served(conn, name)
    wanted = _slots(conn, name).get("current", (0, set()))[1]
    for site in sites:
        site["managed"] = site["host"].lower() in served
        site["take_over"] = (
            None
            if site["managed"] or site["host"].lower() in wanted
            else suggestion(site["host"], site["upstreams"])
        )


def handwritten(conn: sqlite3.Connection, name: str, domains: Iterable[str]) -> list[str]:
    """Which of these names a hand-written block of the machine serves, as last reported."""
    row = conn.execute("SELECT report FROM system_machine WHERE name = ?", (name,)).fetchone()
    report = json.loads(row[0]) if row is not None and row[0] else {}
    sites = (report.get("caddy") or {}).get("sites") or []
    return sorted(({s["host"].lower() for s in sites} & set(domains)) - _served(conn, name))
