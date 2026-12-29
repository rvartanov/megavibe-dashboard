"""The macOS side of the agent, with made-up output of its programs."""

from __future__ import annotations

import plistlib
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mvd_agent import checks, cli, collect, inventory, macos
from mvd_agent.checks import mac
from mvd_agent.checks.result import Result

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
LOOKED = datetime(2026, 12, 28, 9, 0)
GB = 1024**3
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            200000.
Pages purgeable:                          10000.
"Translation faults":                 123456789.
Pages wired down:                        100000.
Anonymous pages:                         210000.
Pages occupied by compressor:             93216.
"""
ON = {
    "fdesetup": "FileVault is On.\n",
    "socketfilterfw": "Firewall is enabled. (State = 1)\n",
    "spctl": "assessments enabled\n",
    "csrutil": "System Integrity Protection status: enabled.\n",
}


def fake(**answers: str | None) -> Callable[[list[str]], str | None]:
    return lambda argv: answers.get(argv[0].rsplit("/", 1)[-1])


def measure(name: str, runner: Callable[[list[str]], str | None], **raw: object) -> Result:
    found: Result = getattr(mac.Checks(runner), name)(raw, NOW, None)
    return found


def test_memory_counts_what_programs_hold() -> None:
    assert mac.used_memory(VM_STAT, 16 * GB) == 37.5
    assert mac.used_memory("nothing", 16 * GB) is None
    assert mac.used_memory(VM_STAT, 0) is None
    assert measure("memory", fake(vm_stat=VM_STAT, sysctl=f"{16 * GB}\n")).status == "healthy"
    assert measure("memory", fake(vm_stat=VM_STAT, sysctl=f"{6 * GB}\n")).status == "failed"
    assert measure("memory", fake()).status == "unknown"


def test_disk_counts_the_whole_container(monkeypatch: pytest.MonkeyPatch) -> None:
    class Volume:
        f_blocks, f_bfree, f_bavail, f_frsize = 1000, 990, 150, 10**9

    monkeypatch.setattr("os.statvfs", lambda path: Volume)
    found = measure("disk", fake())
    assert (found.status, found.metrics) == ("degraded", {"used_percent": 85.0, "free_gb": 150.0})
    assert found.summary_en == "/ is 85% full, 150 GB free"


def test_a_missing_volume_is_failed(tmp_path: Path) -> None:
    assert measure("disk", fake(), path=str(tmp_path / "gone")).status == "failed"
    assert measure("disk", fake(), path=str(tmp_path), mount=True).status == "failed"


@pytest.mark.parametrize(
    ("content", "status"),
    [
        ({"LastRecommendedUpdatesAvailable": 0, "LastSuccessfulDate": LOOKED}, "healthy"),
        ({"LastRecommendedUpdatesAvailable": 0}, "unknown"),
        (
            {
                "LastRecommendedUpdatesAvailable": 0,
                "LastSuccessfulDate": LOOKED - timedelta(days=30),
            },
            "unknown",
        ),
        (
            {
                "LastRecommendedUpdatesAvailable": 1,
                "RecommendedUpdates": [{"Display Name": "macOS Example 1.2"}],
            },
            "degraded",
        ),
        ({"Other": 1}, "unknown"),
        (None, "unknown"),
    ],
)
def test_waiting_updates(tmp_path: Path, content: dict[str, object] | None, status: str) -> None:
    path = tmp_path / "updates.plist"
    path.write_bytes(b"broken" if content is None else plistlib.dumps(content))
    boot = int((NOW - timedelta(days=2)).timestamp())
    runner = fake(sw_vers="27.1\n", sysctl=f"{{ sec = {boot}, usec = 5 }} Sun\n")
    found = mac.Checks(runner, path).reboot({}, NOW, None)
    assert found.status == status
    assert found.facts["macos"] == "27.1"
    assert found.metrics["uptime_days"] == 2.0
    assert ("macOS Example 1.2" in found.summary_en) is (status == "degraded")


def test_protection_that_is_off_or_cannot_be_read() -> None:
    assert measure("security", fake(**ON)).status == "healthy"
    off = {**ON, "csrutil": "System Integrity Protection status: disabled.\n"}
    found = measure("security", fake(**off))
    assert (found.status, found.facts["sip"]) == ("degraded", "off")
    assert measure("security", fake(**off), accept_off=["SIP"]).status == "healthy"
    for name in ON:
        unread = measure("security", fake(**{**ON, name: None}))
        assert unread.status == "unknown"
    # Off outweighs unread, and an odd answer is not "on".
    assert measure("security", fake(**{**off, "spctl": None})).status == "degraded"
    for answer in (
        "unknown (Custom).",
        "enabled (Custom Configuration).\n\tKext Signing: disabled",
    ):
        odd = {**ON, "csrutil": f"System Integrity Protection status: {answer}\n"}
        assert measure("security", fake(**odd)).status == "unknown"
    with pytest.raises(ValueError, match="accept_off"):
        measure("security", fake(**ON), accept_off=["Everything"])


def test_an_answer_counts_whatever_the_exit_code() -> None:
    script = "print('assessments disabled'); raise SystemExit(1)"
    assert collect.said([sys.executable, "-c", script]) == "assessments disabled\n"
    assert collect._run([sys.executable, "-c", script]) is None
    assert mac.Checks().runner is collect.said


def test_the_age_of_the_last_backup() -> None:
    def newest(hours: float) -> str:
        at = (NOW - timedelta(hours=hours)).astimezone()
        return f"/Volumes/Backup/{at:%Y-%m-%d-%H%M%S}.backup\n"

    for hours, status in ((3, "healthy"), (60, "degraded"), (200, "failed"), (-5, "unknown")):
        assert measure("time_machine", fake(tmutil=newest(hours))).status == status
    assert measure("time_machine", fake(tmutil=None)).status == "unknown"
    assert measure("time_machine", fake(tmutil="No machine directory\n")).status == "unknown"


def test_listeners_with_the_programs_that_are_known() -> None:
    netstat = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)
tcp4       0      0  127.0.0.1.8080         *.*                    LISTEN
tcp46      0      0  *.443                  *.*                    LISTEN
tcp6       0      0  fe80::1%lo0.99         *.*                    LISTEN
tcp4       0      0  192.0.2.1.50000        192.0.2.2.443          ESTABLISHED
"""
    lsof = "p10\ncExample\nf5\nn127.0.0.1:8080\nf6\nn127.0.0.1:443\nf7\nn[fe80::1]:99\n"
    whole = [
        {"bind": "fe80::1", "port": 99, "process": "Example"},
        {"bind": "*", "port": 443, "process": None},
        {"bind": "127.0.0.1", "port": 8080, "process": "Example"},
    ]
    assert macos.listeners(fake(netstat=netstat, lsof=lsof)) == (whole, True)
    # Without a word from netstat only what the user's own programs hold open.
    own = [
        {"bind": "fe80::1", "port": 99, "process": "Example"},
        {"bind": "127.0.0.1", "port": 443, "process": "Example"},
        {"bind": "127.0.0.1", "port": 8080, "process": "Example"},
    ]
    assert macos.listeners(fake(netstat="", lsof=lsof)) == (own, False)
    assert macos.listeners(fake()) == (None, False)


def test_services_are_what_somebody_installed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    for folder, label in (
        (tmp_path / "Library/LaunchDaemons", "org.example.daemon"),
        (tmp_path / "Library/LaunchAgents", "com.apple.something"),
        (home / "Library/LaunchAgents", "org.example.agent"),
        (home / "Library/LaunchAgents", "org.example.broken"),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{label}.plist").write_bytes(plistlib.dumps({"Label": label}))

    def runner(argv: list[str]) -> str | None:
        if argv[1] == "list":
            return "PID\tStatus\tLabel\n12\t0\torg.example.agent\n-\t78\torg.example.broken\n"
        return "system/org.example.daemon = {\n\tstate = running\n}\n"

    assert macos.services(tmp_path, home, runner) == [
        {"name": "org.example.agent", "state": "active"},
        {"name": "org.example.broken", "state": "failed"},
        {"name": "org.example.daemon", "state": "active"},
    ]
    assert macos.services(tmp_path, home, lambda argv: None) is None
    # A daemon that launchd does not tell about is not "stopped".
    shy = macos.services(tmp_path, home, lambda argv: "" if argv[1] == "list" else None)
    assert shy is not None
    assert shy[-1] == {"name": "org.example.daemon", "state": "unknown"}


def test_a_mac_has_its_own_checks_and_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "ACTIVE", False)
    assert "units" in checks.types()
    assert "mac_security" not in checks.types()
    monkeypatch.setattr(macos, "ACTIVE", True)
    assert set(checks.types()) == {
        "disk", "memory", "reboot", "mac_security", "time_machine", "load", "ports"
    }  # fmt: skip
    monkeypatch.setattr(macos, "services", lambda runner: [])
    monkeypatch.setattr(
        macos, "listeners", lambda: ([{"bind": "*", "port": 1, "process": None}], False)
    )
    assert inventory.collect(Path("/none"), {}, NOW) == {
        "services": [], "timers": None, "containers": None, "apps": []
    }  # fmt: skip
    report = cli.build_report("http://127.0.0.1:1", None, None, lambda hosts: [], Path("/none"))
    assert report["listeners"][0]["port"] == 1
    assert report["listeners_own_only"] is True
    old = cli.for_older_server({**report, "listeners": None})
    assert old["listeners"] == []
    assert "listeners_own_only" not in old


@pytest.mark.parametrize("module", ["cli", "macos", "checks", "checks.mac", "inventory"])
def test_every_part_can_be_loaded_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import mvd_agent.{module}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
