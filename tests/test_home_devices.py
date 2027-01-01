"""Devices at home (issue #382) through the real app: what an agent may send, what is kept of
whom, and what adding, mail and merging do. Synthetic data only."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvd_agent import cli
from mvd_agent import devices as agent_devices
from mvd_agent.checks.result import Previous
from strong import strong_headers

import mvd.ui
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.monitoring.service import Service

NODE = shutil.which("node")
START = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
ROUTER, PHONE, OTHER = "00:00:5e:00:53:01", "02:00:5e:00:53:02", "00:00:5e:00:53:03"


@dataclass
class World:
    core: Core
    client: TestClient
    me: dict[str, str]
    agent: dict[str, str]
    clock: list[datetime]

    def later(self, **delta: float) -> None:
        self.clock[0] += timedelta(**delta)

    def see(self, mac: str, address: str = "192.0.2.1", ago: int = 0, name: Any = None) -> Any:
        found = {"mac": mac, "address": address, "ago": ago, "name": name}
        return self.send([found])

    def send(self, found: list[dict[str, Any]]) -> Any:
        return self.client.post(
            "/api/system/agent/devices", json={"devices": found}, headers=self.agent
        )

    def list(self) -> dict[str, Any]:
        answer = self.client.get("/api/monitoring/devices", headers=self.me)
        assert answer.status_code == 200, answer.text
        found: dict[str, Any] = answer.json()
        return found

    def one(self, mac: str) -> dict[str, Any]:
        found = self.list()
        [line] = [d for d in found["added"] + found["found"] if mac in d["hardware"]]
        assert isinstance(line, dict)
        return line

    def do(self, mac: str, what: str = "", **body: Any) -> Any:
        path = f"/api/monitoring/devices/{self.one(mac)['id']}{what}"
        method = "POST" if what else "PUT"
        return self.client.request(method, path, json=body, headers=self.me)

    def desired(self) -> dict[str, Any]:
        found: dict[str, Any] = self.client.get(
            "/api/system/agent/desired", headers=self.agent
        ).json()
        return found


def person(core: Core, name: str, *rights: str) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for pattern in rights:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    clock = [START]
    monkeypatch.setattr(Service, "now", lambda _: clock[0])
    core = build_core(tmp_path / "data")
    client = TestClient(create_app(core))
    me = person(
        core, "robin", "system.machine.manage", "monitoring.device.read", "monitoring.device.manage"
    )
    code = client.post("/api/system/machines", json={"name": "server-a"}, headers=me).json()["code"]
    enrol = {"machine": "server-a", "code": code, "version": "0.1"}
    token = client.post("/api/system/agent/enrol", json=enrol).json()["token"]
    made = World(core, client, me, {"Authorization": f"Bearer {token}"}, clock)
    yield made
    core.store.close()


def test_found_then_added_then_here_since(world: World) -> None:
    assert world.see(ROUTER, name="gate").json() == {"stored": 1}
    found = world.list()
    assert found["added"] == []
    [line] = found["found"]
    assert (line["name"], line["since"], line["alert"]) == ("gate", None, False)
    assert world.desired()["devices"] == []  # a found device is never asked anything

    added = world.do(ROUTER, "/add", kind="printer").json()
    assert added["added"]
    assert not added["alert"]
    assert world.desired()["devices"] == ["192.0.2.1"]
    world.later(minutes=5)
    world.see(ROUTER)
    first = world.one(ROUTER)["since"]
    assert first == world.clock[0].isoformat()
    world.later(minutes=5)
    world.see(ROUTER, "192.0.2.9")  # another address, still the same line
    line = world.one(ROUTER)
    assert (line["since"], line["address"], line["here"]) == (first, "192.0.2.9", True)
    world.later(hours=3)
    assert not world.one(ROUTER)["here"]
    world.see(ROUTER)
    assert world.one(ROUTER)["since"] == world.clock[0].isoformat()


def test_mail_is_on_for_a_router_only_and_makes_a_check(world: World) -> None:
    world.see(ROUTER, name="gate")
    world.see(OTHER, "192.0.2.3")
    assert world.do(ROUTER, "/add", kind="router", name="Front gate").json()["alert"]
    assert not world.do(OTHER, "/add", kind="media").json()["alert"]
    [check] = [c for c in world.desired()["checks"] if c["type"] == "device"]
    assert check["settings"] == {"address": "192.0.2.1", "macs": [ROUTER]}
    assert world.do(ROUTER, name="Back gate").json()["name"] == "Back gate"
    registry = Service(world.core).registry()
    assert registry is not None
    assert [s.name for s in registry.systems.values()] == ["Back gate"]
    assert not world.do(ROUTER, alert=False).json()["alert"]
    assert world.desired()["checks"] == []
    assert world.do(ROUTER, alert=True).json()["alert"]
    assert not world.do(ROUTER, "/remove").json()["alert"]
    assert world.desired()["checks"] == []
    assert world.one(ROUTER)["own_name"] == "Back gate"


def test_a_check_removed_on_monitoring_is_gone_here_too(world: World) -> None:
    world.see(ROUTER)
    world.do(ROUTER, "/add", kind="router")
    [check] = world.desired()["checks"]
    Service(world.core).editor().remove_check(check["id"])
    assert not world.one(ROUTER)["alert"]
    assert world.do(ROUTER, alert=True).json()["alert"]


def test_of_a_personal_device_only_the_last_time_is_kept(world: World) -> None:
    world.see(PHONE, "192.0.2.2")
    assert world.do(PHONE, "/add", kind="phone").json()["personal"]
    for _ in range(3):
        world.later(hours=2)
        world.see(PHONE, "192.0.2.2")
    line = world.one(PHONE)
    assert (line["since"], line["last_seen"]) == (None, world.clock[0].isoformat())
    refused = world.do(PHONE, alert=True)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "personal")
    # The log knows which line somebody changed, and nothing about when the phone was there.
    log = world.core.audit.entries()
    assert not any(PHONE in str(e) or "192.0.2.2" in str(e) for e in log)
    # Nor does a report itself leave a line, which would come exactly when a phone does.
    world.see(PHONE, "192.0.2.2")
    assert len(world.core.audit.entries()) == len(log)


def test_an_unknown_kind_is_treated_as_personal(world: World) -> None:
    world.see(OTHER)
    assert world.do(OTHER, "/add").json()["personal"]
    world.later(minutes=5)
    world.see(OTHER)
    assert world.one(OTHER)["since"] is None
    assert world.do(OTHER, "/add", alert=True).status_code == 422


def measured(world: World, status: str = "healthy") -> str:
    [check] = [c["id"] for c in world.desired()["checks"] if c["type"] == "device"]
    result = {"check": check, "status": status, "summary_en": "x", "summary_nl": "x"}
    sent = world.client.post(
        "/api/system/agent/checks", json={"results": [result]}, headers=world.agent
    )
    assert check in sent.text
    assert '"ok"' in sent.text, sent.text
    return str(check)


def kept(world: World, check: str) -> int:
    """In how many rows of the whole database the check is still named, the log aside."""
    with world.core.store.reading() as conn:
        tables = [
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if r[0] != "audit_log"
        ]
        return sum(
            check in str(tuple(row))
            for table in tables
            for row in conn.execute(f'SELECT * FROM "{table}"')
        )


@pytest.mark.parametrize("before", ["on", "off", "out", "gone"])
def test_becoming_personal_erases_all_that_was_measured(world: World, before: str) -> None:
    world.see(ROUTER)
    world.do(ROUTER, "/add", kind="router")
    for status in ("failed", "failed", "failed", "healthy", "healthy", "healthy", "failed"):
        check = measured(world, status)
        world.later(minutes=6)
    if before != "on":  # an open incident holds back turning it off, not the erasing
        for _ in range(3):
            measured(world)
            world.later(minutes=6)
    if before == "off":
        assert world.do(ROUTER, alert=False).status_code == 200
    elif before == "out":
        assert world.do(ROUTER, "/remove").status_code == 200
    elif before == "gone":
        Service(world.core).editor().remove_check(check)
    assert kept(world, check) > 0
    changed = world.do(ROUTER, kind="phone").json()
    assert (changed["alert"], changed["since"]) == (False, None)
    assert kept(world, check) == 0


@pytest.mark.parametrize("agents", ["people", "agents"])
def test_a_problem_goes_by_mail_and_leaves_no_push(world: World, agents: str) -> None:
    core = world.core
    pushed: list[Any] = []
    core.push.event = lambda *a, **k: pushed.append(a)  # type: ignore[method-assign,assignment]
    core.settings.save("monitoring.notices.first", agents, by="operator")
    world.see(ROUTER, name="gate")
    world.do(ROUTER, "/add", kind="router")
    for _ in range(4):
        measured(world, "failed")
        world.later(minutes=6)
    service = Service(core)
    registry = service.registry()
    assert registry is not None
    due = service.ledger.pending_notices()
    assert due
    if agents == "agents":
        due, stories = service._agents_first(registry, world.clock[0], quiet=False)
        assert due
        assert stories == {}
    assert service._push(registry, due, {})[1] == set()
    assert pushed == []


def test_mail_off_and_on_again(world: World) -> None:
    for mac, address in ((ROUTER, "192.0.2.1"), (OTHER, "192.0.2.3")):
        world.see(mac, address, name="gate")
        assert world.do(mac, "/add", kind="router").json()["alert"]
        for alert in (False, True, False):
            assert world.do(mac, alert=alert).json()["alert"] is alert
    registry = Service(world.core).registry()
    assert registry is not None
    assert not registry.systems


def test_no_system_stays_when_its_check_was_removed_elsewhere(world: World) -> None:
    world.see(ROUTER, name="gate")
    world.do(ROUTER, "/add", kind="router", name="Thing of Robin")
    Service(world.core).editor().remove_check(measured(world))
    assert world.do(ROUTER, alert=True).json()["alert"]
    registry = Service(world.core).registry()
    assert registry is not None
    assert len(registry.systems) == 1
    Service(world.core).editor().remove_check(measured(world))
    world.do(ROUTER, kind="phone")
    registry = Service(world.core).registry()
    assert registry is None or not registry.systems


def test_an_unknown_kind_again_erases_too(world: World) -> None:
    world.see(ROUTER)
    world.do(ROUTER, "/add", kind="router")
    check = measured(world)
    assert world.do(ROUTER, kind="").json()["kind"] is None
    assert kept(world, check) == 0


@pytest.mark.parametrize("phone_first", [True, False])
def test_merged_with_a_phone_it_is_a_phone(world: World, phone_first: bool) -> None:
    world.see(PHONE, "192.0.2.2")
    world.do(PHONE, "/add", kind="phone")
    world.see(OTHER, "192.0.2.3")
    world.do(OTHER, "/add", kind="computer", alert=True)
    check = measured(world)
    if phone_first:
        done = world.do(PHONE, "/merge", into=world.one(OTHER)["id"])
    else:
        into = world.one(PHONE)["id"]
        assert world.do(OTHER, "/merge", into=into).json()["detail"]["code"] == "has_alert"
        world.do(OTHER, alert=False)
        done = world.do(OTHER, "/merge", into=into)
    assert (done.json()["kind"], done.json()["alert"]) == ("phone", False)
    assert kept(world, check) == 0
    world.later(minutes=5)
    world.see(PHONE, "192.0.2.2")
    assert world.one(PHONE)["since"] is None


def test_since_starts_again_after_a_merge_over_a_gap(world: World) -> None:
    world.see(ROUTER)
    world.do(ROUTER, "/add", kind="media")
    world.later(minutes=5)
    world.see(ROUTER)
    assert world.one(ROUTER)["since"]
    world.later(days=5)
    world.see(OTHER, "192.0.2.3")
    done = world.do(OTHER, "/merge", into=world.one(ROUTER)["id"]).json()
    assert (done["since"], done["here"]) == (None, True)


def test_another_machine_cannot_change_a_line(world: World) -> None:
    world.see(ROUTER, name="gate")
    world.do(ROUTER, "/add", kind="router")
    first, me = world.agent, world.me
    made = world.client.post("/api/system/machines", json={"name": "server-b"}, headers=me).json()
    enrol = {"machine": "server-b", "code": made["code"], "version": "0.1"}
    token = world.client.post("/api/system/agent/enrol", json=enrol).json()["token"]
    world.agent = {"Authorization": f"Bearer {token}"}
    world.later(minutes=5)
    assert world.see(ROUTER, "10.9.9.9", name="other").json() == {"stored": 0}
    many = [
        {"mac": f"00:00:5e:01:00:{n:02x}", "address": "10.9.9.9", "ago": 0, "name": None}
        for n in range(200)
    ]
    for turn in range(3):
        world.send(
            [{**d, "mac": str(d["mac"]).replace("5e:01", f"5e:{turn + 1:02x}")} for d in many]
        )
    assert len(world.list()["found"]) == 300
    line = world.one(ROUTER)
    assert (line["address"], line["name"], line["machine"]) == ("192.0.2.1", "gate", "server-a")
    world.later(days=2)
    assert world.see(ROUTER, "10.9.9.9").json() == {"stored": 0}  # it has a check
    # Merged with a line of the other machine, it stays with the one that measures it.
    world.see(PHONE, "10.9.9.7")
    merged = world.do(PHONE, "/merge", into=line["id"]).json()
    assert (merged["machine"], merged["address"]) == ("server-a", "192.0.2.1")
    world.agent = first
    assert world.see(ROUTER, "192.0.2.1").json() == {"stored": 1}
    assert world.see(OTHER, "192.0.2.3").json() == {"stored": 1}


def test_monitoring_never_shows_an_address(world: World) -> None:
    world.see(ROUTER)
    world.do(ROUTER, "/add", kind="router")
    registry = Service(world.core).registry()
    assert registry is not None
    assert "192.0.2." not in str([*registry.systems.values(), *registry.checks.values()])


def test_who_may_change_but_not_look_hears_nothing(world: World) -> None:
    world.see(ROUTER)
    device = world.one(ROUTER)["id"]
    hand = person(world.core, "kim", "monitoring.device.manage")
    done = world.client.put(f"/api/monitoring/devices/{device}", json={}, headers=hand)
    assert done.json() == {"id": device}


def test_two_lines_of_one_device_become_one(world: World) -> None:
    world.see(PHONE, "192.0.2.2")
    world.later(days=1)
    world.see("06:00:5e:00:53:09", "192.0.2.7")
    new = world.one("06:00:5e:00:53:09")
    assert new["changing"]
    world.do(PHONE, "/add", kind="phone", name="Phone of Robin")
    assert world.do(PHONE, "/merge", into=new["id"]).status_code == 200
    line = world.one(PHONE)
    assert line == world.one("06:00:5e:00:53:09")
    assert (line["name"], line["added"], line["address"]) == ("Phone of Robin", True, "192.0.2.7")
    assert world.do(PHONE, "/merge", into=line["id"]).status_code == 422


def test_a_device_that_was_not_added_is_forgotten(world: World) -> None:
    world.see(OTHER)
    world.see(PHONE, "192.0.2.2")
    world.do(PHONE, name="Phone of Robin", kind="phone")
    world.later(days=31)
    world.see(ROUTER)
    assert {m for d in world.list()["found"] for m in d["hardware"]} == {ROUTER}


def test_only_who_holds_the_right_by_name(world: World) -> None:
    world.see(ROUTER)
    looker = person(world.core, "sam", "*")
    assert world.client.get("/api/monitoring/devices", headers=looker).status_code == 403
    reader = person(world.core, "kim", "monitoring.device.read")
    seen = world.client.get("/api/monitoring/devices", headers=reader).json()
    assert not seen["can_manage"]
    path = f"/api/monitoring/devices/{seen['found'][0]['id']}"
    assert world.client.post(f"{path}/add", json={}, headers=reader).status_code == 403
    assert world.client.get("/api/monitoring/devices", headers=world.agent).status_code == 403
    assert world.do(ROUTER, "/merge", into="hd_000000000000").status_code == 404
    assert (
        world.client.put("/api/monitoring/devices/x", json={}, headers=world.me).status_code == 404
    )


@pytest.mark.parametrize(
    "wrong",
    [
        {"mac": "00:00:5E:00:53:01"},
        {"address": "203.0.113.5x"},
        {"address": "8.8.8.8"},
        {"address": "127.0.0.1"},
        {"ago": -1},
        {"name": "x" * 81},
        {"extra": 1},
    ],
)
def test_a_wrong_report_stores_nothing(world: World, wrong: dict[str, Any]) -> None:
    good = {"mac": ROUTER, "address": "192.0.2.1", "ago": 0, "name": None}
    assert world.send([good, {**good, "mac": OTHER, **wrong}]).status_code == 400
    assert world.list()["found"] == []


def test_the_agent_reads_its_own_network_only() -> None:
    asked: list[str] = []
    answers: set[str] = set()
    waited: list[float] = []

    def runner(argv: list[str]) -> str | None:
        if argv[0].endswith("ping"):
            asked.append(argv[-1])
            return "1 received" if argv[-1] in answers else None
        if "addr" in argv:
            nets = [("eth0", "192.168.7.2", 24), ("docker0", "172.17.0.1", 16)]
            return json.dumps(
                [{"ifname": n, "addr_info": [{"local": a, "prefixlen": p}]} for n, a, p in nets]
            )
        if "neigh" in argv:
            rows = [
                ("192.168.7.1", "eth0", ROUTER, "REACHABLE", 4),
                ("192.168.7.3", "eth0", OTHER, "STALE", 900),
                ("192.168.7.4", "eth0", PHONE, "FAILED", 1),
                ("172.17.0.2", "docker0", "02:42:ac:11:00:02", "REACHABLE", 1),
            ]
            return json.dumps(
                [
                    {"dst": d, "dev": i, "lladdr": m, "state": [s], "confirmed": c}
                    for d, i, m, s, c in rows
                ]
            )
        return "=;eth0;IPv4;x;_http._tcp;local;gate.local;192.168.7.1;80;\n"

    found = agent_devices.collect(["192.168.7.3", "203.0.113.9", "192.168.7.255", "x"], runner)
    assert found == [
        {"mac": ROUTER, "address": "192.168.7.1", "ago": 4, "name": "gate"},
        {"mac": OTHER, "address": "192.168.7.3", "ago": 900, "name": None},
    ]
    assert asked == ["192.168.7.3"]

    def status(*macs: str) -> str:
        raw = {"address": "192.168.7.1", "macs": list(macs)}
        return agent_devices.measure(raw, START, None, runner, waited.append).status

    assert status(ROUTER) == "healthy"
    assert status(PHONE, ROUTER) == "healthy"
    assert waited == []
    assert status(OTHER) == "failed"
    assert waited == [agent_devices.PATIENCE]
    # Still gone: no second wait. Back, with a ping it blocks: what the last round brought up.
    last = Previous(START - timedelta(minutes=5), {"answers": 0.0})
    for mac, status_now in ((OTHER, "failed"), (ROUTER, "healthy")):
        raw = {"address": "192.168.7.9", "macs": [mac]}
        assert agent_devices.measure(raw, START, last, runner, waited.append).status == status_now
    # Measured again too soon: an answer of before the failure does not count.
    last = Previous(START - timedelta(seconds=3), {"answers": 0.0})
    raw = {"address": "192.168.7.9", "macs": [ROUTER]}
    assert agent_devices.measure(raw, START, last, runner, waited.append).status == "failed"
    assert len(waited) == 1
    # A ping that was answered says it now, whatever the age of the entry; but only for the
    # device that has the address.
    answers.add("192.168.7.3")
    raw = {"address": "192.168.7.3", "macs": [OTHER]}
    assert agent_devices.measure(raw, START, None, runner, waited.append).status == "healthy"
    raw["macs"] = [PHONE]
    assert agent_devices.measure(raw, START, None, runner, waited.append).status == "failed"
    again = agent_devices.collect(["192.168.7.3"], runner)
    assert again is not None
    assert [d["ago"] for d in again] == [0, 4]
    odd = json.dumps([{"dst": "192.168.7.1", "dev": "eth0", "lladdr": ROUTER, "state": 5}])
    assert agent_devices.neighbours(odd, agent_devices.networks(runner)) == {}
    assert status() == "unknown"
    assert agent_devices.collect([], lambda argv: None) is None


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_says_no_more_than_is_known() -> None:
    page = (Path(mvd.ui.__file__).parent / "static" / "home_devices.js").read_text("utf-8")
    page = "\n".join(line for line in page.splitlines() if not line.startswith("import "))
    script = (
        page.replace("export ", "")
        + """
const t = (key, args) => [key, ...Object.values(args || {})].join("|");
const when = (x) => x;
const d = { here: true, since: "s", last_seen: "l", alert: false };
const filled = (alert, kind) => ({
  elements: { name: { value: "n" }, kind: { value: kind }, alert: { checked: alert } },
});
console.log(JSON.stringify([
  stateText(t, d, when),
  stateText(t, { ...d, since: null }, when),
  stateText(t, { ...d, here: false }, when),
  changeOf(filled(false, "router"), d), changeOf(filled(true, ""), d),
]));
"""
    )
    assert NODE is not None
    done = subprocess.run(
        [NODE, "--input-type=module", "-"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [
        "home_devices.state.since|s",
        "home_devices.state.here",
        "home_devices.state.away|l",
        {"name": "n", "kind": "router"},
        {"name": "n", "kind": "", "alert": True},
    ]


def test_the_agent_tells_what_it_found(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[Any] = []
    asked: list[Any] = []

    def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> None:
        told.append((method, path, body))

    monkeypatch.setattr(cli, "call", call)

    def collect(added: Any) -> list[dict[str, Any]]:
        asked.append(added)
        return [{"mac": 1}]

    monkeypatch.setattr(agent_devices, "collect", collect)
    cli.send_devices("x", "t", {"devices": ["192.0.2.1"]})
    cli.send_devices("x", "t", {})  # an older MVD asks nothing
    assert asked == [["192.0.2.1"], []]
    assert told[0] == ("POST", "/api/system/agent/devices", {"devices": [{"mac": 1}]})
    monkeypatch.setattr(agent_devices, "collect", lambda added: None)
    cli.send_devices("x", "t", {})
    assert len(told) == 2
