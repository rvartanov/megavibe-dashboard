"""Check type ``mirror``: do both disks of a mirror still hold everything (btrfs).

Read from the file of ``mvd-agent-facts``. A mirror keeps working when one disk is gone or
gives errors, so nobody notices by using it. ``failed`` when a disk is missing; ``degraded``
when a disk gave errors, when a part of the data is on one disk only, or when the check of all
data (scrub) found errors, was broken off or is too long ago.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks import facts_file
from mvd_agent.checks.result import Fact, Previous, Result, only, positive
from mvd_agent.facts import DEFAULT_OUT

MAX_DISKS = 16
# A check of all data whose file was not written for this long has stopped without saying so.
MAX_SILENT_DAYS = 0.25


def _count(value: Any) -> int | None:
    good = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if good else None


def _least(raw: Mapping[str, Any]) -> int:
    value = raw.get("mirror_disks", 2)
    if isinstance(value, bool) or not isinstance(value, int) or not 2 <= value <= MAX_DISKS:
        raise ValueError(f"mirror_disks must be a whole number from 2 to {MAX_DISKS}")
    return value


@dataclass(frozen=True)
class MirrorCheck:
    facts: Path = DEFAULT_OUT

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {"mirror_disks", "max_scrub_age_days"})
        least = _least(raw)
        max_age = positive(raw, "max_scrub_age_days", 40)
        try:
            found = facts_file.read(self.facts, now).get("mirrors")
        except facts_file.FactsError as exc:
            return exc.result()
        mirrors = [m for m in found if isinstance(m, dict)] if isinstance(found, list) else []
        if not mirrors:
            return Result(
                "unknown",
                "Not measured: no mirror (btrfs) was found on this machine",
                "Niet gemeten: op deze machine is geen spiegel (btrfs) gevonden",
                facts={"error": "no_mirror"},
            )
        # A disk that was taken out leaves a file system of one disk. So one on a single disk
        # is left out only when there is another that has the disks.
        size = [(_count(m.get("disks")) or 0) + (_count(m.get("missing")) or 0) for m in mirrors]
        several = [m for m, disks in zip(mirrors, size, strict=True) if disks > 1]
        results = [self._judge(m, least, max_age, now) for m in several or mirrors]
        order = ("failed", "unknown", "degraded", "healthy")
        return min(results, key=lambda result: order.index(result.status))

    def _judge(self, found: dict[str, Any], least: int, max_age: float, now: datetime) -> Result:
        disks, missing = _count(found.get("disks")) or 0, _count(found.get("missing")) or 0
        errors, single = _count(found.get("errors")), found.get("single")
        metrics: dict[str, float] = {"disks": disks, "missing": missing}
        facts: dict[str, Fact] = {"name": str(found.get("name"))[:40]}
        if errors is not None:
            metrics["disk_errors"] = errors

        def told(status: str, en: str, nl: str) -> Result:
            return Result(status, en, nl, metrics, facts)

        if not disks and not missing:
            return told(
                "unknown",
                "The state of the mirror could not be read",
                "De toestand van de spiegel was niet te lezen",
            )
        if missing or disks < least:
            total = max(least, disks + missing)
            return told(
                "failed",
                f"A disk of the mirror is missing: {disks} of {total} are there",
                f"Er ontbreekt een schijf van de spiegel: {disks} van {total} zijn er",
            )
        if errors is None or not isinstance(single, bool):
            return told(
                "unknown",
                "The state of the mirror could not be read",
                "De toestand van de spiegel was niet te lezen",
            )
        if errors:
            return told(
                "degraded",
                f"A disk of the mirror gave errors ({errors})",
                f"Een schijf van de spiegel gaf fouten ({errors})",
            )
        if single:
            return told(
                "degraded",
                "A part of the data is not mirrored",
                "Een deel van de gegevens is niet gespiegeld",
            )
        scrub = found.get("scrub")
        started = _count(scrub.get("started")) if isinstance(scrub, dict) else None
        if not isinstance(scrub, dict) or started is None:
            return told(
                "degraded",
                "All data of the mirror was never checked",
                "Alle gegevens van de spiegel zijn nog nooit nagekeken",
            )
        # While it runs its file is written every few seconds, and at first it says zero.
        written = _count(scrub.get("written")) or 0
        silent = max(now.timestamp() - written, 0) / 86400
        age = max(now.timestamp() - (started or written), 0) / 86400
        metrics["scrub_age_days"] = round(age, 1)
        wrong = _count(scrub.get("errors"))
        if wrong:
            metrics["scrub_errors"] = wrong
            return told(
                "degraded",
                f"The last check of all data found errors ({wrong})",
                f"De laatste controle van alle gegevens vond fouten ({wrong})",
            )
        # One that was broken off calls itself finished too.
        if scrub.get("canceled") is True or (
            scrub.get("finished") is not True and silent > MAX_SILENT_DAYS
        ):
            return told(
                "degraded",
                "The last check of all data did not finish",
                "De laatste controle van alle gegevens is niet afgemaakt",
            )
        if age > max_age:
            return told(
                "degraded",
                f"The last check of all data is {int(age)} days ago",
                f"De laatste controle van alle gegevens is {int(age)} dagen geleden",
            )
        return told("healthy", "The mirror is complete", "De spiegel is compleet")
