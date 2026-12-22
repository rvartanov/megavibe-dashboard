"""The port between machine agents and monitoring (issue #54).

Some checks can only be measured on the machine itself: a full disk, a failed service. The
system domain talks to the agents, the monitoring domain owns the checks, and neither imports
the other. Monitoring implements :class:`MachineChecks`, ``mvd.app`` wires it to
``Core.machine_checks``, and the system domain hands it what an agent asks and reports. The
system domain has checked by then which machine the agent is; this port checks that a result
belongs to a check of that machine.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mvd.core.identity import Kind, Principal

# The agent of machine ``server-a`` is the principal ``machine.server-a``.
PRINCIPAL_PREFIX = "machine."


def with_agent(principals: Iterable[Principal]) -> list[str]:
    """The names of the machines whose agent may report, out of all principals."""
    return sorted(
        p.name.removeprefix(PRINCIPAL_PREFIX)
        for p in principals
        if p.kind is Kind.AGENT and p.active and p.name.startswith(PRINCIPAL_PREFIX)
    )


def _nothing(actor: str) -> None:
    return None


@dataclass(frozen=True)
class Recorded:
    """What came of a report: per check id a code (``ok``, ``unknown_check``, ``too_soon`` or
    ``invalid``), what happened to incidents (for the audit), and the step to take after the
    commit (publishing events), given the actor."""

    answers: dict[str, str]
    events: tuple[str, ...] = ()
    after: Callable[[str], None] = _nothing


class MachineChecks(Protocol):
    def wanted(self, machine: str) -> list[dict[str, Any]]:
        """The checks this machine's agent measures: ``id``, ``type``, ``interval_seconds``
        and ``settings`` of each. Never raises: without usable checks the list is empty."""
        ...

    def news(self, machine: str, results: Sequence[Mapping[str, Any]]) -> bool:
        """Whether these results change what is known (another status, an incident that may
        open or close), so the report is a change to audit and not a sign of life."""
        ...

    def record(self, machine: str, results: Sequence[Mapping[str, Any]]) -> Recorded:
        """Store the results. Run inside one transaction."""
        ...

    def record_late(self, machine: str, results: Sequence[Mapping[str, Any]]) -> int:
        """Store results measured while MVD could not be reached, each with ``age_seconds``,
        as history only; how many were stored. Run inside one transaction."""
        ...
