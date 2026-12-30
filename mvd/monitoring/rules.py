"""Alert rules.

- An incident opens after `open_after` non-healthy runs in a row (default 2), so one
  hiccup never wakes anyone.
- It closes after `close_after` healthy runs in a row (default 2).
- An open incident is mailed again at most once an hour at severity 1, and once a day at the
  others: a mail an hour about what can wait teaches a person to look away.
- Quiet hours (default 23:00-08:00 local time) hold back notices, except severity 1;
  held notices go out together when the quiet hours end.

Everything here is pure: state in, state and events out. No clock, no database.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from mvd.monitoring.model import Status, worst


@dataclass(frozen=True)
class Policy:
    open_after: int = 2
    close_after: int = 2
    remind_minutes: int = 60  # severity 1
    remind_calm_minutes: int = 24 * 60  # every other severity
    quiet_start: time = time(23, 0)
    quiet_end: time = time(8, 0)
    timezone: str = "Europe/Amsterdam"

    def __post_init__(self) -> None:
        if self.open_after < 1 or self.close_after < 1:
            raise ValueError("open_after and close_after must be at least 1")
        if self.remind_minutes < 1 or self.remind_calm_minutes < 1:
            raise ValueError("remind_minutes and remind_calm_minutes must be at least 1")
        ZoneInfo(self.timezone)  # raises for an unknown zone


@dataclass(frozen=True)
class CheckState:
    """What the domain remembers about one check between runs."""

    bad_streak: int = 0
    good_streak: int = 0
    incident_open: bool = False
    incident_status: Status = Status.HEALTHY
    last_notified: datetime | None = None


class Event(enum.StrEnum):
    OPENED = "opened"
    WORSENED = "worsened"
    RECOVERED = "recovered"


def step(state: CheckState, status: Status, policy: Policy) -> tuple[CheckState, list[Event]]:
    """Apply one run's status to the state of a check."""
    events: list[Event] = []
    if status.is_healthy:
        new = replace(state, bad_streak=0, good_streak=state.good_streak + 1)
        if new.incident_open and new.good_streak >= policy.close_after:
            new = replace(new, incident_open=False, incident_status=Status.HEALTHY)
            events.append(Event.RECOVERED)
        return new, events

    new = replace(state, bad_streak=state.bad_streak + 1, good_streak=0)
    if not new.incident_open:
        if new.bad_streak >= policy.open_after:
            new = replace(new, incident_open=True, incident_status=status)
            events.append(Event.OPENED)
    elif status.rank > new.incident_status.rank:
        new = replace(new, incident_status=worst([status, new.incident_status]))
        events.append(Event.WORSENED)
    return new, events


def in_quiet_hours(now: datetime, policy: Policy) -> bool:
    local = now.astimezone(ZoneInfo(policy.timezone)).time()
    start, end = policy.quiet_start, policy.quiet_end
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end


def should_notify(
    state: CheckState,
    events: list[Event],
    now: datetime,
    policy: Policy,
    severity: int,
) -> bool:
    """Whether to send a notice now. Severity 1 is the most urgent and ignores quiet hours."""
    if severity != 1 and in_quiet_hours(now, policy):
        return False
    if events:
        return True
    if not state.incident_open:
        return False
    if state.last_notified is None:
        return True
    minutes = policy.remind_minutes if severity == 1 else policy.remind_calm_minutes
    # A notice from the future was sent while the clock ran ahead: do not wait for that day.
    return abs(now - state.last_notified) >= timedelta(minutes=minutes)
