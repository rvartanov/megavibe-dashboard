"""The visitors of the public sites (issue #63) through the real app: what an agent may send,
what is kept, who may see it, and the page's own arithmetic in Node. Synthetic data only."""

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
from strong import strong_headers

import mvd.ui
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.monitoring.visits import SiteVisits

NODE = shutil.which("node")
SITE = "blog.example.test"


@dataclass
class World:
    core: Core
    client: TestClient
    me: dict[str, str]
    agent: dict[str, str]

    def send(self, back: int = 0, **found: Any) -> Any:
        """The totals of one site, ``back`` days ago."""
        site = {"site": SITE, "visitors": 0, "views": 0, "downloads": 0, "bots": 0, "own": 0}
        body = {"day": day(back), "sites": [{**site, "tops": {}, **found}]}
        return self.client.post("/api/system/agent/visits", json=body, headers=self.agent)

    def get(self, path: str = "", headers: dict[str, str] | None = None) -> Any:
        return self.client.get(f"/api/monitoring/visitors{path}", headers=headers or self.me)


def day(back: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(days=back)).date().isoformat()


def person(core: Core, name: str, **right: str) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, **right)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    core = build_core(tmp_path / "data")
    monkeypatch.setattr(SiteVisits, "today", lambda _: datetime.now(UTC).date())
    client = TestClient(create_app(core))
    me = person(core, "robin", pattern="system.machine.manage")
    robin = core.identities.by_name("robin")
    assert robin is not None
    core.permissions.grant(robin, by=robin, bootstrap=True, pattern="monitoring.visitors.view")
    code = client.post("/api/system/machines", json={"name": "server-a"}, headers=me).json()["code"]
    enrol = {"machine": "server-a", "code": code, "version": "0.1"}
    token = client.post("/api/system/agent/enrol", json=enrol).json()["token"]
    yield World(core, client, me, {"Authorization": f"Bearer {token}"})
    core.store.close()


def test_totals_add_up_over_sites_and_days(world: World) -> None:
    assert world.get().json()["sites"] == []
    assert world.send(visitors=5, views=9).json() == {"stored": 1}
    world.send(3, visitors=4, views=4, downloads=2)
    world.send(10, visitors=2, views=2)
    world.send(18, visitors=1, views=1)
    world.send(site="old.example.test", bots=7)
    world.send(site="inside.example.test", own=7)
    found = world.get().json()
    by_site = {s["site"]: s for s in found["sites"]}
    assert set(by_site) == {SITE, "old.example.test"}  # nobody but ourselves asked for the other
    line = by_site[SITE]
    assert (line["today"], line["week"], line["month"], line["downloads"]) == (5, 9, 12, 2)
    assert line["trend"] == "up"
    assert len(line["series"]) == len(found["days"]) == 30
    assert by_site["old.example.test"]["month"] == 0
    assert found["total"]["month"] == 12


def test_a_day_grows_and_never_shrinks(world: World) -> None:
    world.send(visitors=5, views=9, tops={"page": [["/", 9]]})
    world.send(visitors=6, views=12, tops={"page": [["/", 10], ["/a/", 2]]})
    assert world.send(visitors=1, views=1, tops={"page": [["/", 1]]}).json() == {"stored": 0}
    found = world.get(f"/{SITE}").json()
    assert found["totals"]["views"] == 12
    assert found["tops"]["page"] == [["/", 10], ["/a/", 2]]


def test_a_site_over_any_period(world: World) -> None:
    for back in range(5):
        world.send(back, visitors=back + 1, views=3, tops={"country": [["NL", 1]]})
    found = world.get(f"/{SITE}?start={day(4)}&end={day(3)}").json()
    assert [d["visitors"] for d in found["days"]] == [5, 4]
    assert found["totals"]["visitors"] == 9
    assert found["tops"]["country"] == [["NL", 2]]
    assert len(world.get(f"/{SITE}?days=7").json()["days"]) == 7
    assert world.get("/other.example.test").status_code == 404
    assert world.get("/..%2f").status_code == 404
    assert world.get(f"/{SITE}?start={day(1)}&end={day(3)}").status_code == 400
    assert world.get(f"/{SITE}?start=0001-01-01").status_code == 400
    assert world.get(f"/{SITE}?end=0001-01-01").status_code == 400


@pytest.mark.parametrize(
    "found",
    [
        {"site": "<b>.example"},
        {"visitors": -1},
        {"visitors": "5"},
        {"address": "192.0.2.1"},
        {"tops": {"address": [["192.0.2.1", 1]]}},
        {"tops": {"page": [["x" * 131, 1]]}},
        {"tops": {"page": [["/", 1]] * 101}},
    ],
)
def test_only_the_agreed_totals_are_taken(world: World, found: dict[str, Any]) -> None:
    assert world.send(**found).status_code == 400
    assert world.get().json()["sites"] == []


def test_a_day_too_old_or_still_to_come_is_refused(world: World) -> None:
    assert world.send(21).status_code == 400
    assert world.send(-2).status_code == 400
    assert world.send(19).status_code == 200


def test_who_may_send_and_who_may_look(world: World) -> None:
    assert world.client.post("/api/system/agent/visits", json={}).status_code == 401
    assert world.client.get("/api/monitoring/visitors").status_code == 401
    mine = world.agent
    world.agent = world.me
    assert world.send(visitors=1).status_code == 403
    assert world.get(headers=mine).status_code == 403  # the machine itself may not look
    operator = person(world.core, "sam", role="monitoring-operator")
    assert world.get(headers=operator).status_code == 403
    assert world.get(f"/{SITE}", headers=operator).status_code == 403
    viewer = person(world.core, "alex", pattern="monitoring.visitors.view")
    assert world.get(headers=viewer).status_code == 200
    # Reading everything includes this.
    assert world.get(headers=person(world.core, "kim", role="viewer")).status_code == 200


def test_a_machine_cannot_fill_the_list_with_names(world: World) -> None:
    stored = [world.send(site=f"s{n}.example.test", views=1).json()["stored"] for n in range(102)]
    assert sum(stored) == 100


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_reads_its_address_and_shows_weeks_of_a_long_period(tmp_path: Path) -> None:
    static = Path(mvd.ui.__file__).parent / "static"
    source = (static / "visitors.js").read_text(encoding="utf-8")
    module = tmp_path / "visitors.mjs"
    module.write_text(source.replace('"/static/', f'"{static.as_uri()}/'), encoding="utf-8")
    script = f"""
      import {{ wanted, pointsOf, linePoints }} from {json.dumps(module.as_uri())};
      const days = Array.from({{length: 123}}, (_, i) => ({{
        day: `d${{i}}`, visitors: 1, views: 2, downloads: 0 }}));
      console.log(JSON.stringify([
        wanted("#/visitors"), wanted("#/visitors/a.example.test?days=90"),
        wanted("#/visitors/a.example.test?from=2026-01-01&to=2026-01-31"),
        wanted("#/visitors/a.example.test?from=2026-02-01&to=2026-01-31&days=5"),
        wanted("#/visitors/%"),
        pointsOf(days), pointsOf(days.slice(0, 5)).length, linePoints([0, 2], 10, 20)]));
    """
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    all_sites, ninety, own, wrong, broken, weeks, few, points = json.loads(done.stdout)
    site = "a.example.test"
    assert all_sites == {"site": "", "days": 30}
    assert ninety == {"site": site, "days": 90}
    assert own == {"site": site, "days": 30, "start": "2026-01-01", "end": "2026-01-31"}
    assert wrong == {"site": site, "days": 30}
    assert broken["site"] == ""
    assert len(weeks) == 17
    assert weeks[0] == {"day": "d4", "visitors": 7, "views": 14, "downloads": 0}
    assert few == 5
    assert points == "0.0,18.0 10.0,2.0"
