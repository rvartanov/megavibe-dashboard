"""The visitors of the public sites: totals per site and day, kept for good (issue #63).

``mvd-agent-visits`` counts on the machine (see there who counts as one visitor); this keeps
what it sends and adds it up. Visitors are counted per day, so a longer period is the sum of
its days: somebody who comes back tomorrow counts again. Nothing here is about one visitor.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mvd.core.storage import Store
from mvd.core.visits import COUNTS, KINDS
from mvd.monitoring.store import ts

SITE = re.compile(r"[a-z0-9.-]{4,253}")
MOST_SITES = 100  # of one machine on one day
OLDEST = 20  # days back that a machine may still send
MONTH = 30
MOST_DAYS = 3700
SHOWN = 25  # of every list
_SUMS = ", ".join(f"SUM({name})" for name in COUNTS)


class UnknownSite(KeyError):
    pass


class SiteVisits:
    def __init__(self, store: Store, now: Callable[[], datetime], zone: Callable[[], str]) -> None:
        self._store = store
        self._now = now
        self._zone = zone

    def today(self) -> date:
        return self._now().astimezone(ZoneInfo(self._zone())).date()

    def record(self, machine: str, day: date, sites: Sequence[Mapping[str, Any]]) -> int:
        # A machine may have another time zone, so its day can be one ahead.
        if not timedelta(days=-1) <= self.today() - day <= timedelta(days=OLDEST):
            raise ValueError("the day is too old or still to come")
        stored = 0
        with self._store.transaction() as conn:
            for found in sites:
                key = (machine, str(found["site"]), day.isoformat())
                counts = [int(found[name]) for name in COUNTS]
                had = conn.execute(
                    f"SELECT {' + '.join(COUNTS)} FROM monitoring_visits"  # noqa: S608 (fixed names)
                    " WHERE machine = ? AND site = ? AND day = ?",
                    key,
                ).fetchone()
                if had is not None and int(had[0]) > sum(counts):
                    continue
                if had is None:
                    known = conn.execute(
                        "SELECT COUNT(*) FROM monitoring_visits WHERE machine = ? AND day = ?",
                        (machine, day.isoformat()),
                    ).fetchone()
                    if int(known[0]) >= MOST_SITES:
                        continue
                conn.execute(
                    "INSERT OR REPLACE INTO monitoring_visits (machine, site, day, visitors,"
                    " views, downloads, bots, own, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*key, *counts, ts(self._now())),
                )
                conn.execute(
                    "DELETE FROM monitoring_visits_top WHERE machine = ? AND site = ? AND day = ?",
                    key,
                )
                conn.executemany(
                    "INSERT INTO monitoring_visits_top (machine, site, day, kind, name, n)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT DO UPDATE SET n = n + excluded.n",
                    [
                        (*key, kind, name, int(n))
                        for kind, names in found["tops"].items()
                        for name, n in names
                    ],
                )
                stored += 1
        return stored

    def overview(self) -> dict[str, Any]:
        """Every site that somebody else than ourselves ever asked for a page."""
        today = self.today()
        first = today - timedelta(days=MONTH - 1)
        with self._store.reading() as conn:
            sites = conn.execute(
                "SELECT site, MIN(day), MAX(received_at) FROM monitoring_visits GROUP BY site"
                " HAVING SUM(visitors + downloads + bots) > 0 ORDER BY site"
            ).fetchall()
            rows = conn.execute(
                "SELECT site, day, SUM(visitors), SUM(downloads) FROM monitoring_visits"
                " WHERE day BETWEEN ? AND ? GROUP BY site, day",
                (first.isoformat(), today.isoformat()),
            ).fetchall()
        by_day: dict[str, dict[str, tuple[int, int]]] = {}
        for site, day, visitors, downloads in rows:
            by_day.setdefault(site, {})[day] = (int(visitors), int(downloads))
        days = [(first + timedelta(days=n)).isoformat() for n in range(MONTH)]
        listed = [
            {"site": site, **_line(days, by_day.get(site, {}), since)} for site, since, _ in sites
        ]
        whole = {
            day: (
                sum(found.get(day, (0, 0))[0] for found in by_day.values()),
                sum(found.get(day, (0, 0))[1] for found in by_day.values()),
            )
            for day in days
        }
        since = min((row[1] for row in sites), default=today.isoformat())
        return {
            "today": today.isoformat(),
            "days": days,
            "updated_at": max((row[2] for row in sites), default=None),
            "total": _line(days, whole, since),
            "sites": listed,
        }

    def site(self, site: str, start: date | None, end: date | None, days: int) -> dict[str, Any]:
        """One site over a period, both days included; without a first day, so many days."""
        end = end or self.today()
        start = start or end - timedelta(days=days - 1)
        length = (end - start).days + 1
        if not 1 <= length <= MOST_DAYS:
            raise ValueError("the period is empty or too long")
        between = (site, start.isoformat(), end.isoformat())
        with self._store.reading() as conn:
            since = conn.execute(
                "SELECT MIN(day) FROM monitoring_visits WHERE site = ?", (site,)
            ).fetchone()[0]
            if since is None:
                raise UnknownSite(site)
            rows = conn.execute(
                f"SELECT day, {_SUMS} FROM monitoring_visits"  # noqa: S608 (fixed names)
                " WHERE site = ? AND day BETWEEN ? AND ? GROUP BY day",
                between,
            ).fetchall()
            tops = {
                kind: [
                    [name, int(n)]
                    for name, n in conn.execute(
                        "SELECT name, SUM(n) AS total FROM monitoring_visits_top"
                        " WHERE site = ? AND day BETWEEN ? AND ? AND kind = ?"
                        " GROUP BY name ORDER BY total DESC, name LIMIT ?",
                        (*between, kind, SHOWN),
                    )
                ]
                for kind in KINDS
            }
        found = {row[0]: dict(zip(COUNTS, map(int, row[1:]), strict=True)) for row in rows}
        none = dict.fromkeys(COUNTS, 0)
        listed = [(start + timedelta(days=n)).isoformat() for n in range(length)]
        return {
            "site": site,
            "since": since,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "totals": {name: sum(f[name] for f in found.values()) for name in COUNTS},
            "days": [
                {"day": day, **{n: found.get(day, none)[n] for n in COUNTS[:3]}} for day in listed
            ],
            "tops": tops,
        }


def _line(days: list[str], found: Mapping[str, tuple[int, int]], since: str) -> dict[str, Any]:
    """Today, a week and a month, and whether the last seven whole days had more visitors than
    the seven before. Without two weeks of counts there is nothing to compare."""
    series = [found.get(day, (0, 0))[0] for day in days]
    last, before = sum(series[-8:-1]), sum(series[-15:-8])
    trend = None
    if since <= days[-15] and last + before > 0:
        trend = "same" if abs(last - before) * 10 <= before else "up" if last > before else "down"
    return {
        "today": series[-1],
        "week": sum(series[-7:]),
        "month": sum(series),
        "downloads": sum(found.get(day, (0, 0))[1] for day in days),
        "trend": trend,
        "since": since,
        "series": series,
    }
