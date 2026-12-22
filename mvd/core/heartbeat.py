"""Heartbeats of the background work (docs/design/product.md section 3.3, Background work).

MVD has work that runs from a timer or a loop: the monitoring run, ``mvd system watch``, the
daily exports, wake delivery. Each writes a heartbeat (job name, when) when it went through;
Settings > Background work shows the last run of each and says when one is late, with the
command that should run. A domain declares its jobs in its domain contract (:class:`Job`);
core only keeps the rows and judges them. Never an address, a path or a secret here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.settings import TopicStatus
from mvd.core.storage import Migration, Schema, Store

JOB_NAME = re.compile(r"[a-z]+\.[a-z_]+")

SCHEMA = Schema(
    "core_heartbeat",
    (
        Migration(
            1,
            "the last run of each background job",
            (
                """CREATE TABLE heartbeat (
                    job     TEXT PRIMARY KEY,
                    beat_at TEXT NOT NULL
                ) STRICT""",
            ),
        ),
    ),
)


@dataclass(frozen=True)
class Job:
    """One piece of background work a domain declares.

    ``name`` is ``<domain>.<job>``; ``label`` an i18n key; ``command`` what should run (shown
    as the fix when it is late); ``late_after`` how long without a run counts as stopped.
    ``required`` jobs must have run before Background work counts as set up. ``in_use`` says
    whether the job has anything to do on this server (``False``: "not used"). ``last_run``
    replaces the heartbeat row for a domain that keeps its own (monitoring)."""

    name: str
    label: str
    command: str
    late_after: timedelta
    required: bool = True
    in_use: Callable[[Any], bool] | None = None
    last_run: Callable[[Any], datetime | None] | None = None

    def __post_init__(self) -> None:
        if not JOB_NAME.fullmatch(self.name):
            raise ValueError(f"job name must be domain.job: {self.name!r}")


# Wake delivery runs in the server every 20 seconds (``mvd wake send`` from a timer when the
# server does not run); core's own job.
WAKE = Job("core.wake", "settings.job.wake", "mvd wake send", timedelta(minutes=5), required=False)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def beat(store: Store, job: str, at: datetime | None = None) -> None:
    """``job`` went through at ``at`` (now). Runs in the caller's transaction, if any."""
    when = (at or datetime.now(UTC)).astimezone(UTC).isoformat()
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO heartbeat (job, beat_at) VALUES (?, ?)"
            " ON CONFLICT (job) DO UPDATE SET beat_at = excluded.beat_at",
            (job, when),
        )


def beats(store: Store) -> dict[str, datetime]:
    with store.reading() as conn:
        rows = conn.execute("SELECT job, beat_at FROM heartbeat").fetchall()
    found: dict[str, datetime] = {}
    for job, at in rows:
        try:
            found[str(job)] = datetime.fromisoformat(str(at))
        except ValueError:
            continue  # an unreadable row reads as "never ran", not as a broken card
    return found


def _state(job: Job, last: datetime | None, now: datetime, used: bool) -> str:
    if not used:
        return "not_used"
    if last is None:
        return "not_set_up"
    return "problem" if now - last > job.late_after else "works"


def status(
    core: Any, jobs: Iterable[Job], now: datetime | None = None, store: Store | None = None
) -> TopicStatus:
    """The Background work line: one item per job (state, last run, the command), and a
    state for the card: a late job is a problem, a required job that never ran is not set
    up yet, otherwise it works."""
    now = now or datetime.now(UTC)
    rows = beats(store or core.store)
    items: list[Mapping[str, str]] = []
    states: list[tuple[Job, str]] = []
    for job in jobs:
        try:
            used = job.in_use(core) if job.in_use is not None else True
            last = job.last_run(core) if job.last_run is not None else rows.get(job.name)
            if last is not None:
                # Aware UTC, so comparing with ``now`` cannot fail; a naive time is UTC.
                last = last.replace(tzinfo=UTC) if last.tzinfo is None else last.astimezone(UTC)
        except Exception:  # noqa: BLE001 - one broken part must not hide the others
            used, last = True, None
        state = _state(job, last, now, used)
        states.append((job, state))
        item = {
            "job": job.name,
            "label": job.label,
            "state": state,
            "command": job.command,
            "late_after_minutes": str(int(job.late_after.total_seconds() // 60)),
            # An optional job that never ran is not a warning on the page.
            "required": "true" if job.required else "false",
        }
        if last is not None:
            item["last_run_at"] = _iso(last)
        items.append(item)
    if not states or all(s == "not_used" for _, s in states):
        return TopicStatus("background", "not_used", "settings.status.background.none")
    if any(s == "problem" for _, s in states):
        return TopicStatus(
            "background", "problem", "settings.status.background.stopped", items=tuple(items)
        )
    if any(s == "not_set_up" and job.required for job, s in states):
        return TopicStatus(
            "background", "not_set_up", "settings.status.background.never", items=tuple(items)
        )
    return TopicStatus("background", "works", "settings.status.background.runs", items=tuple(items))
