"""What runs on a machine and noticing something new (issue 161). Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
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
    assert expect(("port", "4444"), headers=world.admin).json() == {"marked": 1, "left": 1}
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
    assert done.json() == {"marked": 1, "left": 0}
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


def say(world: World, *items: tuple[str, str], ahead: Any = True, who: Any = None) -> Any:
    body = {"items": [{"kind": k, "name": n} for k, n in items], "ahead": ahead}
    url = f"{BASE}/machines/server-a/expected"
    return world.client.post(url, json=body, headers=who or world.admin)


def ahead(world: World) -> list[str]:
    shown = world.client.get(f"{BASE}/machines/server-a", headers=world.admin).json()
    return [f"{item['kind']} {item['name']}" for item in shown["ahead"]]


def pass_days(world: World, hours: int) -> None:
    until = (datetime.now(UTC) + timedelta(hours=24 - hours)).isoformat(timespec="seconds")
    with world.core.store.unit() as conn:
        conn.execute("UPDATE system_machine_ahead SET until = ?", (until,))


def test_a_name_said_ahead_gives_no_case_and_another_does(world: World) -> None:
    world.report(containers=[])
    done = say(
        world,
        ("service", "app.service"),
        ("timer", "app.timer"),
        ("container", "app"),
        ("port", "4444"),
    ).json()
    assert (done["marked"], done["left"], done["waiting"]) == (0, 0, 4)
    assert ahead(world) == ["container app", "port 4444", "service app.service", "timer app.timer"]
    came = {
        "services": service("web.service", "app.service"),
        "timers": service("app.timer"),
        "containers": [container("app")],
    }
    world.report(("0.0.0.0", 4444), **came)  # noqa: S104
    assert (world.new(), world.cases(), ahead(world)) == ([], [], [])
    # Another name still gives a case, and one that was said counts as expected for good.
    came["services"] = service("web.service", "app.service", "app-two.service")
    world.report(("0.0.0.0", 4444), **came)  # noqa: S104
    assert world.new() == ["service app-two.service"]
    assert len(world.cases()) == 1


def test_what_was_said_ahead_ends_after_a_day(world: World) -> None:
    world.report()
    say(world, ("service", "late.service"), ("service", "timely.service"))
    pass_days(world, 23)
    world.report(services=service("web.service", "timely.service"))
    assert world.new() == []
    assert ahead(world) == ["service late.service"]
    pass_days(world, 25)
    assert ahead(world) == []
    world.report(services=service("web.service", "timely.service", "late.service"))
    assert world.new() == ["service late.service"]
    assert world.cases()


def test_ahead_marks_what_is_there_already(world: World) -> None:
    world.report()
    world.report(services=service("web.service", "odd.service"))
    done = say(world, ("service", "odd.service"), ("service", "web.service")).json()
    assert (done["marked"], done["left"], done["waiting"]) == (1, 0, 0)
    assert done["until"] is None
    assert (world.cases(), ahead(world)) == ([], [])


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("error", "web.service 0123456789ab"),
        ("service", "app"),
        ("service", "app*.service x"),
        ("service", "app\n.service"),
        ("timer", "app.service"),
        ("container", "*"),
        ("port", "80-90"),
    ],
)
def test_only_an_exact_name_can_be_said_ahead(world: World, kind: str, name: str) -> None:
    world.report()
    answer = say(world, ("port", "4444"), (kind, name))
    assert answer.status_code == 400 or answer.json()["detail"]["code"] == "ahead_invalid"
    assert ahead(world) == []


def test_at_most_ten_names_wait(world: World) -> None:
    world.report()
    ten = [("port", str(port)) for port in range(4001, 4011)]
    assert say(world, *ten, ("port", "4011")).status_code == 409
    assert ahead(world) == []
    assert say(world, *ten).json()["waiting"] == 10
    assert say(world, *ten).status_code == 200  # the same names again only take a day more
    assert say(world, ("port", "4011")).json()["detail"]["code"] == "ahead_too_many"
    assert len(ahead(world)) == 10


def test_ahead_needs_the_same_right_and_is_in_the_audit_log(world: World) -> None:
    world.report()
    viewer = world.person({"role": "system-viewer"})
    assert say(world, ("port", "4444"), who=viewer).status_code == 403
    assert say(world, ("port", "4444"), ahead="yes").status_code == 422
    assert ahead(world) == []
    assert say(world, ("port", "4444")).status_code == 200
    logged = [e for e in world.core.audit.entries() if e.action == "system.inventory.expect"]
    assert logged[-1].actor.startswith("person:")
    assert "server-a" in logged[-1].target + logged[-1].outcome
    assert 'ahead=["port 4444"]' in logged[-1].target + logged[-1].outcome


def test_without_ahead_an_unknown_name_is_not_remembered(world: World) -> None:
    world.report()
    assert say(world, ("port", "4444"), ahead=False).json() == {"marked": 0, "left": 0}
    world.report(("0.0.0.0", 4444))  # noqa: S104
    assert world.new() == ["port 4444"]


def test_removing_a_machine_forgets_what_was_said_ahead(world: World) -> None:
    world.report()
    say(world, ("port", "4444"))
    assert world.client.delete(f"{BASE}/machines/server-a", headers=world.admin).status_code == 200
    with world.core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM system_machine_ahead").fetchone() == (0,)
