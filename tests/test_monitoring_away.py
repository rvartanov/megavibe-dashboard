"""A machine that may be away (a laptop that sleeps) is silent without an alarm."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd.app import build_core
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import validate_check
from mvd.monitoring.registry import Check, Registry, RegistryError, System
from mvd.monitoring.runner import SILENCE, measure
from mvd.monitoring.store import Ledger

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
CHECK = Check("laptop-disk", "laptop", "disk", 300, 2, {"away_days": 7}, via="laptop")


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    core = build_core(tmp_path / "data")
    yield Ledger(core.store)
    core.store.close()


def noted(ledger: Ledger, check: Check, now: datetime) -> list[str]:
    registry = Registry({"laptop": System("laptop", "Laptop", "machine")}, {check.id: check})
    return [m.observation.source for m in measure(registry, ledger, now, {}, check.id)]


def test_silence_is_noted_only_after_the_days_it_may_be_away(ledger: Ledger) -> None:
    assert noted(ledger, CHECK, T0) == [SILENCE]  # never heard of: that is told at once
    said = Observation(
        resource_id="laptop",
        source="agent.disk",
        observed_at=T0,
        fresh_for_seconds=900,
        status=Status.HEALTHY,
        summary_en="Fine",
        summary_nl="Goed",
    )
    ledger.add_observation(CHECK.id, said)
    assert noted(ledger, CHECK, T0 + timedelta(days=6)) == []
    assert noted(ledger, CHECK, T0 + timedelta(days=8)) == [SILENCE]
    always_on = replace(CHECK, settings={})
    assert noted(ledger, always_on, T0 + timedelta(hours=1)) == [SILENCE]


def test_the_days_are_a_whole_number_and_only_for_what_a_machine_measures() -> None:
    validate_check(CHECK)
    for wrong in (0, 366, 1.5, "7", True):
        with pytest.raises(RegistryError, match="away_days"):
            validate_check(replace(CHECK, settings={"away_days": wrong}))
    with pytest.raises(RegistryError):
        validate_check(Check("c", "laptop", "tcp", 60, 2, {"away_days": 7}))


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("mac_security", {"accept_off": ["SIP"]}, {"accept_off": ["Everything"]}),
        ("time_machine", {"warn_hours": 24}, {"warn_hours": 200}),
    ],
)
def test_the_settings_of_the_checks_of_a_mac(
    kind: str, good: dict[str, object], bad: dict[str, object]
) -> None:
    validate_check(replace(CHECK, type=kind, settings=good))
    with pytest.raises(RegistryError):
        validate_check(replace(CHECK, type=kind, settings=bad))
