"""What the agent sees running (synthetic systemctl and docker output)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mvd_agent import cli, facts, inventory
from mvd_agent.client import AgentError

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

FILES = """\
web.service            enabled  enabled
later.service          enabled  enabled
helper.service         static   -
off.service            disabled enabled
broken.service         disabled enabled
user@.service          static   -
worker@.service        disabled enabled
"""
ACTIVE = """\
web.service        loaded    active   running Example web app
helper.service     loaded    active   exited  A part of the system
broken.service     loaded    failed   failed  Example
gone.service       not-found inactive dead    gone.service
off.service        loaded    inactive dead    Example
run-r1234.service  loaded    active   running /usr/bin/example --token=made-up
user@1000.service  loaded    active   running Example
worker@7.service   loaded    active   running Example
worker@8.service   loaded    failed   failed  Example
"""


def systemctl(argv: list[str]) -> str:
    return FILES if argv[1] == "list-unit-files" else ACTIVE


def test_units() -> None:
    found = inventory.units("service", systemctl)
    assert found == [
        {"name": "broken.service", "state": "failed"},
        {"name": "later.service", "state": "inactive"},
        {"name": "web.service", "state": "active"},
        {"name": "worker@.service", "state": "failed"},
    ]
    assert "made-up" not in json.dumps(found)
    assert inventory.units("service", lambda argv: None) is None


@pytest.mark.parametrize(
    ("unit", "name"),
    [
        ("a.service", "a.service"),
        ("a@tty1.service", "a@.service"),
        ("a@main.service", "a@main.service"),
        ("run-u5.service", None),
        ("run-r0a1b2c.service", None),
        ("run-p12-i34.timer", None),
        ("run-backup.service", "run-backup.service"),
        ("run-u5x.service", "run-u5x.service"),
        ("●", None),
    ],
)
def test_unit_names(unit: str, name: str | None) -> None:
    assert inventory.unit_name(unit) == name


def test_containers() -> None:
    lines = (
        "app\texample/app:1.2\trunning\tUp 3 hours (unhealthy)\n"
        "db\texample/db@sha256:0123\texited\tExited (0)\n"
        "quirky_tesla\texample/tool:3\trunning\tUp 1 hour\n"
        "odd name\tx\trunning\tUp\nshort\n"
        "app_db\texample/db:1\trunning\tUp 1 hour (healthy)\n"
        "sad_noether\tregistry.example.test:5000/x\trunning\tUp 1 hour\n"
    )

    def runner(argv: list[str]) -> tuple[int, str] | None:
        return (0, lines) if argv[0] == "docker" else None

    assert facts.containers(runner) == [
        {"name": "app", "image": "example/app:1.2", "state": "running", "unhealthy": True},
        {"name": "app_db", "image": "example/db:1", "state": "running"},
        {"name": "db", "image": "example/db", "state": "exited"},
        {
            "name": "example/tool (no name)",
            "image": "example/tool:3",
            "state": "running",
            "own": "quirky_tesla",
        },
        {
            "name": "registry.example.test:5000/x (no name)",
            "image": "registry.example.test:5000/x",
            "state": "running",
            "own": "sad_noether",
        },
    ]
    assert facts.containers(lambda argv: None) is None
    assert facts.containers(lambda argv: (1, "")) is None


def test_containers_come_from_the_facts(tmp_path: Path) -> None:
    path = tmp_path / "facts.json"
    assert inventory.containers(path, NOW) is None
    item = {"name": "app", "image": "example/app:1", "state": "running", "more": "x"}
    data = {"version": 1, "taken_at": int(NOW.timestamp()), "containers": [item]}
    path.write_text(json.dumps(data))
    assert inventory.containers(path, NOW) == [
        {"name": "app", "image": "example/app:1", "state": "running"}
    ]
    path.write_text(json.dumps({**data, "containers": [{**item, "own": "a_b"}, item]}))
    assert len(inventory.containers(path, NOW) or []) == 1
    path.write_text(json.dumps({**data, "containers": None}))
    assert inventory.containers(path, NOW) is None


def test_versions(tmp_path: Path) -> None:
    (tmp_path / "a").write_text("v0.1.0-beta.2\nmore\n")
    (tmp_path / "b").write_text("password = {made-up}\n")
    files = inventory.version_files([f"{n}={tmp_path}/{n}" for n in ("a", "b", "c")])
    assert inventory.apps(files) == [
        {"name": "a", "version": "v0.1.0-beta.2"},
        {"name": "b", "version": None},
        {"name": "c", "version": None},
    ]
    for wrong in (["a"], ["a=b"], ["a=/x", "a=/y"]):
        with pytest.raises(ValueError, match="version file"):
            inventory.version_files(wrong)


def test_the_report_shrinks_and_wrong_options_are_told(tmp_path: Path) -> None:
    many = [{"name": f"unit-{i}.service", "state": "active"} for i in range(300)]
    report = {
        "caddy": {"sites": []},
        "listeners": [],
        "certificates": [],
        "tailscale": [],
        "inventory": {"services": many, "timers": None, "containers": [], "apps": []},
    }
    assert len(json.dumps(cli.fit(report, budget=2000))) < 3000
    argv = ["report", "--url", "https://mvd.example.test", "--token-file", str(tmp_path / "t")]
    args = [*argv, "--once", "--version-file", "wrong"]
    assert cli.main(args) == 1
    assert "NAME=" in str(AgentError("error.version_file")) or "NAAM=" in str(
        AgentError("error.version_file")
    )


def test_a_part_that_does_not_fit_is_not_read_instead_of_half() -> None:
    many = [{"name": f"unit-{i}.service", "state": "active"} for i in range(300)]
    report = {
        "caddy": {"sites": []},
        "listeners": [],
        "certificates": [],
        "tailscale": [],
        "inventory": {"services": many, "timers": [], "containers": [], "apps": []},
        "errors": None,
    }
    assert cli.fit(report, budget=2000)["inventory"]["services"] is None


@pytest.mark.parametrize(
    "change", [{"line": "text"}, {"service": "a b"}, {"day": -1}, {"kinds": [{"id": "text"}]}, {}]
)
def test_odd_error_counts_are_not_sent(tmp_path: Path, change: dict[str, object]) -> None:
    path = tmp_path / "errors.json"
    good = {"service": "web.service", "day": 1, "week": 1, "jump_at": None, "kinds": []}
    data = {"version": 1, "taken_at": int(NOW.timestamp()), "services": [good, {**good, **change}]}
    path.write_text(json.dumps(data))
    assert (inventory.errors(path, NOW) is None) is bool(change)
