"""The port between machine agents and the list of devices on the home network (issue #382).

The agent of a machine that is always on reads which devices its own network already told it
about. The system domain talks to the agents, the monitoring domain keeps the list, and neither
imports the other: monitoring implements :class:`HomeDevices`, ``mvd.app`` wires it to
``Core.home_devices``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol


class HomeDevices(Protocol):
    def ask(self, machine: str) -> list[str]:
        """The addresses this machine asks for a sign of life: of devices that were added."""
        ...

    def record(self, machine: str, found: Sequence[Mapping[str, Any]]) -> int:
        """Store what the machine saw: ``mac``, ``address``, ``ago`` (seconds) and ``name`` of
        each; how many were stored. Run inside one transaction."""
        ...
