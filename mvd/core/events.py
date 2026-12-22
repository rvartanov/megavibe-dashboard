"""Events between domains: a small in-process publish and subscribe.

Domains tell each other things through events (``monitoring.incident.opened``),
never by calling each other's internals. A subscriber that fails does not stop
the others; its error is logged. Durable delivery (for webhooks and agents)
comes with the communication domain.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

log = logging.getLogger(__name__)
EVENT_NAME = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){2}")


@dataclass(frozen=True)
class Event:
    name: str
    actor: str
    data: Mapping[str, Any]
    # How many handlers failed, in the event that ``publish`` returns.
    failed: int = 0


Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, name: str, handler: Handler) -> None:
        """``name`` is an event name or ``*`` for every event."""
        self._handlers[name].append(handler)

    def publish(self, name: str, actor: str, data: Mapping[str, Any] | None = None) -> Event:
        if not EVENT_NAME.fullmatch(name):
            raise ValueError(f"event name must be domain.object.verb: {name!r}")
        event = Event(name, actor, dict(data or {}))
        failed = 0
        for handler in [*self._handlers.get(name, ()), *self._handlers.get("*", ())]:
            try:
                handler(event)
            except Exception:
                log.exception("event handler failed for %s", name)
                failed += 1
        return replace(event, failed=failed)
