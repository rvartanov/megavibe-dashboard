"""The checks of mirrored disks, containers, ports and backup files (synthetic input)."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import facts, facts_storage
from mvd_agent.checks.backup import BackupCheck
from mvd_agent.checks.mirror import MirrorCheck
from mvd_agent.checks.result import Result
from mvd_agent.checks.services import ContainersCheck, PortsCheck

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
AT = int(NOW.timestamp())
DAY = 86400
UUID = "01234567-89ab-cdef-0123-456789abcdef"
COUNTERS = "write_errs 0\nread_errs {}\nflush_errs 0\ncorruption_errs 0\ngeneration_errs 0\n"


def written(folder: Path, **found: Any) -> Path:
    path = folder / "facts.json"
    path.write_text(json.dumps({"version": 1, "taken_at": AT, **found}))
    return path


# -- mirrored disks -----------------------------------------------------------------------


def machine(
    root: Path, scrub: str | None = "", missing: str = "0", errors: int = 0, silent: float = 9
) -> Path:
    top = root / "sys/fs/btrfs" / UUID
    for disk, gone, count in (("1", "0", 0), ("2", missing, errors)):
        (top / "devinfo" / disk).mkdir(parents=True)
        (top / "devinfo" / disk / "missing").write_text(gone + "\n")
        (top / "devinfo" / disk / "error_stats").write_text(COUNTERS.format(count))
    (root / "sys/fs/btrfs/features").mkdir()
    (top / "label").write_text("data\n")
    for kind in ("data", "metadata"):
        (top / "allocation" / kind / "raid1").mkdir(parents=True)
        (top / "allocation" / kind / "raid1/used_bytes").write_text("4096\n")
    if scrub is not None:
        (root / "var/lib/btrfs").mkdir(parents=True)
        rows = "".join(
            f"{UUID}:{disk}|read_errors:0|csum_errors:0|t_start:{AT - 9 * DAY}"
            f"|t_resumed:0|duration:60|canceled:0|finished:1{scrub}\n"
            for disk in (1, 2)
        )
        (root / f"var/lib/btrfs/scrub.status.{UUID}").write_text("scrub status:1\n" + rows)
        when = AT - silent * DAY
        os.utime(root / f"var/lib/btrfs/scrub.status.{UUID}", (when, when))
    return top


def judged(folder: Path, root: Path, **raw: Any) -> Result:
    return MirrorCheck(written(folder, mirrors=facts_storage.mirrors(root))).measure(raw, NOW, None)


def test_a_good_mirror(tmp_path: Path) -> None:
    machine(tmp_path)
    assert facts_storage.mirrors(tmp_path) == [
        {
            "name": "data",
            "disks": 2,
            "missing": 0,
            "errors": 0,
            "single": False,
            "scrub": {
                "started": AT - 9 * DAY,
                "written": AT - 9 * DAY,
                "finished": True,
                "canceled": False,
                "errors": 0,
            },
        }
    ]
    result = judged(tmp_path, tmp_path)
    assert (result.status, result.metrics["scrub_age_days"]) == ("healthy", 9.0)
    assert judged(tmp_path, tmp_path, max_scrub_age_days=8).status == "degraded"
    assert judged(tmp_path, tmp_path, mirror_disks=3).status == "failed"


@pytest.mark.parametrize(
    ("changed", "status", "words"),
    [
        ({"missing": "1"}, "failed", "1 of 2"),
        ({"errors": 3}, "degraded", "errors (3)"),
        ({"scrub": None}, "degraded", "never checked"),
        ({"scrub": "|csum_errors:2"}, "degraded", "found errors (4)"),
        ({"scrub": "|canceled:1"}, "degraded", "did not finish"),
        ({"scrub": "|finished:0"}, "degraded", "did not finish"),
        ({"scrub": "|finished:0", "silent": 0}, "healthy", "complete"),
        ({"scrub": "|finished:0|t_start:0"}, "degraded", "did not finish"),
        ({"scrub": "|finished:0|t_start:0", "silent": 0}, "healthy", "complete"),
    ],
)
def test_a_mirror_with_a_problem(
    tmp_path: Path, changed: dict[str, Any], status: str, words: str
) -> None:
    machine(tmp_path, **changed)
    result = judged(tmp_path, tmp_path)
    assert result.status == status
    assert words in result.summary_en


def test_a_mirror_in_other_states(tmp_path: Path) -> None:
    top = machine(tmp_path)
    # A disk is being replaced: the new one is number 0 and was never checked.
    (top / "devinfo/0").mkdir()
    (top / "devinfo/0/missing").write_text("0\n")
    (top / "devinfo/0/error_stats").write_text(COUNTERS.format(0))
    assert judged(tmp_path, tmp_path).status == "healthy"
    (top / "allocation/system/single").mkdir(parents=True)
    (top / "allocation/system/single/used_bytes").write_text("4096\n")
    assert "not mirrored" in judged(tmp_path, tmp_path).summary_en


def test_a_kernel_that_does_not_tell_the_disks(tmp_path: Path) -> None:
    top = tmp_path / "sys/fs/btrfs" / UUID
    top.mkdir(parents=True)
    assert judged(tmp_path, tmp_path).status == "unknown"


def test_a_surprise_costs_only_its_own_part(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(root: Path) -> list[dict[str, Any]]:
        raise ValueError

    monkeypatch.setattr(facts_storage, "mirrors", broken)
    found = facts.collect(AT, {}, names=[], runner=lambda argv: None)
    assert (found["mirrors"], found["backups"]) == (None, {})


def test_a_mirror_that_is_not_one(tmp_path: Path) -> None:
    assert judged(tmp_path, tmp_path).facts == {"error": "no_mirror"}
    top = machine(tmp_path)
    (top / "allocation/data/single").mkdir()
    (top / "allocation/data/single/used_bytes").write_text("0\n")
    assert judged(tmp_path, tmp_path).status == "healthy"
    (top / "allocation/data/single/used_bytes").write_text("4096\n")
    assert "not mirrored" in judged(tmp_path, tmp_path).summary_en
    (top / "devinfo/2/error_stats").write_text("invalid\n")
    assert judged(tmp_path, tmp_path).status == "unknown"
    # Taken out for good: one disk is left, and that is no mirror.
    for name in ("missing", "error_stats"):
        (top / "devinfo/2" / name).unlink()
    (top / "devinfo/2").rmdir()
    assert judged(tmp_path, tmp_path).status == "failed"


# -- containers ---------------------------------------------------------------------------


def test_containers_that_must_run(tmp_path: Path) -> None:
    def status(*wanted: str) -> tuple[str, str]:
        result = ContainersCheck(path).measure({"containers": list(wanted)}, NOW, None)
        return result.status, result.summary_en

    path = written(
        tmp_path,
        containers=[
            {"name": "app", "state": "running"},
            {"name": "db", "state": "exited"},
            {"name": "example/x (no name)", "own": "happy_app", "state": "running"},
            {"name": "web", "state": "running", "unhealthy": True},
        ],
    )
    assert status("app", "happy_app")[0] == "healthy"
    assert status("app", "db", "gone") == ("failed", "Not running: db, gone")
    assert status("app", "web")[0] == "failed"
    path = written(tmp_path, containers=None)
    assert status("app")[0] == "unknown"


# -- ports --------------------------------------------------------------------------------


@pytest.fixture
def port() -> Iterator[int]:
    class Page(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(401)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


def test_ports_that_must_answer(port: int) -> None:
    def status(*wanted: str) -> str:
        check = PortsCheck(lambda: "127.0.0.1")
        return check.measure({"ports": list(wanted)}, NOW, None).status

    assert status(f"tcp:{port}", f"http:{port}", f"http:{port}:401") == "healthy"
    assert status(f"tcp:{port}", f"http:{port}:200") == "failed"
    assert status(f"https:{port}") == "failed"
    assert status("tcp:1") == "failed"
    nowhere = PortsCheck(lambda: None).measure({"ports": ["tcp:1"]}, NOW, None)
    assert nowhere.facts == {"error": "no_address"}


# -- the newest file of a backup ----------------------------------------------------------


def test_the_newest_file_of_a_backup(tmp_path: Path) -> None:
    for name, hours in (("app-1.db", 50), ("app-2.db", 28), ("other.db", 1)):
        (tmp_path / name).write_text("x")
        os.utime(tmp_path / name, (AT - hours * 3600, AT - hours * 3600))
    (tmp_path / "app-3.db").mkdir()
    (tmp_path / "app-4.db").touch()  # empty: a copy that failed
    wanted = facts_storage.patterns([f"app={tmp_path}/app-*.db", f"none={tmp_path}/none-*"])
    found = facts_storage.newest(wanted)
    assert found == {"app": AT - 28 * 3600, "none": None}
    dead = BackupCheck({}, written(tmp_path, backups={"app": False}))
    assert dead.measure({"marker": "app"}, NOW, None).status == "unknown"
    check = BackupCheck({}, written(tmp_path, backups=found))
    assert check.measure({"marker": "app"}, NOW, None).status == "failed"
    assert check.measure({"marker": "app", "max_age_hours": 30}, NOW, None).status == "healthy"
    assert check.measure({"marker": "none"}, NOW, None).status == "failed"
    assert check.measure({"marker": "typo"}, NOW, None).facts == {"error": "not_configured"}
    for wrong in (["app"], ["app=relative"], ["a=/x", "a=/y"]):
        with pytest.raises(ValueError, match="backup file"):
            facts_storage.patterns(wrong)


def test_the_program_takes_the_backup_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def collect(now: float, before: dict[str, Any], **more: Any) -> dict[str, Any]:
        return more

    monkeypatch.setattr(facts, "collect", collect)
    monkeypatch.setattr(facts, "untrusted", lambda paths: None)
    out = tmp_path / "facts.json"
    assert facts.main(["--out", str(out), "--backup-file", "app=/srv/app-*.db"]) == 0
    assert json.loads(out.read_text()) == {"backups": {"app": "/srv/app-*.db"}}
    assert facts.main(["--out", str(out), "--backup-file", "app"]) == 1
    assert "mvd-agent-facts" in capsys.readouterr().err
