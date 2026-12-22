"""The port between machine agents and the visitor counts of the public sites (issue #63).

``mvd-agent-visits`` counts on the machine that serves the sites and hands over totals per site
and day. The system domain talks to the agents, the monitoring domain keeps the totals, and
neither imports the other: monitoring implements :class:`Visits`, ``mvd.app`` wires it to
``Core.visits``. There is never an address or anything else about one visitor in it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Protocol

# The totals of a site on a day, and its lists: what was opened, where from, with what.
COUNTS = ("visitors", "views", "downloads", "bots", "own")
KINDS = (
    "page",
    "referrer",
    "search",
    "country",
    "device",
    "browser",
    "download",
    "error",
)


class Visits(Protocol):
    def record(self, machine: str, day: date, sites: Sequence[Mapping[str, Any]]) -> int:
        """Store the totals of these sites for one day, in place of what this machine sent
        before for that day; how many were stored. A day never gets smaller, so a machine
        that lost its counts cannot take history away. A day that is too old or still to come
        is a ``ValueError``. Run inside one transaction."""
        ...
