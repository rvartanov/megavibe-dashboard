"""Dates in the registers that come up: who watches the estate hears in time (issue #165).

A date field marked ``due`` tells ahead: when the date is 30 days away, again at 7 days and
at 1 day, and once it has passed. ``warn_days`` on the field sets other days for that
register, and an empty list turns it off. :func:`tell` publishes ``docs.date.due`` for every
such date and then ``docs.dates.checked`` with all of them, so whoever listens can let go of
the rest: a date that moved, an entry that was retired, a field that is gone. It runs from
the ``mvd system watch`` timer and after a change to a register. No AI, and only names and
dates: never another field of the entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from mvd.core.context import Core
from mvd.core.storage import utc_now
from mvd.docs.registers import WARN_DAYS, Registers

# The soonest dates to come only, so a long register never crowds out the other cases.
MAX_TOLD = 50


@dataclass(frozen=True)
class Coming:
    """One date that comes up. ``within`` is the warning it is at: the smallest number of
    ``warn_days`` that covers it, or 0 once the date has passed."""

    day: date
    register: str
    key: str
    field: str
    within: int

    def names(self) -> dict[str, str]:
        return {"register": self.register, "key": self.key, "field": self.field}


def warn_days(field: Mapping[str, Any]) -> list[int]:
    """The days ahead a field warns at; none when it is not a due date."""
    if field.get("type") != "date" or field.get("due") is not True:
        return []
    days = field.get("warn_days", WARN_DAYS)
    return [d for d in days if type(d) is int and d > 0] if isinstance(days, list | tuple) else []


def coming(book: Registers, today: date) -> list[Coming]:
    """Every date in the registers that comes up or has passed, soonest first."""
    found: list[Coming] = []
    for listed in book.registers():
        name = str(listed["name"])
        fields = [(str(f["name"]), warn_days(f)) for f in book.register(name).fields]
        fields = [(field, days) for field, days in fields if days]
        if not fields:
            continue
        for entry in book.entries(name):
            for field, days in fields:
                try:
                    day = date.fromisoformat(str(entry.data.get(field, "")))
                except ValueError:
                    continue
                left = (day - today).days
                if left <= max(days):
                    within = 0 if left < 0 else min(d for d in days if d >= left)
                    found.append(Coming(day, name, entry.key, field, within))
    return sorted(found, key=lambda c: (c.day, c.register, c.key, c.field))


def tell(core: Core, actor: str, today: date | None = None) -> int:
    """Publish the dates that come up or have passed; how many are still to come."""
    found = coming(Registers(core.store), today or date.fromisoformat(utc_now()[:10]))
    ahead = [c for c in found if c.within]
    for item in [*ahead[:MAX_TOLD], *(c for c in found if not c.within)]:
        core.events.publish(
            "docs.date.due",
            actor,
            {**item.names(), "day": item.day.isoformat(), "within": item.within},
        )
    core.events.publish("docs.dates.checked", actor, {"coming": [c.names() for c in found]})
    return len(ahead)


# Ready-made registers. The title and text are for people, so in both languages; field names
# are the same everywhere.
TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "name": "expiry",
        "title": {"en": "Expiry dates", "nl": "Verloopdatums"},
        "about": {
            "en": "What runs out and who renews it: keys, external sign-ins, subscriptions."
            " MVD warns 30 days, 7 days and 1 day ahead. Never a secret itself: name the"
            " vault item.",
            "nl": "Wat verloopt en wie het vernieuwt: sleutels, externe logins, abonnementen."
            " MVD waarschuwt 30 dagen, 7 dagen en 1 dag vooraf. Nooit een geheim zelf: noem"
            " het kluisitem.",
        },
        "fields": [
            {"name": "what", "type": "text", "required": True},
            {"name": "used_in", "type": "text", "required": True},
            {
                "name": "expires",
                "type": "date",
                "required": True,
                "due": True,
                "warn_days": list(WARN_DAYS),
            },
            {"name": "renewed_by", "type": "participant", "required": True},
            {"name": "vault_item", "type": "text", "required": False},
        ],
    },
)
