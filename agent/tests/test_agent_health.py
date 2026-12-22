"""The machine health checks: timers, load, temperature and backups (synthetic input)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mvd_agent.checks.backup import BackupCheck, markers
from mvd_agent.checks.load import LoadCheck
from mvd_agent.checks.result import Result
from mvd_agent.checks.temperature import TemperatureCheck
from mvd_agent.checks.timers import TimersCheck

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
HOUR = 3600


# -- load ---------------------------------------------------------------------------------


def load(fifteen: float, cpus: int | None = 4, **raw: Any) -> Result:
    return LoadCheck(lambda: (99.0, 50.0, fifteen), lambda: cpus).measure(raw, NOW, None)


@pytest.mark.parametrize(
    ("fifteen", "status"),
    [(1.0, "healthy"), (5.9, "healthy"), (6.0, "degraded"), (16.0, "failed")],
)
def test_load_counts_the_quarter_of_an_hour_per_processor(fifteen: float, status: str) -> None:
    assert load(fifteen).status == status


def test_load_limits_come_from_the_registry() -> None:
    assert load(3.0, warn_per_cpu=0.5, fail_per_cpu=0.7).status == "failed"
    assert load(1.0, cpus=None).metrics["load_per_cpu"] == 1.0


@pytest.mark.parametrize(
    "raw",
    [
        {"warn_per_cpu": 5},
        {"warn_per_cpu": 0},
        {"warn_per_cpu": True},
        {"warn_per_cpu": float("nan")},
        {"command": "uptime"},
    ],
)
def test_load_refuses_wrong_settings(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        LoadCheck().measure(raw, NOW, None)


def test_load_that_cannot_be_read_is_unknown() -> None:
    def broken() -> tuple[float, float, float]:
        raise OSError

    assert LoadCheck(broken).measure({}, NOW, None).status == "unknown"


# -- temperature --------------------------------------------------------------------------


def chip(root: Path, number: int, name: str, *values: str) -> None:
    folder = root / "hwmon" / f"hwmon{number}"
    folder.mkdir(parents=True)
    (folder / "name").write_text(name + "\n")
    for i, value in enumerate(values, 1):
        (folder / f"temp{i}_input").write_text(value + "\n")


def test_temperature_takes_the_hottest_processor_sensor(tmp_path: Path) -> None:
    chip(tmp_path, 0, "coretemp", "45000", "83000")
    chip(tmp_path, 1, "nvme", "99000")
    result = TemperatureCheck(tmp_path).measure({}, NOW, None)
    assert (result.status, result.metrics["celsius"]) == ("degraded", 83.0)
    disk = {"sensors": ["nvme"], "warn_celsius": 70, "fail_celsius": 80}
    assert TemperatureCheck(tmp_path).measure(disk, NOW, None).status == "failed"


def test_temperature_reads_a_thermal_zone(tmp_path: Path) -> None:
    zone = tmp_path / "thermal" / "thermal_zone0"
    zone.mkdir(parents=True)
    (zone / "type").write_text("cpu-thermal\n")
    (zone / "temp").write_text("51000\n")
    result = TemperatureCheck(tmp_path).measure({}, NOW, None)
    assert (result.status, result.metrics["celsius"]) == ("healthy", 51.0)


def test_a_machine_without_a_sensor_is_not_a_problem(tmp_path: Path) -> None:
    chip(tmp_path, 0, "nvme", "40000")
    result = TemperatureCheck(tmp_path).measure({}, NOW, None)
    assert result.status == "healthy"
    assert result.facts == {"available": False}
    assert "Not available" in result.summary_en


@pytest.mark.parametrize("value", ["", "nonsense", "-128000", "999000"])
def test_a_broken_sensor_is_unknown(tmp_path: Path, value: str) -> None:
    chip(tmp_path, 0, "coretemp", value)
    assert TemperatureCheck(tmp_path).measure({}, NOW, None).status == "unknown"


@pytest.mark.parametrize("sensors", ["coretemp", [], ["../x"], [1]])
def test_temperature_refuses_wrong_sensor_names(tmp_path: Path, sensors: Any) -> None:
    with pytest.raises(ValueError, match="sensors"):
        TemperatureCheck(tmp_path).measure({"sensors": sensors}, NOW, None)


# -- timers -------------------------------------------------------------------------------


def block(last: str, load: str = "loaded", active: str = "active") -> str:
    return f"Id=x.timer\nLoadState={load}\nActiveState={active}\nLastTriggerUSec={last}\n"


def ago(hours: float) -> str:
    return f"@{int(NOW.timestamp() - hours * HOUR)}"


def timers(*blocks: str, uptime: float | None = 1000 * HOUR) -> Result:
    names = {f"job-{i}.timer": 26 for i in range(len(blocks))}
    check = TimersCheck(lambda asked: "\n".join(blocks), lambda: uptime)
    return check.measure({"timers": names}, NOW, None)


def test_timers_on_time() -> None:
    result = timers(block(ago(3)), block(ago(25)))
    assert result.status == "healthy"
    assert result.metrics == {"job-0.timer.hours_ago": 3.0, "job-1.timer.hours_ago": 25.0}


@pytest.mark.parametrize(
    ("text", "state"),
    [
        (block(ago(27)), "late"),
        (block("", load="not-found", active="inactive"), "missing"),
        (block(ago(1), active="inactive"), "inactive"),
        (block(""), "never_ran"),
    ],
)
def test_a_timer_that_did_not_run_is_failed(text: str, state: str) -> None:
    result = timers(block(ago(1)), text)
    assert result.status == "failed"
    assert result.facts["job-1.timer.state"] == state
    assert "job-1.timer" in result.summary_nl
    assert "job-0.timer" not in result.summary_nl


def test_after_a_restart_a_timer_gets_its_full_time() -> None:
    assert timers(block(""), uptime=2 * HOUR).facts["job-0.timer.state"] == "waiting"
    assert timers(block("n/a"), uptime=2 * HOUR).status == "healthy"
    assert timers(block(""), uptime=None).status == "unknown"


def test_timers_that_cannot_be_read_are_unknown() -> None:
    assert TimersCheck(lambda n: None).measure({"timers": {"a.timer": 1}}, NOW, None).status == (
        "unknown"
    )
    assert timers(block("Mon 2026-01-12")).status == "unknown"
    assert timers(block(ago(-2))).status == "unknown"


def test_a_long_list_of_late_timers_stays_short() -> None:
    result = timers(*[block(ago(99))] * 20)
    assert "(+17)" in result.summary_en
    assert len(result.metrics) <= 50
    assert len(result.facts) <= 50


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"timers": {}},
        {"timers": ["a.timer"]},
        {"timers": {"a.service": 1}},
        {"timers": {"--root=x.timer": 1}},
        {"timers": {"a.timer": 0}},
        {"timers": {"a.timer": "26"}},
        {"timers": {f"{i}.timer": 1 for i in range(21)}},
    ],
)
def test_timers_refuse_wrong_settings(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        TimersCheck(lambda n: None).measure(raw, NOW, None)


# -- backups ------------------------------------------------------------------------------


def touched(path: Path, hours: float) -> Path:
    path.touch()
    when = NOW.timestamp() - hours * HOUR
    os.utime(path, (when, when))
    return path


BOTH = {"marker": "nightly", "restore_marker": "restore"}


@pytest.mark.parametrize(
    ("backup", "restore", "status"),
    [
        (2, 24, "healthy"),
        (27, 24, "failed"),
        (None, 24, "failed"),
        (2, 36 * 24, "degraded"),
        (2, None, "degraded"),
        (-1, 24, "unknown"),
        (2, -1, "unknown"),
    ],
)
def test_backup_age(
    tmp_path: Path, backup: float | None, restore: float | None, status: str
) -> None:
    paths = {"nightly": tmp_path / "a", "restore": tmp_path / "b"}
    if backup is not None:
        touched(paths["nightly"], backup)
    if restore is not None:
        touched(paths["restore"], restore)
    assert BackupCheck(paths).measure(BOTH, NOW, None).status == status


def test_backup_says_how_old(tmp_path: Path) -> None:
    check = BackupCheck({"nightly": touched(tmp_path / "a", 75)})
    result = check.measure({"marker": "nightly"}, NOW, None)
    assert result.summary_nl == "Laatste geslaagde back-up is 3 dagen oud"
    assert result.metrics == {"backup_age_hours": 75.0}


def test_backup_only_looks_at_configured_markers(tmp_path: Path) -> None:
    secret = touched(tmp_path / "other", 1)
    result = BackupCheck({}).measure({"marker": "nightly"}, NOW, None)
    assert (result.status, result.facts) == ("unknown", {"error": "not_configured"})
    with pytest.raises(ValueError, match="marker"):
        BackupCheck({}).measure({"marker": str(secret)}, NOW, None)
    folder = BackupCheck({"nightly": tmp_path}).measure({"marker": "nightly"}, NOW, None)
    assert folder.facts == {"error": "not_a_file"}


def test_marker_pairs() -> None:
    assert markers(["nightly=/var/lib/backup/ok"]) == {"nightly": Path("/var/lib/backup/ok")}
    for wrong in (["nightly"], ["nightly=relative"], ["A=/x"], ["a=/x", "a=/y"]):
        with pytest.raises(ValueError, match="marker"):
            markers(wrong)


@pytest.mark.parametrize(
    "raw", [{}, {"marker": "a", "restore_max_age_days": 3}, {"marker": "a", "max_age_hours": -1}]
)
def test_backup_refuses_wrong_settings(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        BackupCheck({}).measure(raw, NOW, None)
