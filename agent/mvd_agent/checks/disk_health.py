"""Check type ``disk_health``: what the disks say about themselves (SMART).

Only root can ask a disk, so this reads the file of ``mvd-agent-facts``. ``failed`` when a disk
says it is failing or an expected disk is gone, ``degraded`` when it has bad sectors or is
nearly worn out. A disk that sleeps is judged by its last answer, at most a week
old. When no disk can report its health (a virtual machine) that is "not available", not a problem.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks import facts_file
from mvd_agent.checks.result import Fact, Previous, Result, not_available, only, positive
from mvd_agent.facts import DEFAULT_OUT, DISK, MAX_DISKS

STATES = ("ok", "unsupported")
TOO_HOT = 2  # the bit of an NVMe disk's warning that is only about its temperature


NUMBERS = ("bad_sectors", "wear_percent", "critical_warning")


def _number(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _expected(raw: Mapping[str, Any]) -> list[str]:
    names = raw.get("disks", [])
    if (
        not isinstance(names, list)
        or len(names) > MAX_DISKS
        or not all(isinstance(n, str) and DISK.fullmatch(n) for n in names)
    ):
        raise ValueError(f"disks must be a list of at most {MAX_DISKS} names such as sda")
    return names


def _bad_sectors(raw: Mapping[str, Any]) -> int:
    value = raw.get("max_bad_sectors", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("max_bad_sectors must be a whole number, 0 or more")
    return value


@dataclass(frozen=True)
class DiskHealthCheck:
    facts: Path = DEFAULT_OUT

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, {"disks", "max_bad_sectors", "warn_wear_percent"})
        expected = _expected(raw)
        max_bad = _bad_sectors(raw)
        max_wear = positive(raw, "warn_wear_percent", 90)
        try:
            disks = facts_file.read(self.facts, now).get("disks")
        except facts_file.FactsError as exc:
            return exc.result()
        if not isinstance(disks, dict):
            return Result(
                "unknown",
                "Not measured: smartctl is not installed",
                "Niet gemeten: smartctl is niet geïnstalleerd",
                facts={"error": "smartctl_missing"},
            )
        metrics: dict[str, float] = {}
        facts: dict[str, Fact] = {}
        failing = [name for name in expected if name not in disks]
        facts.update({f"{name}.state": "missing" for name in failing})
        worn: list[str] = []
        unclear: list[str] = []
        hot: list[str] = []
        for name, found in list(disks.items())[:MAX_DISKS]:
            if not DISK.fullmatch(name):
                continue
            state = found.get("state") if isinstance(found, dict) else None
            facts[f"{name}.state"] = state if state in (*STATES, "disabled") else "error"
            # A disk the registry names should answer; another one may be of a silent kind.
            if state not in STATES or (state == "unsupported" and name in expected):
                unclear.append(name)
            if state != "ok":
                continue
            if found.get("partial") is True:
                facts[f"{name}.partial"] = True  # not everything could be read
            numbers = {key: _number(found.get(key)) for key in NUMBERS}
            for key in ("bad_sectors", "wear_percent"):
                if key in found:
                    metrics[f"{name}.{key}"] = numbers[key]
            warning = numbers["critical_warning"]
            # smartctl calls an NVMe disk with any warning failing; hot is not broken.
            if (found.get("passed") is not True and warning != TOO_HOT) or warning & ~TOO_HOT:
                failing.append(name)
            elif numbers["bad_sectors"] > max_bad or numbers["wear_percent"] >= max_wear:
                worn.append(name)
            elif warning:
                hot.append(name)
        if failing:
            names = ", ".join(failing[:3])
            return Result(
                "failed",
                f"Disk is failing or gone: {names}",
                f"Schijf gaat stuk of is weg: {names}",
                metrics,
                facts,
            )
        if unclear:
            names = ", ".join(unclear[:3])
            return Result(
                "unknown",
                f"Health of the disk is not known: {names}",
                f"Gezondheid van de schijf is niet bekend: {names}",
                metrics,
                facts,
            )
        if worn:
            names = ", ".join(worn[:3])
            return Result(
                "degraded",
                f"Disk is wearing out: {names}",
                f"Schijf raakt versleten: {names}",
                metrics,
                facts,
            )
        if hot:
            names = ", ".join(hot[:3])
            return Result(
                "degraded",
                f"Disk is too hot: {names}",
                f"Schijf is te warm: {names}",
                metrics,
                facts,
            )
        if all(state == "unsupported" for state in facts.values()):
            return not_available(
                "Not available: no disk here reports its health",
                "Niet beschikbaar: geen schijf hier meldt zijn gezondheid",
            )
        return Result("healthy", "Disks are healthy", "Schijven zijn gezond", metrics, facts)
