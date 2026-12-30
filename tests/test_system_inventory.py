"""What runs on a machine and noticing something new (issue 161). Synthetic data only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.events import Event
from mvd.core.identity import Kind
from mvd.system.inventory import names

BASE = "/api/system"
CASES = "/api/concierge/cases"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class World:
    def __init__(self, path: Path) -> None:
        self.core: Core = build_core(path)
        self.client = TestClient(create_app(self.core))
        self.admin = self.person(
            {"role": "system-operator"},
            {"pattern": "system.machine.manage"},
            {"pattern": "concierge.case.read"},
        )
        made = self.client.post(
            f"{BASE}/machines", json={"name": "server-a"}, headers=self.admin
        ).json()
        code = {"machine": "server-a", "code": made["code"], "version": "0.1"}
        self.agent = bearer(self.client.post(f"{BASE}/agent/enrol", json=code).json()["token"])

    def person(self, *grants: dict[str, str]) -> dict[str, str]:
        who = self.core.identities.add(f"p-{len(self.core.identities.all())}", Kind.PERSON)
        for grant in grants:
            self.core.permissions.grant(who, by=who, bootstrap=True, **grant)
        return strong_headers(self.core, self.core.identities.issue_token(who.id, "t")[1])

    def report(self, *ports: tuple[str, int], **parts: Any) -> dict[str, Any]:
        inventory: dict[str, Any] = {
            "services": [{"name": "web.service", "state": "active"}],
            "timers": [],
            "containers": None,
            "apps": [{"name": "app-a", "version": "1.0"}],
        }
        listeners = [
            {"bind": bind, "port": port, "process": None}
            for bind, port in (("127.0.0.1", 9000), *ports)
        ]
        body = {"version": "0.1", "listeners": listeners, "inventory": inventory | parts}
        answer = self.client.post(f"{BASE}/agent/report", json=body, headers=self.agent)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def new(self) -> list[str]:
        shown = self.client.get(f"{BASE}/machines/server-a", headers=self.admin).json()
        return [f"{item['kind']} {item['name']}" for item in shown["new"]]

    def cases(self) -> list[dict[str, Any]]:
        found = self.client.get(CASES, headers=self.admin).json()["cases"]
        return [c for c in found if c["kind"] == "system.inventory"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path / "data")
    yield made
    made.core.store.close()


def service(*items: str, state: str = "active") -> list[dict[str, str]]:
    return [{"name": name, "state": state} for name in items]


def container(name: str, image: str = "example/app:1") -> dict[str, str]:
    return {"name": name, "image": image, "state": "running"}


def test_the_first_report_is_the_starting_point(world: World) -> None:
    world.report(("0.0.0.0", 443))  # noqa: S104
    assert world.new() == []
    assert world.cases() == []


def test_something_new_opens_one_case_until_it_is_expected(world: World) -> None:
    world.report()
    world.report(services=service("web.service", "odd.service"))
    world.report(("0.0.0.0", 4444), services=service("web.service", "odd.service"))  # noqa: S104
    assert world.new() == ["port 4444", "service odd.service"] or world.new() == [
        "service odd.service",
        "port 4444",
    ]
    (case,) = world.cases()
    assert case["subject"] == "machine:server-a"
    assert case["last"]["data"] == {"kind": "port", "name": "4444", "count": 2}

    def expect(*items: tuple[str, str], headers: dict[str, str]) -> Any:
        body = {"items": [{"kind": kind, "name": name} for kind, name in items]}
        return world.client.post(f"{BASE}/machines/server-a/expected", json=body, headers=headers)

    viewer = world.person({"role": "system-viewer"})
    assert expect(("port", "4444"), headers=viewer).status_code == 403
    assert expect(("port", "4444"), headers=world.admin).json() == {
        "marked": 1,
        "announced": [],
        "left": 1,
    }
    assert world.cases()
    assert expect(("service", "odd.service"), headers=world.admin).json()["left"] == 0
    assert world.cases() == []
    # Expected from now on, also after it was away.
    world.report()
    world.report(services=service("web.service", "odd.service"))
    assert world.new() == []


def test_something_new_that_comes_and_goes_is_one_case(world: World) -> None:
    world.report()
    for _ in range(3):
        world.report(services=service("web.service", "odd.service"))
        world.report()
    assert world.new() == ["service odd.service"]  # still there to be marked
    (case,) = world.cases()
    assert case["entries"] == 1
    # It stays away: the case closes, and when it returns it is new again.
    with world.core.store.unit() as conn:
        conn.execute("UPDATE system_machine_seen SET gone_at = '2026-01-01T00:00:00+00:00'")
    world.report()
    assert (world.new(), world.cases()) == ([], [])
    world.report(services=service("web.service", "odd.service"))
    assert len(world.cases()) == 1


def announce(world: World, *items: tuple[str, str], **more: Any) -> Any:
    body = {"items": [{"kind": k, "name": n} for k, n in items], "ahead": True} | more
    url = f"{BASE}/machines/server-a/expected"
    return world.client.post(url, json=body, headers=world.admin)


def test_what_was_announced_gives_no_case_and_the_rest_does(world: World) -> None:
    world.report()
    done = announce(world, ("service", "job.service"), ("port", "4444"))
    assert done.json() == {
        "marked": 0,
        "announced": ["service job.service", "port 4444"],
        "left": 0,
    }
    (entry,) = [e for e in world.core.audit.entries() if e.action == "system.inventory.expect"]
    assert "service job.service, port 4444" in entry.target
    assert world.new() == []  # not there yet, and not shown as something that went away
    world.report()
    running = service("web.service", "job.service")
    world.report(("0.0.0.0", 4444), services=running)  # noqa: S104
    assert (world.new(), world.cases()) == ([], [])
    world.report(services=[*running, *service("job2.service")])
    assert world.new() == ["service job2.service"]
    assert len(world.cases()) == 1


@pytest.mark.parametrize("reports_between", [True, False])
def test_an_announcement_ends_after_a_day(
    world: World, monkeypatch: pytest.MonkeyPatch, *, reports_between: bool
) -> None:
    world.report()
    announce(world, ("service", "job.service"))
    monkeypatch.setattr("mvd.system.inventory.AHEAD", timedelta(0))
    announce(world, ("service", "late.service"))
    if reports_between:
        world.report()
    world.report(services=service("web.service", "job.service", "late.service"))
    assert world.new() == ["service late.service"]


def test_an_announcement_marks_what_came_just_before_it(world: World) -> None:
    world.report()
    world.report(services=service("web.service", "job.service"))
    assert len(world.cases()) == 1
    done = announce(world, ("service", "job.service")).json()
    assert done == {"marked": 1, "announced": [], "left": 0}
    assert world.cases() == []


def test_an_announcement_does_not_shorten_what_was_expected(world: World) -> None:
    world.report(services=service("web.service", "job.service"))
    world.report()
    assert announce(world, ("service", "job.service")).json()["announced"] == []
    with world.core.store.reading() as conn:
        (gone,) = conn.execute(
            "SELECT gone_at FROM system_machine_seen WHERE name = 'job.service'"
        ).fetchone()
    assert datetime.now(UTC) - datetime.fromisoformat(gone) < timedelta(minutes=5)


def test_an_announcement_is_short_and_exact(world: World) -> None:
    world.report()
    many = [("service", f"s{i}.service") for i in range(11)]
    assert announce(world, *many).status_code == 422
    assert announce(world, ("error", "web.service aaaaaaaaaaaa")).status_code == 422
    for kind, name in (
        ("service", "a\nb.service"),
        ("service", "a.service, port 22"),
        ("service", "job"),
        ("timer", f"{'x' * 60}.timer"),
        ("container", "a b"),
        ("port", "40000"),  # such a port is known by its program
        ("port", "? (32768+)"),
    ):
        assert announce(world, (kind, name)).status_code == 422, name
    longest = [("container", f"{i}{'x' * 63}") for i in range(10)]
    assert len(announce(world, *longest).json()["announced"]) == 10  # all fit in the audit log
    assert announce(world, *many, ahead=False).json()["announced"] == []  # as before


def gave_order(world: World, machine: str, number: int, *, days_ago: int = 0) -> None:
    """An order that ended on a machine, straight in the table."""
    ended = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(timespec="microseconds")
    columns = (
        "id, status, principal, assignment, roles, actor, role, right, mode, reason, action,"
        " action_digest, policy_digest, parameters, seconds, created_at, finished_at"
    )
    values = [f"o-{number}", "done", *["x"] * 12, 60, ended, ended]
    with world.core.store.unit() as conn:
        conn.execute(
            f"INSERT INTO system_order (machine, number, {columns})"
            f" VALUES (?, ?, {', '.join('?' * len(values))})",
            (machine, number, *values),
        )


def test_mvds_own_orders_are_not_new(world: World) -> None:
    world.report()
    for number in (1700000000001, 1700000000002):
        gave_order(world, "server-a", number)
        world.report(services=service("web.service", f"mvd-order-{number}.service"))
    assert (world.new(), world.cases()) == ([], [])
    entries = [e for e in world.core.audit.entries() if e.action == "system.agent.report"]
    assert len(entries) == 1  # a report that changes nothing is not recorded
    # Only that exact name: anything that looks like it is still told.
    world.report(services=service("web.service", "mvd-order-x.service", "mvd-orders.service"))
    assert len(world.new()) == 2


def test_a_service_that_only_calls_itself_an_order_is_told(world: World) -> None:
    gave_order(world, "server-b", 1700000000003)  # an order of another machine
    world.report()
    world.report(
        services=service("web.service", "mvd-order-1.service", "mvd-order-1700000000003.service")
    )
    assert world.new() == [
        "service mvd-order-1.service",
        "service mvd-order-1700000000003.service",
    ]
    assert len(world.cases()) == 1
    entries = [e for e in world.core.audit.entries() if e.action == "system.agent.report"]
    assert len(entries) == 2  # and it is a change in the audit log


@pytest.mark.parametrize(
    ("name", "days_ago"),
    [("mvd-order-01700000000007.service", 0), ("mvd-order-1700000000007.service", 3)],
)
def test_a_service_cannot_hide_behind_the_number_of_an_order(
    world: World, name: str, days_ago: int
) -> None:
    gave_order(world, "server-a", 1700000000007, days_ago=days_ago)
    world.report()
    world.report(services=service("web.service", name))
    assert world.new() == [f"service {name}"]


def test_a_notice_lost_in_a_restart_goes_out_with_the_next_report(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.report()

    def crash(*args: Any) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(world.core.events, "publish", crash)
        with pytest.raises(RuntimeError):
            world.report(containers=[], services=service("web.service", "odd.service"))
    assert world.cases() == []
    world.report(containers=[], services=service("web.service", "odd.service"))
    assert len(world.cases()) == 1


def test_restarts_and_updates_give_no_notice(world: World) -> None:
    world.report(containers=[container("app")])
    audited = len(world.core.audit.entries())
    for state in ("failed", "activating"):
        done = world.report(
            containers=[container("app")], services=service("web.service", state=state)
        )
        assert done["changed"] is False
    assert len(world.core.audit.entries()) == audited
    shown = world.client.get(f"{BASE}/machines/server-a", headers=world.admin).json()
    assert shown["report"]["inventory"]["services"][0]["state"] == "activating"
    world.report(
        containers=[container("app", "example/app:2")], apps=[{"name": "app-a", "version": "2.0"}]
    )
    assert world.new() == []


def test_a_part_that_was_not_read_changes_nothing(world: World) -> None:
    world.report()  # the containers were not read
    world.report(services=None)
    assert world.new() == []
    world.report(containers=[])  # read for the first time: nothing there
    assert world.new() == []
    world.report(containers=[container("miner")])
    assert world.new() == ["container miner"]


def test_an_older_agent_still_reports(world: World) -> None:
    body = {"version": "0.0.9", "listeners": []}
    answer = world.client.post(f"{BASE}/agent/report", json=body, headers=world.agent)
    assert answer.status_code == 200
    assert world.new() == []


def test_which_ports_count() -> None:
    def ports(*found: tuple[str, int, str | None]) -> set[str]:
        listeners = [{"bind": b, "port": p, "process": n} for b, p, n in found]
        return names({"inventory": {}, "listeners": listeners})["port"]

    assert ports(("127.0.0.1", 80, None), ("::1", 81, None), ("127.0.0.53", 53, None)) == set()
    assert ports(("*", 22, "sshd"), ("192.0.2.1", 22, None)) == {"22"}
    # A program that gets another port every time is one thing, not a new one each time.
    assert ports(("*", 40001, "vpn"), ("*", 50001, "vpn")) == {"vpn (32768+)"}
    assert "port" not in names({"inventory": {}, "listeners": []})
    assert "port" not in names({"inventory": {}, "listeners": None})


def test_ports_that_could_not_be_read_change_nothing(world: World) -> None:
    world.report(("*", 443))
    body = {"version": "0.1", "listeners": None, "listeners_own_only": False}
    answer = world.client.post(f"{BASE}/agent/report", json=body, headers=world.agent)
    assert answer.status_code == 200, answer.text
    assert world.new() == []
    world.report(("*", 443), ("*", 8443))
    assert world.new() == ["port 8443"]


def test_removing_a_machine_forgets_what_ran_there(world: World) -> None:
    world.report()
    assert world.client.delete(f"{BASE}/machines/server-a", headers=world.admin).status_code == 200
    with world.core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM system_machine_seen").fetchone()[0] == 0


@pytest.mark.parametrize(
    "inventory",
    [
        {"services": [{"name": "a", "state": "x", "command": "secret"}]},
        {"services": service(*[f"s{i}" for i in range(501)])},
        {"extra": []},
    ],
)
def test_an_inventory_of_another_shape_is_refused(world: World, inventory: Any) -> None:
    body = {"version": "0.1", "inventory": inventory}
    answer = world.client.post(f"{BASE}/agent/report", json=body, headers=world.agent)
    assert answer.status_code == 400


# -- errors in the logs (issue 163) ---------------------------------------------------------

A, B = "aaaaaaaaaaaa", "bbbbbbbbbbbb"


def errors(*kinds: str, jump_at: int | None = None, count: int = 1) -> list[dict[str, Any]]:
    found = [{"id": i, "first": 1, "last": 2, "count": count} for i in kinds]
    return [
        {
            "service": "web.service",
            "day": count,
            "week": count,
            "jump_at": jump_at,
            "kinds": found,
        }
    ]


def log_report(world: World, found: list[dict[str, Any]] | None) -> dict[str, Any]:
    body = {"version": "0.1", "errors": found}
    answer = world.client.post(f"{BASE}/agent/report", json=body, headers=world.agent)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def log_cases(world: World) -> list[dict[str, Any]]:
    found = world.client.get(CASES, headers=world.admin).json()["cases"]
    return [c for c in found if c["kind"] == "system.errors"]


def test_a_new_kind_of_error_gives_a_case(world: World) -> None:
    log_report(world, None)
    log_report(world, errors(A))
    assert (world.new(), log_cases(world)) == ([], [])  # the starting point
    assert log_report(world, errors(A, count=9))["changed"] is False  # only more of the same
    log_report(world, errors(A, B))
    assert world.new() == [f"error web.service {B}"]
    (case,) = log_cases(world)
    assert case["last"]["key"] == "case.signal.errors_new"
    assert case["last"]["data"] == {"name": f"web.service {B}", "count": 1}
    assert world.cases() == []  # another topic
    body = {"items": [{"kind": "error", "name": f"web.service {B}"}]}
    done = world.client.post(f"{BASE}/machines/server-a/expected", json=body, headers=world.admin)
    assert done.json() == {"marked": 1, "announced": [], "left": 0}
    assert log_cases(world) == []


def test_a_jump_is_news_every_time_and_ends_by_itself(world: World) -> None:
    log_report(world, errors(A, jump_at=100))
    for at in (100, 200):
        log_report(world, errors(A, jump_at=at))
        (case,) = log_cases(world)
        assert case["last"]["key"] == "case.signal.errors_jump"
        assert world.new() == ["jump web.service"]
        log_report(world, errors(A))
        assert (world.new(), log_cases(world)) == ([], [])
    body = {"items": [{"kind": "jump", "name": "web.service"}]}
    done = world.client.post(f"{BASE}/machines/server-a/expected", json=body, headers=world.admin)
    assert done.status_code in (400, 422)


@pytest.mark.parametrize("wrong", ["the text of a line", "AAAAAAAAAAAA", f"{A}\n", ""])
def test_only_a_fingerprint_gets_in(world: World, wrong: str) -> None:
    body = {"version": "0.1", "errors": errors(wrong)}
    answer = world.client.post(f"{BASE}/agent/report", json=body, headers=world.agent)
    assert answer.status_code == 400


def test_news_that_nobody_took_in_is_told_again(world: World) -> None:
    """The database can be busy at that moment: the report counts, and so must the news."""
    busy = [True]

    def listener(event: Event) -> None:
        if busy:
            busy.clear()
            raise sqlite3.OperationalError("database is locked")
        heard.append(event.data["name"])

    heard: list[object] = []
    world.core.events.subscribe("system.inventory.new", listener)
    world.report()
    world.report(services=service("web.service", "odd.service"))
    assert heard == []
    world.report(services=service("web.service", "odd.service"))
    world.report(services=service("web.service", "odd.service"))
    assert heard == ["odd.service"]
