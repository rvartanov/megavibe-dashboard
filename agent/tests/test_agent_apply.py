"""mvd-agent applies MVD's file for its machine: write, validate, reload, check, roll back.
A fake caddy program stands in for the real one. Synthetic data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mvd_agent.apply import Applier, revision_of


def file_for(revision: int, *hosts: str) -> str:
    body = "".join(f"\n{h} {{\n\trespond 200\n}}\n" for h in hosts)
    return f"# Managed by MVD: changes here are overwritten. Revision {revision}.\n{body}"


def desired(revision: int, *hosts: str) -> dict[str, Any]:
    return {
        "machine": "server-a",
        "revision": revision,
        "file": file_for(revision, *hosts),
        "routes": [{"domain": h} for h in hosts],
    }


class FakeCaddy:
    """Records the commands; the managed file decides what the running config serves."""

    def __init__(self, managed: Path) -> None:
        self.managed = managed
        self.calls: list[str] = []
        self.fail: set[str] = set()
        self.serving: list[str] = []
        self.hide = False

    def run(self, argv: list[str]) -> tuple[int, str]:
        command = argv[1]
        self.calls.append(command)
        if command in self.fail:
            self.fail.discard(command)  # fail once, so the reload back works
            return 1, "refused"
        if command == "reload":
            text = self.managed.read_text() if self.managed.exists() else ""
            self.serving = [ln.split()[0] for ln in text.splitlines() if ln.endswith("{")]
        return 0, ""

    def config(self) -> dict[str, Any]:
        hosts = [] if self.hide else self.serving
        routes = [{"match": [{"host": [h]}], "handle": []} for h in hosts]
        return {"apps": {"http": {"servers": {"a": {"routes": routes}}}}}


@pytest.fixture
def world(tmp_path: Path) -> tuple[Applier, FakeCaddy]:
    folder = tmp_path / "mvd.d"
    folder.mkdir()
    managed = folder / "mvd.caddy"
    fake = FakeCaddy(managed)
    applier = Applier(
        managed=managed,
        caddyfile=tmp_path / "Caddyfile",
        caddy="caddy",
        admin="http://127.0.0.1:2019",
        run=fake.run,
        running=fake.config,
    )
    return applier, fake


def test_a_new_revision_is_written_validated_reloaded_and_checked(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    assert applier.step(desired(0)) is None  # nothing managed yet
    assert not applier.managed.exists()
    assert applier.step(desired(1, "app.example.test")) == (1, True, None)
    assert fake.calls == ["validate", "reload"]
    assert revision_of(applier.managed.read_text()) == 1
    assert applier.managed.stat().st_mode & 0o777 == 0o644
    # The same revision again: nothing to do, nothing to report.
    assert applier.step(desired(1, "app.example.test")) is None
    assert fake.calls == ["validate", "reload"]
    assert list(applier.managed.parent.iterdir()) == [applier.managed]  # no leftovers


@pytest.mark.parametrize(
    ("broken", "code", "calls"),
    [
        ("validate", "caddy_invalid", ["validate"]),
        ("reload", "reload_failed", ["validate", "reload", "reload"]),
    ],
)
def test_a_failure_puts_the_old_file_back(
    world: tuple[Applier, FakeCaddy], broken: str, code: str, calls: list[str]
) -> None:
    applier, fake = world
    applier.step(desired(1, "app.example.test"))
    fake.calls.clear()
    fake.fail.add(broken)
    assert applier.step(desired(2, "app.example.test", "new.example.test")) == (2, False, code)
    assert fake.calls == calls
    assert revision_of(applier.managed.read_text()) == 1
    # The failed revision is not tried again by this run.
    assert applier.step(desired(2, "app.example.test", "new.example.test")) is None


def test_a_reload_that_does_not_serve_the_hosts_is_rolled_back(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    fake.hide = True
    assert applier.step(desired(1, "app.example.test")) == (1, False, "check_failed")
    assert not applier.managed.exists()  # there was no file before
    assert fake.calls == ["validate", "reload", "reload"]


def test_a_foreign_file_is_never_overwritten(world: tuple[Applier, FakeCaddy]) -> None:
    applier, fake = world
    applier.managed.write_text("example.test {\n\trespond 200\n}\n")
    assert applier.step(desired(1, "app.example.test")) == (1, False, "managed_foreign")
    assert applier.managed.read_text().startswith("example.test")
    assert fake.calls == []
    assert applier.step(desired(1, "app.example.test")) is None  # said once


def test_a_file_without_the_matching_header_or_too_big_is_refused(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    wrong = {**desired(3), "file": file_for(2)}
    assert applier.step(wrong) == (3, False, "file_invalid")
    huge = {**desired(4), "file": file_for(4) + "#" * (300 * 1024)}
    assert applier.step(huge) == (4, False, "file_invalid")
    assert fake.calls == []
    assert applier.step({"revision": "x"}) is None


def test_an_applied_file_is_reported_once_after_a_restart(
    world: tuple[Applier, FakeCaddy],
) -> None:
    applier, fake = world
    applier.managed.write_text(file_for(5, "app.example.test"))
    assert applier.step(desired(5, "app.example.test")) == (5, True, None)
    assert applier.step(desired(5, "app.example.test")) is None
    assert fake.calls == []
