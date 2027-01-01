"""What a person set aside in the list of what waits on them (ADR 0025 decision 16).

Setting aside is for oneself and changes nothing in the thing itself: it still waits, others see
it as before, and nobody is told. It comes back by itself: at the time that was chosen, or at once
when something new happened to it (its moment ``at`` is another one). After a week it can not be
set aside again. MVD keeps only the key the page gives a thing, never its text.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from mvd.core.settings import TIMEZONE, Settings
from mvd.core.storage import Migration, Schema, Store

BACK_AT: Final = time(8)  # in the server's time zone (Settings, General)
DAYS: Final = {"tomorrow": 1, "week": 7}
# From the first time: a week, and the morning it ends on.
LONGEST: Final = timedelta(days=8)
MOST: Final = 200  # per person
# A thing that is over leaves its row behind; nobody needs it after this.
KEEP: Final = timedelta(days=30)
_ITEM = re.compile(r"[a-z]{1,20}:[A-Za-z0-9_.:-]{1,200}")
_AT = re.compile(r"[0-9TZ:.+ -]{1,40}")

SCHEMA = Schema(
    "later",
    (
        Migration(
            1,
            "what a person set aside for later",
            (
                """CREATE TABLE later_item (
                    person TEXT NOT NULL REFERENCES principal(id),
                    item   TEXT NOT NULL,
                    at     TEXT NOT NULL,
                    since  TEXT NOT NULL,
                    until  TEXT NOT NULL,
                    PRIMARY KEY (person, item)
                ) STRICT""",
            ),
        ),
    ),
)


class LaterError(ValueError):
    """This cannot be set aside; ``code`` is ``invalid``, ``too_long`` or ``too_many``."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


def _text(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Later:
    store: Store
    settings: Settings

    def _until(self, when: str, now: datetime) -> datetime:
        zone = ZoneInfo(self.settings.text(TIMEZONE) or "UTC")
        day = now.astimezone(zone).date() + timedelta(days=DAYS[when])
        return datetime.combine(day, BACK_AT, zone)

    def _choices(self, since: str | None, now: datetime) -> list[dict[str, str]]:
        last = (datetime.fromisoformat(since) if since else now) + LONGEST
        ends = {when: self._until(when, now) for when in DAYS}
        return [{"when": when, "until": _text(end)} for when, end in ends.items() if end <= last]

    def listed(self, person: str, now: datetime | None = None) -> dict[str, Any]:
        """``choices`` for a thing that was not set aside before, and per thing that was: until
        when, since when, and the ``choices`` it still has."""
        now = now or datetime.now(UTC)
        with self.store.reading() as conn:
            rows = conn.execute(
                "SELECT item, at, since, until FROM later_item WHERE person = ?"
                " ORDER BY until, item",
                (person,),
            ).fetchall()
        return {
            "choices": self._choices(None, now),
            "items": [
                {
                    "item": str(item),
                    "at": str(at),
                    "since": str(since),
                    "until": str(until),
                    "choices": self._choices(str(since), now),
                }
                for item, at, since, until in rows
            ],
        }

    def put(
        self, person: str, item: str, at: str, when: str, now: datetime | None = None
    ) -> dict[str, Any]:
        """Set ``item`` aside as it was at ``at``; the time counts on when that is the same."""
        now = now or datetime.now(UTC)
        if not _ITEM.fullmatch(item) or not _AT.fullmatch(at) or when not in DAYS:
            raise LaterError("invalid", "give an item, its moment, and tomorrow or week")
        with self.store.unit() as conn:
            self._tidy(conn, person, now)
            row = conn.execute(
                "SELECT since FROM later_item WHERE person = ? AND item = ? AND at = ?",
                (person, item, at),
            ).fetchone()
            since = str(row[0]) if row else _text(now)
            until = {c["when"]: c["until"] for c in self._choices(since, now)}.get(when)
            if until is None:
                raise LaterError("too_long", "this was set aside for a week already")
            (held,) = conn.execute(
                "SELECT count(*) FROM later_item WHERE person = ? AND item <> ?", (person, item)
            ).fetchone()
            if held >= MOST:
                raise LaterError("too_many", "too many things are set aside already")
            conn.execute(
                "INSERT INTO later_item (person, item, at, since, until) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (person, item) DO UPDATE"
                " SET at = excluded.at, since = excluded.since, until = excluded.until",
                (person, item, at, since, until),
            )
        return self.listed(person, now)

    def back(self, person: str, item: str, now: datetime | None = None) -> dict[str, Any]:
        """Take ``item`` back now. ``since`` stays, so this does not start the week again."""
        now = now or datetime.now(UTC)
        with self.store.unit() as conn:
            conn.execute(
                "UPDATE later_item SET until = ? WHERE person = ? AND item = ? AND until > ?",
                (_text(now), person, item, _text(now)),
            )
        return self.listed(person, now)

    @staticmethod
    def _tidy(conn: sqlite3.Connection, person: str, now: datetime) -> None:
        conn.execute(
            "DELETE FROM later_item WHERE person = ? AND until < ?", (person, _text(now - KEEP))
        )
