"""The checks the agent measures on its machine: when, how, and what happens when one hangs."""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mvd_agent.checks import TYPES, Rounds, host
from mvd_agent.checks.result import Previous, Result

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def check(cid: str = "a.x", kind: str = "x", interval: int = 60, **settings: Any) -> dict[str, Any]:
    return {"id": cid, "type": kind, "interval_seconds": interval, "settings": settings}


def ok(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
    return Result("healthy", "Fine", "Goed")


# -- MVD away for a while -------------------------------------------------------------------


def test_results_are_kept_while_mvd_is_away_one_per_interval() -> None:
    clock = Clock()
    rounds = Rounds({"x": ok}, clock)
    rounds.run([check(interval=300)])
    rounds.delivered()
    for _ in range(15):
        clock.now += 60
        rounds.again()
        rounds.undelivered()
    # Back: MVD gets a new result first, then the three it missed, oldest first.
    clock.now += 60
    assert len(rounds.run([check(interval=300)])) == 1
    rounds.delivered({"a.x": "ok"})
    late = rounds.late()
    assert [r["age_seconds"] for r in late] == [660, 360, 60]
    assert {r["check"] for r in late} == {"a.x"}
    rounds.late_delivered(2)
    assert [r["age_seconds"] for r in rounds.late()] == [60]
    rounds.late_delivered(1)
    assert rounds.late() == []


def test_while_mvd_is_away_a_check_runs_once_per_interval() -> None:
    clock, runs = Clock(), [0]

    def count(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        runs[0] += 1
        return ok(settings, now, previous)

    rounds = Rounds({"x": count}, clock)
    rounds.run([check(interval=3600)])
    rounds.undelivered()
    for _ in range(119):
        clock.now += 60
        rounds.again()
        rounds.undelivered()
    assert runs[0] == 2
    # Back again: MVD gets a new result at once.
    assert len(rounds.run([check(interval=3600)])) == 1


def test_an_empty_list_loses_nothing_but_another_type_does() -> None:
    rounds = Rounds({"x": ok}, Clock())
    rounds.run([check(), check("a.y")])
    rounds.undelivered()
    rounds.run([])
    assert rounds.late() == []  # MVD would not know what to do with them now
    rounds.run([check(), check("a.y")])
    assert len(rounds.late()) == 2
    rounds.run([check(kind="z"), check("a.y")])
    assert [r["check"] for r in rounds.late()] == ["a.y"]


def test_what_is_too_old_or_no_longer_asked_is_not_sent() -> None:
    clock = Clock()
    rounds = Rounds({"x": ok}, clock)
    rounds.run([check(), check("a.y")])
    rounds.undelivered()
    rounds.run([check()])
    assert [r["check"] for r in rounds.late()] == ["a.x"]
    clock.now += 8 * 86400
    assert rounds.late() == []


def test_never_more_entries_than_mvd_takes() -> None:
    def many(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        return Result(
            "healthy",
            "Fine",
            "Goed",
            {"n": float("nan")} | {f"m{i}": 1.0 for i in range(80)},
            {"n" * 200: 1},
        )

    (result,) = Rounds({"x": many}, Clock()).run([check()])
    assert (len(result["metrics"]), result["facts"]) == (50, {})


# -- rounds ---------------------------------------------------------------------------------


def test_a_check_is_measured_when_due_and_stays_due_until_delivered() -> None:
    clock = Clock()
    rounds = Rounds({"x": ok}, clock)
    assert [r["check"] for r in rounds.run([check()])] == ["a.x"]
    assert len(rounds.run([check()])) == 1  # MVD never got it
    rounds.delivered()
    clock.now += 59
    assert rounds.run([check()]) == []
    clock.now += 1
    assert len(rounds.run([check()])) == 1


def test_a_result_mvd_called_too_soon_stays_due() -> None:
    rounds = Rounds({"x": ok}, Clock())
    rounds.run([check(), check("a.y")])
    rounds.delivered({"a.x": "too_soon", "a.y": "ok"})
    assert [r["check"] for r in rounds.run([check(), check("a.y")])] == ["a.x"]


def test_a_type_gets_its_previous_measurement() -> None:
    clock, wall = Clock(), [NOW]
    seen: list[Previous | None] = []

    def counter(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        seen.append(previous)
        return Result("healthy", "", "", {"octets": 5})

    rounds = Rounds({"x": counter}, clock, now=lambda: wall[0])
    rounds.run([check()])
    rounds.delivered()
    clock.now += 60
    wall[0] += timedelta(seconds=60)
    rounds.run([check()])
    assert seen == [None, Previous(NOW, {"octets": 5})]


def test_an_unknown_type_and_a_crash_are_reported_as_unknown() -> None:
    def broken(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        raise RuntimeError("secret detail")

    found = Rounds({"x": broken}).run([check(), check("a.y", "new")])
    assert [r["status"] for r in found] == ["unknown", "unknown"]
    assert "secret detail" not in str(found)


def test_a_hanging_check_does_not_hold_up_the_others_or_pile_up() -> None:
    release = threading.Event()
    starts: list[int] = []

    def hang(settings: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        starts.append(1)
        release.wait(30)
        return Result("healthy", "", "")

    rounds = Rounds({"hang": hang, "x": ok}, limit=0.05)
    wanted = [check("a.hang", "hang"), check()]
    assert [r["status"] for r in rounds.run(wanted)] == ["unknown", "healthy"]
    assert [r["status"] for r in rounds.run(wanted)] == ["unknown", "healthy"]
    assert len(starts) == 1
    release.set()


@pytest.mark.parametrize("wanted", [None, "x", [None, {"id": "a"}, {**check(), "settings": []}]])
def test_an_older_or_odd_server_gives_no_checks(wanted: object) -> None:
    assert Rounds({"x": ok}).run(wanted) == []


def test_summaries_hold_no_control_characters() -> None:
    rounds = Rounds({"x": lambda s, n, p: Result("healthy", "a\nb\x1b", "c" * 900)})
    (sent,) = rounds.run([check()])
    assert sent["summary_en"] == "a b "
    assert len(sent["summary_nl"]) == 500


# -- the machine ------------------------------------------------------------------------------


def statvfs(blocks: int, free: int, avail: int, files: int = 0, ffree: int = 0) -> Any:
    return os.statvfs_result((4096, 4096, blocks, free, avail, files, ffree, ffree, 0, 255))


@pytest.mark.parametrize(
    ("found", "status", "percent"),
    [
        (statvfs(1000, 500, 500), "healthy", 50.0),
        (statvfs(1000, 200, 150), "degraded", 84.2),  # 5% kept for root counts as gone
        (statvfs(1000, 50, 50), "failed", 95.0),
        (statvfs(1000, 900, 900, files=100, ffree=2), "failed", 10.0),  # out of inodes
        (statvfs(0, 0, 0), "healthy", 0.0),
    ],
)
def test_disk(monkeypatch: pytest.MonkeyPatch, found: Any, status: str, percent: float) -> None:
    monkeypatch.setattr(os, "statvfs", lambda path: found)
    got = host.disk({}, NOW, None)
    assert (got.status, got.metrics["used_percent"]) == (status, percent)


def test_disk_that_is_missing_or_not_mounted(tmp_path: Path) -> None:
    assert host.disk({"path": str(tmp_path / "gone")}, NOW, None).status == "failed"
    assert host.disk({"path": str(tmp_path), "mount": True}, NOW, None).status == "failed"


def test_a_mount_is_found_in_the_kernels_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info = tmp_path / "mountinfo"
    info.write_text("36 35 98:0 /sub /mnt/my\\040data rw,noatime - ext4 /dev/sda1 rw\n")
    monkeypatch.setattr(host, "MOUNTINFO", info)
    monkeypatch.setattr(os, "statvfs", lambda path: statvfs(1000, 500, 500))
    assert host.disk({"path": "/mnt/my data", "mount": True}, NOW, None).status == "healthy"
    assert host.disk({"path": "/mnt/my", "mount": True}, NOW, None).status == "failed"


def test_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    info = tmp_path / "meminfo"
    info.write_text("MemTotal:  1000 kB\nMemFree:  10 kB\nMemAvailable:  80 kB\nHugeTotal: 0\n")
    monkeypatch.setattr(host, "MEMINFO", info)
    got = host.memory({}, NOW, None)
    assert (got.status, got.metrics) == ("degraded", {"used_percent": 92.0})


def systemctl(failed: str | None, states: str | None = None) -> Any:
    return lambda *args: failed if args[0] == "list-units" else states


FAILED_LINE = "backup.service loaded failed failed Nightly backup\n"


@pytest.mark.parametrize(
    ("answers", "settings", "status"),
    [
        (systemctl(""), {}, "healthy"),
        (systemctl(FAILED_LINE), {}, "degraded"),
        (systemctl(FAILED_LINE), {"ignore": ["backup.service"]}, "healthy"),
        (systemctl("", "active\n\ninactive\n"), {"require": ["a.service", "b.service"]}, "failed"),
        (systemctl("", "active\n"), {"require": ["a.service"]}, "healthy"),
        (systemctl("", None), {"require": ["a.service"]}, "unknown"),
        (systemctl(None), {}, "unknown"),
    ],
)
def test_units(
    monkeypatch: pytest.MonkeyPatch, answers: Any, settings: dict[str, Any], status: str
) -> None:
    monkeypatch.setattr(host, "_systemctl", answers)
    assert host.units(settings, NOW, None).status == status


RESTARTING = (
    "web.service loaded activating auto-restart Web page\n"
    "feed.service loaded activating auto-restart-queued Feed\n"
)


def test_a_service_that_keeps_restarting(monkeypatch: pytest.MonkeyPatch) -> None:
    """systemd does not call it failed when it waits long enough between two tries."""
    monkeypatch.setattr(host, "_systemctl", systemctl(RESTARTING))
    got = host.units({"ignore": ["feed.service"]}, NOW, None)
    assert (got.status, got.metrics["restarting"]) == ("degraded", 1.0)
    assert got.summary_en == "Keeps restarting: web.service"
    assert host.units({"ignore": ["web.service", "feed.service"]}, NOW, None).status == "healthy"

    monkeypatch.setattr(host, "_systemctl", systemctl(FAILED_LINE + RESTARTING))
    both = host.units({}, NOW, None)
    assert both.metrics == {"down": 0.0, "failed": 1.0, "restarting": 2.0}
    assert both.summary_en == (
        "Failed: backup.service; keeps restarting: web.service, feed.service"
    )

    # A required one is named once, as not running; the other one still counts.
    monkeypatch.setattr(host, "_systemctl", systemctl(RESTARTING, "activating\n"))
    needed = host.units({"require": ["web.service"]}, NOW, None)
    assert (needed.status, needed.summary_en) == ("failed", "Not running: web.service")
    assert needed.metrics == {"down": 1.0, "failed": 0.0, "restarting": 1.0}


def test_reboot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    flag = tmp_path / "reboot-required"
    monkeypatch.setattr(host, "REBOOT_REQUIRED", flag)
    assert host.reboot({}, NOW, None).status == "healthy"
    flag.touch()
    asked = NOW.timestamp() - 3 * 86400
    os.utime(flag, (asked, asked))
    first = host.reboot({}, NOW, None)
    assert (first.status, first.metrics) == ("degraded", {"waiting_days": 3.0})
    assert "(3 days)" in first.summary_en
    # The next update touches the marker: it still waits since the first one.
    os.utime(flag, (NOW.timestamp(), NOW.timestamp()))
    again = host.reboot({}, NOW + timedelta(days=1), Previous(NOW, first.metrics))
    assert again.metrics == {"waiting_days": 4.0}


def test_every_type_measures_here_without_raising() -> None:
    needed: dict[str, dict[str, Any]] = {
        "timers": {"timers": {"nightly.timer": 26}},
        "backup": {"marker": "nightly"},
        "fail2ban": {"jails": ["sshd"]},
        "containers": {"containers": ["app"]},
        "ports": {"ports": ["tcp:1"]},
    }
    for kind, measure in TYPES.items():
        found = measure(needed.get(kind, {}), NOW, None)
        assert found.status in {"healthy", "degraded", "failed", "unknown"}


def test_a_check_with_other_settings_is_measured_again() -> None:
    clock = Clock()
    rounds = Rounds({"x": ok}, clock)
    asked = {**check(), "settings": {"path": "/"}}
    assert rounds.run([asked])
    rounds.delivered({asked["id"]: "ok"})
    clock.now += 1
    assert rounds.run([asked]) == []
    assert rounds.run([{**asked, "settings": {"path": "/srv"}}])
