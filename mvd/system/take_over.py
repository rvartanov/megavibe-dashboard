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


def _names(body: str | None) -> set[str]:
    return set(json.loads(body)) if body else set()


def _served(conn: sqlite3.Connection, name: str) -> set[str]:
    """The names in the file the agent last applied."""
    row = conn.execute(
        "SELECT applied_names FROM system_machine WHERE name = ?", (name,)
    ).fetchone()
    return set() if row is None else _names(row[0])


def _wanted(conn: sqlite3.Connection, name: str) -> set[str]:
    row = conn.execute(
        "SELECT body FROM system_machine_route WHERE machine = ? AND slot = 'current'", (name,)
    ).fetchone()
    return set() if row is None else {str(r["domain"]) for r in json.loads(row[0])}


def remember(conn: sqlite3.Connection, name: str, revision: int) -> None:
    """Keep the names of the revision the agent just applied, for as long as it serves them."""
    row = conn.execute(
        "SELECT body FROM system_machine_route WHERE machine = ? AND revision = ?",
        (name, revision),
    ).fetchone()
    if row is not None:  # else two newer changes are stored; the agent applies those next
        names = sorted({str(r["domain"]) for r in json.loads(row[0])})
        conn.execute(
            "UPDATE system_machine SET applied_names = ? WHERE name = ?",
            (json.dumps(names), name),
        )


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
    wanted = _wanted(conn, name)
    for site in sites:
        site["managed"] = site["host"].lower() in served
        site["take_over"] = (
            None
            if site["managed"] or site["host"].lower() in wanted
            else suggestion(site["host"], site["upstreams"])
        )


def _hosts(conn: sqlite3.Connection, name: str) -> set[str]:
    """The hosts the machine's Caddy serves, as last reported."""
    row = conn.execute("SELECT report FROM system_machine WHERE name = ?", (name,)).fetchone()
    report = json.loads(row[0]) if row is not None and row[0] else {}
    return {s["host"].lower() for s in (report.get("caddy") or {}).get("sites") or []}


def handwritten(conn: sqlite3.Connection, name: str, domains: Iterable[str]) -> list[str]:
    """Which of these names a hand-written block of the machine serves, as last reported."""
    return sorted((_hosts(conn, name) & set(domains)) - _served(conn, name))


def _covers(pattern: str, domain: str) -> bool:
    """Whether a site with this name answers for the domain: a ``*`` stands for one label."""
    labels, wanted = pattern.split("."), domain.split(".")
    return (
        "*" in labels
        and len(labels) == len(wanted)
        and all(a in ("*", b) for a, b in zip(labels, wanted, strict=True))
    )


def wildcards(conn: sqlite3.Connection, name: str, domains: Iterable[str]) -> list[str]:
    """Which wildcard sites of the machine answer for one of these names until now. Caddy lets
    the exact name go first, so a route for it takes the name away from that site."""
    hosts = _hosts(conn, name)
    new = set(domains) - _served(conn, name) - hosts
    return sorted(h for h in hosts if any(_covers(h, domain) for domain in new))
