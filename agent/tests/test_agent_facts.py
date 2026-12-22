"""mvd-agent-facts and the disk_health check (synthetic smartctl output)."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import facts
from mvd_agent.checks.disk_health import DiskHealthCheck
from mvd_agent.checks.result import Result

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

SATA = {
    "serial_number": "MADE-UP-SERIAL",
    "model_name": "Made up disk",
    "smart_status": {"passed": True},
    "ata_smart_attributes": {
        "table": [
            {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 0x07D000000002}},
            {"id": 9, "raw": {"value": 40000}},
            {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 1}},
            {"id": 198, "name": "Offline_Uncorrectable", "raw": {"value": 1}},
        ]
    },
}
HOST_READS = {"id": 198, "name": "Host_Reads_GiB", "raw": {"value": 9}}
NVME = {
    "smart_status": {"passed": True},
    "nvme_smart_health_information_log": {
        "critical_warning": 0,
        "percentage_used": 76,
        "media_errors": 0,
    },
}


def message(words: str) -> dict[str, Any]:
    return {"smartctl": {"messages": [{"string": words, "severity": "information"}]}}


def test_only_real_fixed_disks_count(tmp_path: Path) -> None:
    for name, device, removable in (
        ("sda", True, "0"),
        ("nvme0n1", True, "0"),
        ("sdb", True, "1"),
        ("sr0", True, "0"),
        ("loop0", False, "0"),
        ("dm-0", False, "0"),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "removable").write_text(removable + "\n")
        if device:
            (tmp_path / name / "device").mkdir()
    (tmp_path / "nvme0c0n1" / "device").mkdir(parents=True)
    (tmp_path / "nvme0c0n1" / "hidden").write_text("1\n")
    assert facts.disk_names(tmp_path) == ["nvme0n1", "sda"]


@pytest.mark.parametrize(
    ("code", "data", "found"),
    [
        (0, SATA, {"state": "ok", "passed": True, "bad_sectors": 3}),
        (
            0,
            NVME,
            {
                "state": "ok",
                "passed": True,
                "critical_warning": 0,
                "wear_percent": 76,
                "bad_sectors": 0,
            },
        ),
        (8, {"smart_status": {"passed": False}}, {"state": "ok", "passed": False}),
        (16, SATA, {"state": "ok", "passed": False, "bad_sectors": 3}),
        (4, {"smart_status": {"passed": True}}, {"state": "ok", "passed": True, "partial": True}),
        (0, message("Device is in STANDBY mode, exit(0)"), {"state": "asleep"}),
        (0, {"smart_support": {"available": True, "enabled": False}}, {"state": "disabled"}),
        (0, {}, {"state": "error"}),
        (1, message("/dev/vda: Unable to detect device type"), {"state": "unsupported"}),
        (1, message("UNRECOGNIZED OPTION"), {"state": "error"}),
        (4, {"smart_support": {"available": False}}, {"state": "unsupported"}),
        (2, {}, {"state": "error"}),
        (0, [], {"state": "error"}),
    ],
)
def test_smartctl_output(code: int, data: Any, found: dict[str, Any]) -> None:
    assert facts.disk(code, json.dumps(data)) == found


def test_odd_values_are_left_out() -> None:
    odd = {
        "smart_status": {"passed": True},
        "ata_smart_attributes": {"table": ["x", {"id": 5}, HOST_READS]},
        "nvme_smart_health_information_log": {"percentage_used": -1, "media_errors": True},
    }
    assert facts.disk(0, json.dumps(odd)) == {"state": "ok", "passed": True}
    assert facts.disk(255, "") == {"state": "error"}


def test_collect_starts_only_the_fixed_program() -> None:
    asked: list[list[str]] = []

    def runner(argv: list[str]) -> tuple[int, str] | None:
        if argv[0] != "smartctl":
            return None
        asked.append(argv)
        return 0, json.dumps(SATA)

    found = facts.collect(NOW.timestamp(), {}, ["sda"], runner)
    assert [a[0] for a in asked] == ["smartctl"]
    assert asked[0][-1] == "/dev/sda"
    assert "MADE-UP" not in json.dumps(found)
    assert "Made up" not in json.dumps(found)
    assert facts.collect(0, {}, ["sda"], lambda argv: None)["disks"] is None


def test_a_sleeping_disk_keeps_its_last_verdict_for_a_week() -> None:
    asked: list[list[str]] = []
    answers = [SATA, message("Device is in STANDBY mode, exit(0)"), SATA]

    def runner(argv: list[str]) -> tuple[int, str] | None:
        if argv[0] != "smartctl":
            return None
        asked.append(argv)
        return 0, json.dumps(answers[len(asked) - 1])

    first = facts.collect(1000, {}, ["sda"], runner)
    second = facts.collect(2000, first, ["sda"], runner)
    assert second["disks"] == first["disks"]
    assert second["disks"]["sda"]["asked_at"] == 1000
    third = facts.collect(1000 + facts.ASLEEP_MAX, second, ["sda"], runner)
    assert third["disks"]["sda"]["asked_at"] == 1000 + facts.ASLEEP_MAX
    assert ["--nocheck=standby,0" in argv for argv in asked] == [False, True, False]


def test_a_program_that_hangs_is_left_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(facts, "TIMEOUT", 0.1)
    assert facts.run(["sleep", "5"]) == facts.FAILED
    assert facts.run(["true"]) == (0, "")


def test_root_does_not_run_what_others_can_change(tmp_path: Path) -> None:
    tmp_path.chmod(0o777)
    own = tmp_path / "facts.py"
    own.touch()
    assert facts.untrusted([own]) is not None
    link = tmp_path / "python"
    link.symlink_to("/usr/bin/env")
    assert facts.untrusted([link]) is not None
    assert facts.untrusted([Path("/usr/bin/env")]) is None


def test_a_program_in_the_environment_is_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "made-up-tool"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert facts.run(["made-up-tool"]) is None


def test_the_file_is_replaced_and_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(facts, "disk_names", list)
    monkeypatch.setattr(facts.facts_security, "collect", lambda *given: {})
    monkeypatch.setattr(facts, "untrusted", lambda paths: None)
    out = tmp_path / "facts.json"
    victim = tmp_path / "victim"
    victim.write_text("keep")
    (tmp_path / ".facts.json.tmp").symlink_to(victim)
    assert facts.main(["--out", str(out)]) == 0
    assert facts.main(["--out", str(out)]) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o640
    assert json.loads(out.read_text())["version"] == facts.VERSION
    assert victim.read_text() == "keep"
    assert facts.main(["--out", str(tmp_path / "none" / "x")]) == 1


# -- the check ----------------------------------------------------------------------------


def check(tmp_path: Path, found: Any, age: int = 60, **raw: Any) -> Result:
    path = tmp_path / "facts.json"
    path.write_text(
        json.dumps({"version": 1, "taken_at": int(NOW.timestamp()) - age, "disks": found})
    )
    return DiskHealthCheck(path).measure(raw, NOW, None)


GOOD = {"state": "ok", "passed": True, "bad_sectors": 0, "wear_percent": 10}


@pytest.mark.parametrize(
    ("disk", "status"),
    [
        (GOOD, "healthy"),
        ({"state": "asleep"}, "unknown"),
        ({**GOOD, "partial": True}, "healthy"),
        ({"state": "disabled"}, "unknown"),
        ({**GOOD, "bad_sectors": "3"}, "healthy"),
        ({**GOOD, "passed": False, "critical_warning": 2}, "degraded"),
        ({**GOOD, "bad_sectors": 1}, "degraded"),
        ({**GOOD, "wear_percent": 90}, "degraded"),
        ({**GOOD, "passed": False}, "failed"),
        ({**GOOD, "critical_warning": 4}, "failed"),
        ({"state": "error"}, "unknown"),
        ("odd", "unknown"),
    ],
)
def test_disk_health(tmp_path: Path, disk: Any, status: str) -> None:
    result = check(tmp_path, {"sda": disk, "sdb": GOOD})
    assert result.status == status
    if status not in ("healthy",):
        assert "sda" in result.summary_en
        assert "sdb" not in result.summary_en


def test_disk_limits_and_expected_disks(tmp_path: Path) -> None:
    assert check(tmp_path, {"sda": {**GOOD, "bad_sectors": 8}}, max_bad_sectors=8).status == (
        "healthy"
    )
    gone = check(tmp_path, {"sda": GOOD}, disks=["sda", "sdb"])
    assert (gone.status, gone.facts["sdb.state"]) == ("failed", "missing")
    silent = {"sda": GOOD, "sdb": {"state": "unsupported"}}
    assert check(tmp_path, silent).status == "healthy"
    assert check(tmp_path, silent, disks=["sdb"]).status == "unknown"


@pytest.mark.parametrize("disks", [{}, {"vda": {"state": "unsupported"}}])
def test_a_machine_whose_disks_say_nothing_is_not_a_problem(tmp_path: Path, disks: Any) -> None:
    result = check(tmp_path, disks)
    assert (result.status, result.facts) == ("healthy", {"available": False})


def test_not_measured_is_unknown(tmp_path: Path) -> None:
    missing = DiskHealthCheck(tmp_path / "none").measure({}, NOW, None)
    assert (missing.status, missing.facts["error"]) == ("unknown", "facts_missing")
    assert check(tmp_path, {}, age=4 * 3600).facts["error"] == "facts_old"
    assert check(tmp_path, {}, age=-7200).facts["error"] == "facts_old"
    assert check(tmp_path, None).facts["error"] == "smartctl_missing"
    for odd in ("", "[]", '{"version": 2}', '{"version": 1}'):
        (tmp_path / "odd").write_text(odd)
        result = DiskHealthCheck(tmp_path / "odd").measure({}, NOW, None)
        assert result.facts["error"] == "facts_unreadable"


@pytest.mark.parametrize(
    "raw",
    [{"disks": "sda"}, {"disks": ["/dev/sda"]}, {"max_bad_sectors": -1}, {"warn_wear_percent": 0}],
)
def test_disk_health_refuses_wrong_settings(tmp_path: Path, raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        check(tmp_path, {}, **raw)
