"""The `line` monitor: when MVD's own internet line is down, one problem and not one for
everything on the other side of it (issue 280)."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mvd.core.storage import Store
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import PULL, PullType, line, net
from mvd.monitoring.registry import Check, Registry, System
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.runner import Outcome, apply_all, measure
from mvd.monitoring.store import SCHEMA, Ledger

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
ONE, TWO = "1.1.1.1", "9.9.9.9"


def check(check_id: str, kind: str, every: int = 60, **settings: Any) -> Check:
    return Check(
        id=check_id,
        system="web-app",
        type=kind,
        interval_seconds=every,
        severity=2,
        settings=settings,
    )


LINE = check("home.line", "line", addresses=[ONE, f"{TWO}:853"])
SITE = check("web-app.http", "http", url="https://app.example.test/health")
INSIDE = check("printer.tcp", "tcp", host="192.168.1.20", port=631)
REPORT = check("web-app.backup", "push", every=600)


class World:
    """An outside that can be cut off; what is on the home network stays."""

    def __init__(self, ledger: Ledger, *checks: Check) -> None:
        self.ledger = ledger
        self.up, self.site_works, self.printer_works = True, True, True
        self.ran: list[str] = []
        self.registry = Registry(
            {"web-app": System(id="web-app", kind="service", name="Web app")},
            {c.id: c for c in checks},
        )
        self.pull = {
            "line": PullType(self.line, line.validate),
            "http": PullType(self.site, lambda c: None),
            "tcp": PullType(self.printer, lambda c: None),
        }

    def _seen(self, c: Check, now: datetime, works: bool) -> Observation:
        self.ran.append(c.id)
        return Observation(
            resource_id="web-app",
            source=f"monitoring.{c.type}",
            observed_at=now,
            fresh_for_seconds=2 * c.interval_seconds + 60,
            status=Status.HEALTHY if works else Status.FAILED,
            summary_en="x",
            summary_nl="x",
        )

    def line(self, c: Check, now: datetime) -> Observation:
        return self._seen(c, now, self.up)

    def site(self, c: Check, now: datetime) -> Observation:
        return self._seen(c, now, self.up and self.site_works)

    def printer(self, c: Check, now: datetime) -> Observation:
        return self._seen(c, now, self.printer_works)

    def at(self, minute: float, only: str | None = None) -> list[Outcome]:
        self.ran = []
        now = T0 + timedelta(minutes=minute)
        got = measure(self.registry, self.ledger, now, self.pull, only)
        return apply_all(self.ledger, got, now, Policy())

    def report(self, minute: float) -> None:
        now = T0 + timedelta(minutes=minute)
        self.ledger.add_observation(REPORT.id, self._seen(REPORT, now, True))

    def open(self) -> set[str]:
        return {incident.check_id for incident in self.ledger.open_incidents()}


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    store = Store(tmp_path / "mvd.db", [SCHEMA])
    yield Ledger(store)
    store.close()


def test_a_line_that_is_down_is_one_problem(ledger: Ledger) -> None:
    world = World(ledger, SITE, INSIDE, LINE)
    world.at(0)
    assert world.open() == set()
    world.up = False
    for minute in range(1, 10):
        world.at(minute)
    assert world.open() == {LINE.id}
    assert SITE.id not in world.ran, "not tried while the line is down"
    assert INSIDE.id in world.ran, "the home network is still watched"
    world.up = True
    events = [e for minute in range(10, 15) for o in world.at(minute) for e in o.events]
    assert events == [Event.RECOVERED]
    assert world.open() == set()
    assert SITE.id in world.ran


def test_the_line_is_looked_at_when_something_outside_fails(ledger: Ledger) -> None:
    """The line's own turn comes once an hour here; the outage starts in between."""
    slow_line = check(LINE.id, "line", every=3600, **LINE.settings)
    world = World(ledger, SITE, slow_line)
    world.at(0)
    world.up = False
    for minute in range(1, 6):
        world.at(minute)
    assert world.open() == {LINE.id}


def test_a_site_that_is_down_is_still_a_problem(ledger: Ledger) -> None:
    world = World(ledger, SITE, LINE)
    world.site_works = False
    for minute in range(5):
        world.at(minute)
    assert world.open() == {SITE.id}


def test_a_device_at_home_that_fails_during_the_outage_is_told(ledger: Ledger) -> None:
    world = World(ledger, SITE, INSIDE, LINE)
    world.up = world.printer_works = False
    for minute in range(5):
        world.at(minute)
    assert world.open() == {LINE.id, INSIDE.id}


def test_a_problem_from_before_the_outage_stays_open(ledger: Ledger) -> None:
    world = World(ledger, SITE, LINE)
    world.site_works = False
    for minute in range(5):
        world.at(minute)
    world.up = False
    for minute in range(5, 10):
        world.at(minute)
    assert world.open() == {SITE.id, LINE.id}


def test_silence_counts_only_some_time_after_the_line_is_back(ledger: Ledger) -> None:
    """A source outside could not report; it gets one interval to do so again."""
    world = World(ledger, REPORT, LINE)
    world.report(0)
    world.up = False
    for minute in range(1, 40):
        world.at(minute)
    assert world.open() == {LINE.id}
    world.up = True
    for minute in range(40, 49):
        world.at(minute)
    assert world.open() == set()
    for minute in range(49, 75):
        world.at(minute)
    assert world.open() == {REPORT.id}


def test_without_a_line_check_nothing_changes(ledger: Ledger) -> None:
    world = World(ledger, SITE)
    world.up = False
    for minute in range(5):
        world.at(minute)
    assert world.open() == {SITE.id}


def test_a_paused_line_check_hides_nothing(ledger: Ledger) -> None:
    from dataclasses import replace

    paused = replace(LINE, paused_until=T0 + timedelta(days=1))
    world = World(ledger, SITE, paused)
    world.up = False
    for minute in range(5):
        world.at(minute)
    assert world.open() == {SITE.id}


def test_checking_one_thing_by_hand_shows_what_it_saw(ledger: Ledger) -> None:
    world = World(ledger, SITE, LINE)
    world.up = False
    (seen,) = world.at(0, only=SITE.id)
    assert seen.observation.status is Status.FAILED


@pytest.mark.parametrize(
    ("other", "needs"),
    [
        (SITE, True),
        (INSIDE, False),
        (REPORT, True),
        (LINE, False),
        (check("a", "http", url="http://192.168.1.4:8123/"), False),
        (check("a", "http", url="http://[fd00::4]/"), False),
        (check("a", "http", url="http://localhost:8080/"), False),
        (check("a", "http", url="https://server-a.local/"), False),
        (check("a", "tls", host="1.1.1.1"), True),
        (check("a", "tcp", host="100.64.0.5", port=22), True),  # over the private network
        (check("a", "dns", host="app.example.test"), True),
        (check("a", "site", url="https://app.example.test/"), True),
        (check("a", "github", repository="acme/app"), True),
    ],
)
def test_what_is_on_the_other_side_of_the_line(other: Check, needs: bool) -> None:
    assert line.needs_line(other) is needs


@pytest.mark.parametrize(
    "addresses",
    [
        None,
        [],
        [ONE],  # one address that is down is not a line that is down
        [ONE, f"{ONE}:853"],
        [ONE, "192.168.1.1"],
        [ONE, "dns.example.test"],  # a name needs a line to be looked up
        [ONE, f"{TWO}:0"],
        [ONE, f"{TWO}:x"],
        "1.1.1.1, 9.9.9.9",
    ],
)
def test_wrong_addresses_are_refused(addresses: object) -> None:
    with pytest.raises(ValueError, match="addresses"):
        line.validate(check(LINE.id, "line", addresses=addresses))


def test_the_line_works_when_one_address_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, int]] = []
    answers = {TWO}

    def connect(host: str, port: int, deadline: net.Deadline) -> socket.socket:
        asked.append((host, port))
        if host not in answers:
            raise TimeoutError
        return socket.socket()

    monkeypatch.setattr(net, "connect", connect)
    assert PULL["line"].run(LINE, T0).status is Status.HEALTHY
    assert asked == [(ONE, 443), (TWO, 853)]
    answers.clear()
    seen = PULL["line"].run(LINE, T0)
    assert seen.status is Status.FAILED
    assert seen.summary_nl.startswith("Geen internet")
