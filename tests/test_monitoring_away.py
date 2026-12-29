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

SAID = Observation(
    resource_id="laptop",
    source="agent.disk",
    observed_at=T0,
    fresh_for_seconds=900,
    status=Status.HEALTHY,
    summary_en="Fine",
    summary_nl="Goed",
)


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
    ledger.add_observation(CHECK.id, SAID)
    assert noted(ledger, CHECK, T0 + timedelta(days=6)) == []
    assert noted(ledger, CHECK, T0 + timedelta(days=8)) == [SILENCE]
    # Noted once, it is noted at every next run, so the alarm does not wait for a week again.
    [first] = measure(
        Registry({"laptop": System("laptop", "Laptop", "machine")}, {CHECK.id: CHECK}),
        ledger, T0 + timedelta(days=8), {}, CHECK.id,
    )  # fmt: skip
    ledger.add_observation(CHECK.id, first.observation)
    assert noted(ledger, CHECK, T0 + timedelta(days=8, minutes=16)) == [SILENCE]


def test_an_always_on_machine_is_noted_as_before(ledger: Ledger) -> None:
    ledger.add_observation(CHECK.id, SAID)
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


def test_a_check_that_no_machine_measures_cannot_be_away(ledger: Ledger) -> None:
    push = Check("job", "laptop", "push", 300, 2, {"away_days": "7"})
    assert push.away == timedelta(0)
    ledger.add_observation(push.id, SAID)
    assert noted(ledger, push, T0 + timedelta(hours=1)) == [SILENCE]


def test_tidying_keeps_the_newest_result_and_not_the_last_stored(ledger: Ledger) -> None:
    ledger.add_observation(CHECK.id, replace(SAID, status=Status.FAILED))
    ledger.add_observation(CHECK.id, replace(SAID, observed_at=T0 - timedelta(hours=5)))
    assert ledger.prune(T0 + timedelta(days=31)) == 1
    kept = ledger.latest(CHECK.id)
    assert kept is not None
    assert (kept.status, kept.observed_at) == (Status.FAILED, T0)
