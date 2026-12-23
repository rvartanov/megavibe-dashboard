"""Counting visitors from Caddy's access logs (made-up lines). An address for documentation is
not a public one and would count as our own, so visitors get the addresses of public resolvers."""

from __future__ import annotations

import configparser
import gzip
import json
import os
import stat
import time
import tomllib
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import cli, visits
from mvd_agent.client import AgentError
from mvd_agent.geo import MARKER, Countries, GeoError

ROOT = Path(__file__).parents[2]
NOON = datetime(2026, 1, 15, 12, 0, tzinfo=UTC).timestamp()
DAY = 86400
A, B = "1.1.1.1", "8.8.8.8"
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15"
    " (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    " (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


@pytest.fixture(autouse=True)
def utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "UTC")
    visits.time.tzset()


def line(
    uri: str = "/",
    *,
    ip: str = A,
    at: float = NOON,
    agent: str = FIREFOX,
    host: str = "blog.example.test",
    status: int = 200,
    size: int = 5000,
    kind: str = "text/html; charset=utf-8",
    method: str = "GET",
    **headers: str,
) -> bytes:
    sent = {"User-Agent": agent, "Accept-Language": "nl", "Sec-Fetch-Mode": "navigate"}
    sent |= {name.replace("_", "-"): value for name, value in headers.items()}
    request = {
        "remote_ip": ip,
        "client_ip": ip,
        "method": method,
        "host": host,
        "uri": uri,
        "headers": {name: [value] for name, value in sent.items() if value},
    }
    about = {"ts": at, "request": request, "status": status, "size": size}
    return json.dumps({**about, "resp_headers": {"Content-Type": [kind]}}).encode() + b"\n"


class Machine:
    def __init__(self, folder: Path) -> None:
        self.logs, self.state, self.memory = (folder / n for n in ("logs", "state", "run"))
        for made in (self.logs, self.state, self.memory):
            made.mkdir()
        self.log = self.logs / "blog.log"
        self.rule = visits.rules(folder / "none.toml")
        self.countries: Countries | None = None

    def write(self, *lines: bytes) -> None:
        with self.log.open("ab") as file:
            file.write(b"".join(lines))

    def run(self, now: float = NOON) -> int:
        out = self.state / "visits.json"
        held = visits.take(self.memory)
        return visits.run(self.logs, out, self.memory, held, self.rule, self.countries, now)

    def told(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads((self.state / "visits.json").read_text())["days"]
        return found

    def site(self, day: str = "2026-01-15") -> dict[str, Any]:
        (found,) = self.told()[day]
        return dict(found)

    def files(self) -> str:
        found = [p for folder in (self.state, self.memory) for p in folder.iterdir()]
        return "\n".join(p.read_text() for p in found)


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def kind(raw: bytes, rule: visits.Rules | None = None) -> str | None:
    hit = visits.parse(raw, rule or visits.rules(Path("/nonexistent")))
    return None if hit is None else hit.kind


def test_one_visitor_counts_once_per_day_and_site(machine: Machine) -> None:
    machine.write(line("/"), line("/about/?from=mail"), line("/", ip=B), line("/", agent=IPHONE))
    assert machine.run() == 0
    found = machine.site()
    assert (found["visitors"], found["views"]) == (3, 4)
    assert found["tops"]["page"] == [["/", 3], ["/about/", 1]]
    assert found["tops"]["device"] == [["computer", 2], ["phone", 1]]
    assert found["tops"]["browser"] == [["Firefox", 2], ["Safari", 1]]
    machine.write(line("/more/"), line("/", ip="9.9.9.9"))
    machine.run(NOON + 300)
    assert (machine.site()["visitors"], machine.site()["views"]) == (4, 6)


def test_an_address_is_in_no_file(machine: Machine) -> None:
    v6 = "2606:4700:4700:1::1234"
    machine.write(line("/"), line("/", ip=v6), line("/episode.mp3", ip=B, kind="audio/mpeg"))
    machine.run()
    everything = machine.files()
    assert machine.site()["visitors"] == 2
    for kept in (A, B, v6, "2606:4700", str(int(ip_address(v6)) >> 64), "Mozilla", "rv:130"):
        assert kept not in everything


def test_the_day_key_is_only_in_memory_and_gone_after_midnight(machine: Machine) -> None:
    machine.write(line("/"))
    machine.run()
    held = json.loads((machine.memory / "today.json").read_text())
    (key,) = held["keys"].values()
    (mark,) = held["seen"]["2026-01-15"]
    kept = "".join(p.read_text() for p in machine.state.iterdir())
    assert key not in kept
    assert mark not in kept
    machine.write(line("/late/", at=NOON + 43100, ip=B), line("/", at=NOON + 43300))
    machine.run(NOON + 43500)  # five past midnight
    assert machine.site("2026-01-15")["visitors"] == 2  # the last minutes still count
    assert machine.site("2026-01-16")["visitors"] == 1
    held = json.loads((machine.memory / "today.json").read_text())
    assert list(held["keys"]) == list(held["seen"]) == ["2026-01-16"]
    assert key not in machine.files()
    assert mark not in machine.files()
    # What still comes in for the day before cannot be told apart any more, so it is not counted.
    machine.write(line("/", at=NOON, ip="9.9.9.9"))
    machine.run(NOON + 43800)
    assert machine.site("2026-01-15")["visitors"] == 2


def test_the_same_visitor_has_another_mark_every_day(machine: Machine) -> None:
    marks = set()
    for day in range(3):
        machine.write(line("/", at=NOON + day * DAY))
        machine.run(NOON + day * DAY)
        ((mark,),) = json.loads((machine.memory / "today.json").read_text())["seen"].values()
        marks.add(mark)
    assert len(marks) == 3


@pytest.mark.parametrize("wrong", ["config", "state", "logs"])
def test_the_key_also_goes_when_the_run_fails(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wrong: str
) -> None:
    machine.write(line("/"))
    machine.run()
    config = tmp_path / "visits.toml"
    if wrong == "config":
        config.write_text("bots = 3\n")
    elif wrong == "state":
        (machine.state / "state.json").write_text('{"version": 1}')
    else:
        machine.log.unlink()
        machine.logs.rmdir()
    monkeypatch.setattr(visits.time, "time", lambda: NOON + DAY)
    places = {"--logs": machine.logs, "--memory": machine.memory, "--config": config}
    places |= {"--out": machine.state / "visits.json", "--countries": tmp_path / "none"}
    done = visits.main([str(part) for pair in places.items() for part in pair])
    assert done == (0 if wrong == "logs" else 1)
    assert "2026-01-15" not in "".join(p.read_text() for p in machine.memory.iterdir())


def test_a_run_that_is_killed_leaves_no_key(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.write(line("/"))
    machine.run()
    (machine.memory / ".today.json.tmp").write_text("the rest of an earlier run")

    def killed(*_: Any) -> None:
        assert list(machine.memory.iterdir()) == []
        raise KeyboardInterrupt

    monkeypatch.setattr(visits, "read_logs", killed)
    with pytest.raises(KeyboardInterrupt):
        machine.run(NOON + DAY)
    assert list(machine.memory.iterdir()) == []


def test_a_line_from_far_ahead_keeps_no_key(machine: Machine) -> None:
    machine.write(line("/", at=NOON + 40 * DAY), line("/"))
    machine.run()
    held = json.loads((machine.memory / "today.json").read_text())
    assert list(held["keys"]) == ["2026-01-15"]


def test_a_very_long_address_takes_no_time(machine: Machine) -> None:
    long = [line("/" + part * 100_000, status=404) for part in ("a", "a1", "-", "a@", "%41")]
    long += [line(agent="Mozilla/5.0 " + p * 20_000) for p in ("Android ", "Version/1", "bo")]
    began = time.perf_counter()
    for raw in long:
        hit = visits.parse(raw, machine.rule)
        assert hit is not None
        assert len(hit.path) <= visits.MAX_NAME
        visits.device(hit.agent), visits.browser(hit.agent)
    assert time.perf_counter() - began < 2


def test_a_time_that_is_none_does_not_count(machine: Machine) -> None:
    for at in (float("nan"), 1e18, 1e300, -5.0):
        assert kind(line(at=at)) is None


def test_a_broken_rolled_file_does_not_stop_the_site(machine: Machine) -> None:
    whole = bytearray(gzip.compress(b"".join(line(f"/{n}/") for n in range(300))))
    whole[60:90] = bytes(30)
    (machine.logs / "blog-2026-01-15T11-00-00.000.log.gz").write_bytes(bytes(whole))
    machine.write(line("/now/"))
    missed = [machine.run(NOON + n * 300) for n in range(4)]
    assert missed == [1, 1, 1, 0]
    assert machine.site()["views"] == 1


def test_bots_with_made_up_names_do_not_crowd_out_a_site(machine: Machine) -> None:
    made_up = [line(host=f"a{n}.example.test", agent=a) for n in range(80) for a in ("x", FIREFOX)]
    made_up += [line(host=f"b{n}.example.test") for n in range(80)]
    machine.write(*made_up, line(), line(ip=B))
    machine.run()
    sites = [found["site"] for found in machine.told()["2026-01-15"]]
    assert len(sites) == visits.MAX_SITES
    assert "blog.example.test" in sites


def test_a_clock_that_was_ahead_does_not_stop_the_count(machine: Machine) -> None:
    machine.run(NOON + 400 * DAY)
    machine.write(line())
    machine.run()
    assert machine.site()["visitors"] == 1


def test_files_are_for_the_program_alone_except_the_totals(machine: Machine) -> None:
    machine.write(line("/"))
    machine.run()
    modes = {
        p.name: stat.S_IMODE(p.stat().st_mode)
        for folder in (machine.state, machine.memory)
        for p in folder.iterdir()
    }
    assert modes == {"state.json": 0o600, "visits.json": 0o640, "today.json": 0o600}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (line(agent="Googlebot/2.1 (+http://www.google.com/bot.html)"), "bot"),
        (line(agent=FIREFOX, Accept_Language=""), "bot"),  # no browser does that
        (line(agent=CHROME, Sec_Fetch_Mode=""), "bot"),  # a real one says how it came to ask
        (line(agent=FIREFOX, Sec_Fetch_Mode=""), "bot"),
        (line(agent=IPHONE, Sec_Fetch_Mode=""), "bot"),
        (
            line(agent=IPHONE.replace("18_0", "15_6").replace("18.0", "15.6"), Sec_Fetch_Mode=""),
            "view",
        ),
        (line(agent=IPHONE.replace("18_0", "13_2_3")), "bot"),
        (line().replace(b"client_ip", b"other"), "view"),
        (line(agent=CHROME), "view"),
        (line(agent="mvd-monitoring/1.0"), "own"),
        (line(ip="100.64.1.2"), "own"),
        (line(ip="192.168.1.2"), "own"),
        (line("/feed.xml", kind="application/xml"), None),
        (line("/static/app.html"), None),
        (line(method="POST"), None),
        (line(status=302), None),
        (line(status=304, kind="", Accept="text/html,*/*"), "view"),
        (line(status=304, kind="", Accept="image/png"), None),
        (line(Sec_Fetch_Dest="iframe"), None),
        (line(Sec_Purpose="prefetch"), None),
        (line(status=404), "error"),
        (line(status=404, agent="curl/8"), None),
        (line(host="192.0.2.1"), None),
        (line("/e.mp3", agent="AppleCoreMedia/1.0", Accept_Language=""), "download"),
        (line("/e.mp3", agent="AppleCoreMedia/1.0", status=206, size=2), None),
        (line("/e.mp3", agent="python-requests/2"), "bot"),
        (b"not json\n", None),
        (b"[]\n", None),
        (b'{"ts": 1e999, "request": {}}\n', None),
    ],
)
def test_what_counts(raw: bytes, expected: str | None) -> None:
    assert kind(raw) == expected


@pytest.mark.parametrize(
    ("uri", "name"),
    [
        ("/", "/"),
        ("/2026/a-title-of-many-words-that-somebody-made-up/", None),
        ("/reset/3f9a0c2b17de4f55a1b2?x=1", "/reset/…"),
        ("/join/Xk39aZq81LmP", "/join/…"),
        ("/u/someone@example.test/", "/u/…/"),
        ("/u/someone%40example.test/", "/u/…/"),
        ("/phone/0612345678", "/phone/…"),
        ("/search?q=private#there", "/search"),
        ("/2026-05-17-a-walk-of-12-km/", None),
        ("/episodes/s01e02.mp3", None),
        ("/show/some-show-2026-12-19.mp3", None),
        ("/show/some-show-3-2026-12-19/", None),
        ("/show/some-show-2026-12-19-about-meters/", None),
        ("/sport/2026-12-10-pyramid-1-2-3-4-3-2-1-5-7-km/", None),
        ("/sport/2026-12-02-swimming-5x200-m-1150-m/", None),
        ("/share/abCdEfGhIjKlMnOpQrStUvWx-yZaBcDe", "/share/…"),
        ("/call/me-on-the-number-06-1234-5678/", "/call/…/"),
        ("/born/2010-12-19/", "/born/…/"),
        ("/born/person-1980-05-17/", "/born/…/"),
        ("/born/person-17-05-1980/", "/born/…/"),
        ("/born/person-17.5.1980/", "/born/…/"),
        ("/call/number-06-12-34-56-78/", "/call/…/"),
        ("/episodes/episode12.mp3", None),
        ("/Episode-12.mp3", None),
        ("/tag/iPhone/", None),
        ("/x/ABCD-1234-EFGH-5678", "/x/…"),
        ("/x/k3x9z2m8q1w5", "/x/…"),
        ("/x/qwertyuiopasdfghjklzxcvbnmqwert", "/x/…"),
        ("/x/abc1-def2-ghi3-jkl4-mno5", "/x/…"),
        ("/x/dGhpcyBpcyBhIHRlc3Q", "/x/…"),
        ("/x/aB3dE5f", "/x/…"),
        ("/x/06-1234-5678", "/x/…"),
        ("/born/1980-05-17", "/born/…"),
        ("/x/203.0.113.77", "/x/…"),
        ("/x/192,0,2,7", "/x/…"),
        ("/x/%2B31612345678", "/x/…"),
        ("/x/tel:+31612345678", "/x/…"),
        ("/x/(020)1234567", "/x/…"),
        ("/x/id=123456789", "/x/…"),
        ("/x/19900517", "/x/…"),
        ("/x/2001:db8::77", "/x/…"),
        ("/caf%C3%A9/%00%0a", "/café/"),
    ],
)
def test_a_path_keeps_no_secret(uri: str, name: str | None) -> None:
    assert visits.page_name(uri) == (uri if name is None else name)


def test_a_download_counts_once_a_day_per_visitor(machine: Machine) -> None:
    part = {"kind": "audio/mpeg", "status": 206, "size": 1 << 20, "agent": "Overcast/3"}
    machine.write(*[line("/e1.mp3", **part)] * 5, line("/e2.mp3", **part))  # type: ignore[arg-type]
    machine.run()
    found = machine.site()
    assert (found["downloads"], found["visitors"]) == (2, 0)
    assert found["tops"]["download"] == [["/e1.mp3", 1], ["/e2.mp3", 1]]


def test_where_someone_came_from_is_only_a_domain(machine: Machine) -> None:
    machine.write(
        line(ip="1.1.1.1", Referer="https://www.google.com/search?q=private"),
        line(ip="1.1.1.2", Referer="https://news.example.test/u/someone?x=1"),
        line(ip="1.1.1.3", Referer="https://www.blog.example.test/other/"),
        line(ip="1.1.1.4", Referer="https://[broken"),
    )
    machine.run()
    tops = machine.site()["tops"]
    assert tops["search"] == [["Google", 1]]
    assert tops["referrer"] == [["news.example.test", 1]]
    assert "private" not in machine.files()
    assert "someone" not in machine.files()


def test_it_reads_on_in_rolled_and_packed_files(machine: Machine) -> None:
    machine.write(line("/one/"))
    machine.run()
    machine.write(line("/two/"))
    name = "blog-2026-01-15T12-01-00.000-size.log"
    packed = machine.logs / f"{name}.gz"
    packed.write_bytes(gzip.compress(machine.log.read_bytes()))
    kept = machine.logs / "kept"  # so that the new file is not given the same inode
    machine.log.rename(kept)
    machine.write(line("/three/"))
    machine.run(NOON + 300)
    machine.run(NOON + 600)
    assert machine.site()["tops"]["page"] == [["/one/", 1], ["/three/", 1], ["/two/", 1]]


def test_a_file_that_is_still_being_packed_is_read_later(machine: Machine) -> None:
    whole = gzip.compress(b"".join(line(f"/{n}/") for n in range(300)))
    packed = machine.logs / "blog-2026-01-15T11-00-00.000.log.gz"
    packed.write_bytes(whole[: len(whole) // 2])
    assert machine.run() == 1
    assert machine.told() == {}
    packed.write_bytes(whole)
    assert machine.run(NOON + 300) == 0
    assert machine.site()["views"] == 300


def test_a_line_that_is_not_whole_yet_waits(machine: Machine) -> None:
    second = line("/two/")
    machine.write(line("/one/"), second[:50])
    machine.run()
    assert machine.site()["views"] == 1
    machine.write(second[50:])
    machine.run(NOON + 300)
    assert machine.site()["views"] == 2


def test_after_a_restart_the_totals_stay(machine: Machine) -> None:
    machine.write(line("/"))
    machine.run()
    (machine.memory / "today.json").unlink()
    machine.write(line("/"))
    machine.run(NOON + 300)
    assert (machine.site()["visitors"], machine.site()["views"]) == (2, 2)


def test_old_days_leave_the_machine(machine: Machine) -> None:
    machine.write(line("/"))
    machine.run()
    machine.run(NOON + 20 * DAY)
    assert machine.told() == {}


def test_the_settings_come_on_top_and_a_mistake_is_named(tmp_path: Path) -> None:
    rule = visits.rules(ROOT / "examples/mvd-agent-visits.toml")
    assert kind(line(host="app.example.test"), rule) is None
    assert kind(line("/preview/x"), rule) is None
    assert kind(line("/api/x"), rule) is None
    assert kind(line(agent="example-monitor/2"), rule) == "own"
    for wrong, where in (
        ('bots = ["("]', "bots"),
        ("other = 1", "other"),
        ('own_addresses = ["somewhere"]', "own_addresses"),
        ('[search]\nX = "("', "search.X"),
    ):
        path = tmp_path / "visits.toml"
        path.write_text(wrong)
        with pytest.raises(visits.ConfigError, match=where):
            visits.rules(path)


# -- countries -----------------------------------------------------------------------------------


def _text(value: str) -> bytes:
    return bytes([0x40 | len(value)]) + value.encode()


def _number(value: int) -> bytes:
    return bytes([0xC4]) + value.to_bytes(4, "big")


def database(net: str, code: str) -> bytes:
    """A database of 24 bits a record that knows one IPv4 network."""
    first, bits = net.split("/")
    path = [0] * 96 + [int(ip_address(first)) >> 31 - n & 1 for n in range(int(bits))]
    nodes = len(path)
    tree = b""
    for n, bit in enumerate(path):
        on = n + 1 if n + 1 < nodes else nodes + 16
        pair = (nodes, on) if bit else (on, nodes)
        tree += b"".join(part.to_bytes(3, "big") for part in pair)
    data = b"\xe1" + _text("country") + b"\xe1" + _text("iso_code") + _text(code)
    about = b"\xe3" + _text("node_count") + _number(nodes)
    about += _text("record_size") + _number(24) + _text("ip_version") + _number(6)
    return tree + bytes(16) + data + MARKER + about


def test_countries_come_from_the_file_on_the_machine(machine: Machine) -> None:
    machine.countries = Countries(database("1.1.1.0/24", "NL"))
    assert machine.countries.of(ip_address("1.1.1.200")) == "NL"
    assert machine.countries.of(ip_address("1.1.2.1")) is None
    assert machine.countries.of(ip_address("2001:db8::1")) is None
    machine.write(line("/"), line("/", ip=B))
    machine.run()
    assert machine.site()["tops"]["country"] == [["??", 1], ["NL", 1]]


def test_a_country_file_that_points_in_circles_ends() -> None:
    maps = b""
    for level in range(1, 8):  # every map: 28 times a pointer to the next one
        maps += b"\xfc" + (b"\x41a" + bytes([0x20 | 113 * level >> 8, 113 * level & 255])) * 28
    began = time.perf_counter()
    with pytest.raises(GeoError):
        Countries(MARKER + maps)
    assert time.perf_counter() - began < 1


def test_a_number_that_never_ends_is_refused() -> None:
    raw = database("1.1.1.0/24", "NL")
    at = raw.rindex(b"node_count") + len(b"node_count")
    with pytest.raises(GeoError):
        Countries(raw[:at] + b"\x68\x7f\xf0" + bytes(6) + raw[at + 5 :])


@pytest.mark.parametrize("raw", [b"", b"nonsense", MARKER, MARKER + b"\xe1\x41"])
def test_a_broken_country_file_is_refused(raw: bytes) -> None:
    with pytest.raises(GeoError):
        Countries(raw)


# -- telling MVD, and the units ------------------------------------------------------------------


def test_the_agent_tells_only_what_changed(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[Any] = []
    monkeypatch.setattr(cli, "call", lambda b, m, p, body, token: told.append(body))
    file, sent = machine.state / "visits.json", dict[str, str]()
    cli.send_visits("x", "t", file, sent)  # nothing there: a machine without sites
    machine.write(line("/"), line("/", at=NOON - DAY))
    machine.run()
    cli.send_visits("x", "t", file, sent)
    cli.send_visits("x", "t", file, sent)
    assert [body["day"] for body in told] == ["2026-01-14", "2026-01-15"]
    machine.write(line("/"))
    machine.run(NOON + 300)
    cli.send_visits("x", "t", file, sent)
    assert [body["day"] for body in told[2:]] == ["2026-01-15"]


def test_much_to_tell_goes_in_parts_that_mvd_takes(machine: Machine) -> None:
    names = [["é" * 118 + str(n % 10), n] for n in range(50)]
    sites = [{"site": f"s{n}", "tops": {"page": names, "download": names}} for n in range(5)]
    file = machine.state / "visits.json"
    file.write_text(json.dumps({"version": 1, "days": {"2026-01-15": sites}}))
    parts = [body for _, _, body in visits.for_mvd(file, {})]
    assert len(parts) > 1
    assert all(len(json.dumps(body)) < 256 * 1024 for body in parts)
    assert [s["site"] for body in parts for s in body["sites"]] == [f"s{n}" for n in range(5)]


def test_a_refusal_is_not_repeated_and_an_mvd_that_is_away_is_asked_again(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.write(line("/"))
    machine.run()
    file, sent, asked = machine.state / "visits.json", dict[str, str](), []

    def call(*_: Any, **__: Any) -> None:
        asked.append(1)
        raise AgentError("error.http", status=404, code="")

    monkeypatch.setattr(cli, "call", call)
    cli.send_visits("x", "t", file, sent)
    cli.send_visits("x", "t", file, sent)
    assert len(asked) == 1
    away = AgentError("error.http", status=503, code="")
    monkeypatch.setattr(cli, "call", lambda *a, **k: (_ for _ in ()).throw(away))
    sent.clear()
    if away.away:
        with pytest.raises(AgentError):
            cli.send_visits("x", "t", file, sent)
        assert sent == {}


def test_the_unit_keeps_the_logs_and_the_network_apart() -> None:
    unit = configparser.RawConfigParser(strict=False)
    unit.optionxform = str  # type: ignore[assignment,method-assign]
    unit.read(ROOT / "examples/systemd/mvd-agent-visits.service")
    service = unit["Service"]
    assert service["User"] == "mvd-agent-visits"
    assert service["PrivateNetwork"] == "yes"
    assert service["RestrictAddressFamilies"] == "none"
    assert service["MemorySwapMax"] == "0"
    assert "caddy" not in service["SupplementaryGroups"].split()
    mount = "run-mvd\\x2dagent\\x2dvisits.mount"
    assert unit["Unit"]["Requires"] == mount
    unit.read(ROOT / "examples/systemd" / mount)
    assert unit["Unit"]["PartOf"] == "mvd-agent-visits.timer"
    assert {"noswap", "mode=0700"} <= set(unit["Mount"]["Options"].split(","))


def test_the_built_in_lists_and_the_program_ship_with_the_agent() -> None:
    project = tomllib.loads((ROOT / "agent/pyproject.toml").read_text())
    assert project["project"]["scripts"]["mvd-agent-visits"] == "mvd_agent.visits:main"
    assert os.path.exists(visits.BUILT_IN)
