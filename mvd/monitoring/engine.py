"""Ties observations to the rules and the store: one observation in, events out.

``apply`` writes several rows. Call it inside one transaction (``Core.perform`` for a
write action, ``Store.atomic`` for the command line) so the observation, the state and the
incident commit together.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from mvd.monitoring.model import MAX_AGE_SECONDS, Observation, ObservationError
from mvd.monitoring.registry import Check
from mvd.monitoring.rules import Event, Policy, should_notify, step
from mvd.monitoring.store import Incident, Ledger

# A source may run a little ahead; more than this is a clock fault, not a fact.
MAX_CLOCK_SKEW = 300


@dataclass(frozen=True)
class Applied:
    events: list[Event]
    notify: bool
    # The incident that was opened, worsened or closed by this observation.
    incident: Incident | None = None


def apply(ledger: Ledger, check: Check, obs: Observation, now: datetime, policy: Policy) -> Applied:
    """Store one observation and update the check."""
    if (obs.observed_at - now).total_seconds() > MAX_CLOCK_SKEW:
        raise ObservationError("observed_at lies in the future; check the clock of the source")
    if (now - obs.observed_at).total_seconds() > MAX_AGE_SECONDS:
        raise ObservationError("observed_at lies more than 7 days in the past")
    ledger.add_observation(check.id, obs)
    old = ledger.state(check.id)
    new, events = step(old, obs.effective_status(now), policy)
    incident: Incident | None = None
    for event in events:
        if event is Event.OPENED:
            opened = ledger.open_incident(
                check.id, check.system, check.severity, new.incident_status, now
            )
            incident = ledger.incident(opened)
        elif event is Event.WORSENED:
            ledger.update_incident(check.id, new.incident_status)
            incident = ledger.open_incident_of(check.id)
        elif event is Event.RECOVERED:
            incident = ledger.close_incident(check.id, now, by="monitoring", reason="recovered")
    notify = should_notify(new, events, now, policy, check.severity)
    if notify:
        new = replace(new, last_notified=now)
    ledger.save_state(check.id, new)
    return Applied(events, notify, incident)
