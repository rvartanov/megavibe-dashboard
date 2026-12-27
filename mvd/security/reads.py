"""Reading vault values with a credential: a limit, and a signal when it is unusual (#169).

A leaked token must not empty the vault in seconds, and nobody should have to notice it by
chance. For every caller with a credential of its own (the API with a bearer token, MCP and
the compatibility API; a person in the browser has the stricter limit of the page):

- **A limit** per principal, not per token: a renewed or second token gives no fresh count.
  It is a bucket of ``security.vault.reads_per_minute`` reads that fills up evenly, kept in
  the database, so every entrance and a restart share it. A miss counts too.
- **A signal** when a principal reaches the limit, or in the last 24 hours read many more
  different items, or read far more often, than in any 24 hours before: an event for the
  Concierge's cases and an urgent push to the people who can revoke its token. Its own
  history raises the bar only after :data:`SETTLED_DAYS` days, so a leak cannot pass for
  normal use the day after, and only up to :data:`CEILING` times the floor. Told
  again only when it has grown by half, so a caller that steadily reads a lot is told
  once, not every day.
- **A signal** about an admin vault token when the tokens it made in the last week
  together read many different items in 24 hours, or when it made many of them: each of
  those is a principal with a count of its own.

Items are counted by their keyed mark (:meth:`Vault.item_mark`), as in the audit log: the
database never holds an item name.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.push import PushError, both
from mvd.core.storage import Migration
from mvd.security.vault import Vault, VaultNotFound

log = logging.getLogger(__name__)

PER_MINUTE = "security.vault.reads_per_minute"
ITEMS_PER_DAY = "security.vault.items_per_day"
# Measured on a running estate (12-2026): one caller read at most 40 values in a minute and
# 103 in a day. Normal use stays below both.
DEFAULT_PER_MINUTE = 60
DEFAULT_ITEMS_PER_DAY = 40

HOUR = 3600
HISTORY_DAYS = 30
SETTLED_DAYS = 7  # how old reads must be before they count as usual
ITEMS_FACTOR = 3  # times the most different items in 24 hours that are usual
READS_FACTOR = 5  # the same for all reads
READS_FLOOR = 500
CEILING = 5  # times the floor: more than this is always told, whatever came before
TOKENS_PER_DAY = 5
MISS = ""  # what misses are counted under, instead of an item's mark

# How long a signal stands before the same amount is told again, in hours.
_TOLD_HOURS = {
    "limit": 24,
    "tokens": 24,
    "made": 24,
    "items": HISTORY_DAYS * 24,
    "reads": HISTORY_DAYS * 24,
}

EVENT = "security.vault.reads_unusual"
WHO_CAN_STOP_IT = "core.token.revoke"
LINK = "#/concierge"

MIGRATION = Migration(
    2,
    "reads of vault values per principal",
    (
        """CREATE TABLE vault_read_rate (
            principal TEXT PRIMARY KEY REFERENCES principal(id),
            room      REAL NOT NULL,
            at        REAL NOT NULL,
            -- The busiest usual 24 hours, worked out once an hour.
            usual_hour  INTEGER,
            usual_items INTEGER NOT NULL DEFAULT 0,
            usual_reads INTEGER NOT NULL DEFAULT 0
        ) STRICT""",
        # ``item`` is the keyed mark of an item, never its name; ``hour`` counts from 1970.
        """CREATE TABLE vault_read_hour (
            principal TEXT NOT NULL REFERENCES principal(id),
            hour      INTEGER NOT NULL,
            item      TEXT NOT NULL,
            reads     INTEGER NOT NULL,
            PRIMARY KEY (principal, hour, item)
        ) STRICT""",
        # The last signal per reason, and how much it was about.
        """CREATE TABLE vault_read_told (
            principal TEXT NOT NULL REFERENCES principal(id),
            why       TEXT NOT NULL CHECK (why IN ('limit', 'items', 'reads', 'tokens', 'made')),
            hour      INTEGER NOT NULL,
            amount    INTEGER NOT NULL,
            PRIMARY KEY (principal, why)
        ) STRICT""",
    ),
)


class TooManyReads(Exception):
    """The limit is reached; ``wait`` is the number of seconds until the next read."""

    def __init__(self, wait: int, limit: int) -> None:
        super().__init__(f"too many values read ({limit} a minute); try again in {wait} seconds")
        self.wait = wait
        self.limit = limit


class Reads:
    """Counts and limits reads. Use :meth:`get` as the step that ``perform`` runs, inside
    :meth:`watched`, so a signal is committed also when the read itself is refused."""

    def __init__(self, core: Core, clock: Callable[[], float] = time.time) -> None:
        self._core = core
        self._clock = clock

    def _setting(self, key: str, default: int) -> int:
        value = self._core.settings.value(key)
        return value if isinstance(value, int) else default

    def _hour(self) -> int:
        return int(self._clock() // HOUR)

    def get(self, who: Principal, vault: Vault, folder: str, name: str) -> str:
        """The value, counted; :class:`TooManyReads` when the limit is reached, before
        anything is decrypted."""
        return self._counted(who, vault, folder, name, vault.get)

    def notes(self, who: Principal, vault: Vault, folder: str, name: str) -> str:
        """The notes with it: for the limit and the counts the same as its value."""
        return self._counted(who, vault, folder, name, vault.notes)

    def _counted(
        self, who: Principal, vault: Vault, folder: str, name: str, get: Callable[[str, str], str]
    ) -> str:
        self._take(who)
        value = get(folder, name)
        self._count(who, vault.item_mark(folder, name))
        return value

    def _count(self, who: Principal, item: str) -> None:
        hour = self._hour()
        with self._core.store.unit() as conn:
            conn.execute(
                "INSERT INTO vault_read_hour (principal, hour, item, reads) VALUES (?, ?, ?, 1)"
                " ON CONFLICT (principal, hour, item) DO UPDATE SET reads = reads + 1",
                (who.id, hour, item),
            )
            conn.execute(
                "DELETE FROM vault_read_hour WHERE principal = ? AND hour <= ?",
                (who.id, hour - HISTORY_DAYS * 24),
            )

    def renamed(self, old: str, new: str) -> None:
        """A moved item has another mark. Its reads go along: it is still one item, and
        moving many must not look like somebody reading many new ones."""
        with self._core.store.unit() as conn:
            conn.execute(
                "INSERT INTO vault_read_hour (principal, hour, item, reads)"
                " SELECT principal, hour, ?, reads FROM vault_read_hour WHERE item = ?"
                " ON CONFLICT (principal, hour, item) DO UPDATE SET reads = reads + excluded.reads",
                (new, old),
            )
            conn.execute("DELETE FROM vault_read_hour WHERE item = ?", (old,))

    def _take(self, who: Principal) -> None:
        limit = self._setting(PER_MINUTE, DEFAULT_PER_MINUTE)
        with self._core.store.unit() as conn:
            now = self._clock()
            row = conn.execute(
                "SELECT room, at FROM vault_read_rate WHERE principal = ?", (who.id,)
            ).fetchone()
            room = float(limit)
            if row is not None:
                passed = max(0.0, now - float(row[1]))
                room = min(float(limit), float(row[0]) + passed * limit / 60)
            if room < 1:
                raise TooManyReads(max(1, math.ceil((1 - room) * 60 / limit)), limit)
            conn.execute(
                "INSERT INTO vault_read_rate (principal, room, at) VALUES (?, ?, ?)"
                " ON CONFLICT (principal) DO UPDATE SET room = excluded.room, at = excluded.at",
                (who.id, room - 1, now),
            )

    def _clock_set_back(self, who: Principal) -> None:
        """A last read in the future means the clock was set back. Fill up from now on: not
        at once, and not only when the clock gets there again."""
        with self._core.store.unit() as conn:
            now = self._clock()
            conn.execute(
                "UPDATE vault_read_rate SET at = ? WHERE principal = ? AND at > ?",
                (now, who.id, now),
            )

    @contextmanager
    def watched(self, who: Principal) -> Iterator[None]:
        """Around one ``perform`` of a read: afterwards, outside its transaction, say when
        the reads of ``who`` are unusual. A signal that fails never fails the read."""
        try:
            yield
        except TooManyReads as exc:
            limit = exc.limit
            self._quietly(lambda: self._clock_set_back(who))
            self._quietly(lambda: self._tell(who, "limit", limit, {"limit": limit}))
            raise
        except VaultNotFound:
            # ``perform`` rolled the count back with the failed read: count the miss after
            # all, so names cannot be tried without limit or unseen.
            with suppress(TooManyReads):
                self._take(who)
            self._count(who, MISS)
            self._look(who)
            raise
        self._look(who)

    def _look(self, who: Principal) -> None:
        # Apart, so a fault in one never hides what the other has to say.
        self._quietly(lambda: self._compare(who))
        self._quietly(lambda: self._compare_new_tokens(who))

    def _quietly(self, run: Callable[[], None]) -> None:
        try:
            run()
        except Exception:
            log.exception("could not signal unusual vault reads")

    def _compare(self, who: Principal) -> None:
        now = self._hour()
        items_floor = self._setting(ITEMS_PER_DAY, DEFAULT_ITEMS_PER_DAY)
        with self._core.store.reading() as conn:
            items, reads = conn.execute(
                "SELECT COUNT(DISTINCT NULLIF(item, '')), COALESCE(SUM(reads), 0)"
                " FROM vault_read_hour WHERE principal = ? AND hour > ? AND hour <= ?",
                (who.id, now - 24, now),
            ).fetchone()
        if items <= items_floor and reads <= READS_FLOOR:
            return
        usual_items, usual_reads = self._usual(who, now)
        if items > _bar(items_floor, ITEMS_FACTOR * usual_items):
            self._tell(who, "items", items, {"items": items, "usual": usual_items})
        if reads > _bar(READS_FLOOR, READS_FACTOR * usual_reads):
            self._tell(who, "reads", reads, {"reads": reads, "usual": usual_reads})

    def _compare_new_tokens(self, who: Principal) -> None:
        """When an admin vault token made the token of ``who`` in the last
        :data:`SETTLED_DAYS` days: what all its new tokens read together in 24 hours. New
        tokens have nothing that counts as usual, so the floor is the bar."""
        now = self._hour()
        floor = self._setting(ITEMS_PER_DAY, DEFAULT_ITEMS_PER_DAY)
        since = int(self._clock()) - SETTLED_DAYS * 24 * HOUR
        with self._core.store.reading() as conn:
            maker = conn.execute(
                "SELECT m.principal, m.ss_id FROM vault_token t"
                " JOIN vault_token m ON m.ss_id = t.issuer"
                " WHERE t.principal = ? AND t.created_at > ?",
                (who.id, since),
            ).fetchone()
            if maker is None:
                return
            items = conn.execute(
                "SELECT COUNT(DISTINCT NULLIF(r.item, '')) FROM vault_token t"
                " JOIN vault_read_hour r ON r.principal = t.principal"
                " WHERE t.issuer = ? AND t.created_at > ? AND r.hour > ? AND r.hour <= ?",
                (maker[1], since, now - 24, now),
            ).fetchone()[0]
        issuer = self._core.identities.get(str(maker[0]))
        if items > floor and issuer is not None:
            self._tell(issuer, "made", items, {"items": items})

    def _usual(self, who: Principal, now: int) -> tuple[int, int]:
        """The most different items and the most reads in 24 hours, at least
        :data:`SETTLED_DAYS` days ago. It only changes with the hour, so it is kept until
        the next one."""
        with self._core.store.unit() as conn:
            kept = conn.execute(
                "SELECT usual_items, usual_reads FROM vault_read_rate"
                " WHERE principal = ? AND usual_hour = ?",
                (who.id, now),
            ).fetchone()
            if kept is not None:
                return int(kept[0]), int(kept[1])
            before = conn.execute(
                "SELECT COUNT(DISTINCT NULLIF(item, '')), SUM(reads) FROM vault_read_hour"
                " WHERE principal = ? AND hour <= ? GROUP BY (? - hour) / 24",
                (who.id, now - SETTLED_DAYS * 24, now),
            ).fetchall()
            items = max((int(d[0]) for d in before), default=0)
            reads = max((int(d[1]) for d in before), default=0)
            conn.execute(
                "UPDATE vault_read_rate SET usual_hour = ?, usual_items = ?, usual_reads = ?"
                " WHERE principal = ?",
                (now, items, reads, who.id),
            )
        return items, reads

    def token_issued(self, issuer: Principal, ss_id: str) -> None:
        """After an admin vault token made a token: tell when it made many today. ``ss_id``
        is the issuer's id in the vault. Tokens the import brought in keep their own, older
        creation time and do not count."""

        def check() -> None:
            since = int(self._clock()) - 24 * HOUR
            with self._core.store.reading() as conn:
                made = conn.execute(
                    "SELECT COUNT(*) FROM vault_token WHERE issuer = ? AND created_at > ?",
                    (ss_id, since),
                ).fetchone()[0]
            if made > TOKENS_PER_DAY:
                self._tell(issuer, "tokens", made, {"tokens": made})

        self._quietly(check)

    def _tell(self, who: Principal, why: str, amount: int, data: dict[str, Any]) -> None:
        """The event and a push to who can act, once per principal and reason until the
        amount has grown by half or the signal is old (:data:`_TOLD_HOURS`). All in one
        transaction: a signal that reached nobody is not marked as told, so the next read
        tries again."""
        hour = self._hour()
        with self._core.store.unit() as conn:
            told = conn.execute(
                "SELECT hour, amount FROM vault_read_told WHERE principal = ? AND why = ?",
                (who.id, why),
            ).fetchone()
            if (
                told is not None
                and abs(hour - told[0]) < _TOLD_HOURS[why]
                and 2 * amount < 3 * told[1]
            ):
                return
            conn.execute(
                "INSERT INTO vault_read_told (principal, why, hour, amount) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (principal, why)"
                " DO UPDATE SET hour = excluded.hour, amount = excluded.amount",
                (who.id, why, hour, amount),
            )
            self._send(who, why, data)

    def _send(self, who: Principal, why: str, data: dict[str, Any]) -> None:
        subject = f"{who.kind.value}:{who.name}"
        event = self._core.events.publish(
            EVENT, who.actor, {"principal": subject, "why": why, **data}
        )
        arrived = False
        for person in self._core.identities.all():
            if person.kind is not Kind.PERSON or not self._core.permissions.allowed(
                person, WHO_CAN_STOP_IT
            ):
                continue
            try:
                sent = self._core.push.from_system(
                    person,
                    both("push.message.vault_reads"),
                    f"{subject}: {both('push.message.vault_reads.' + why)}",
                    LINK,
                    urgent=True,
                )
                arrived = arrived or sent["outcome"] != "dropped"
            except PushError as exc:
                log.warning("vault read signal not pushed: %s", exc)
        if event.failed and not arrived:
            raise RuntimeError("neither the case nor a push could be stored")


def _bar(floor: int, usual: int) -> int:
    return min(max(floor, usual), CEILING * floor)


def history(core: Core, vault: Vault, who: Principal) -> list[tuple[str, str, str, int]]:
    """What ``who`` read in the last :data:`HISTORY_DAYS` days: day, folder, item and how
    often, for an operator on the server after a leak. An item that is gone from the vault
    (or was renamed) shows as its mark, with an empty folder; reads of items that do not
    exist show with both empty."""
    names: dict[str, tuple[str, str]] = {MISS: ("", MISS)}
    for folder in vault.folders():
        try:
            for name in vault.names(folder):
                names[vault.item_mark(folder, name)] = (folder, name)
        except VaultNotFound:  # removed meanwhile
            continue
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT hour / 24, item, SUM(reads) FROM vault_read_hour WHERE principal = ?"
            " GROUP BY hour / 24, item",
            (who.id,),
        ).fetchall()
    return sorted(
        (_date(int(day)), *names.get(str(item), ("", str(item))), int(reads))
        for day, item, reads in rows
    )


def _date(day: int) -> str:
    return datetime.fromtimestamp(day * 24 * HOUR, UTC).date().isoformat()
