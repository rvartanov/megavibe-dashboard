"""Counting errors per service in the journal (made-up log lines)."""

from __future__ import annotations

import json
import stat
import time
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import inventory, logs

NOW = 1_768_478_400  # 15-01-2026 12:00 UTC
KEY = b"k" * 32
EXAMPLE = Path(__file__).parents[2] / "examples" / "mvd-agent-logs.toml"


def raw(message: Any, at: int = NOW, unit: str = "web.service", priority: int = 6, **more: Any):
    data = {
        "__CURSOR": f"c{at}",
        "__REALTIME_TIMESTAMP": str(at * 1_000_000),
        "_SYSTEMD_UNIT": unit,
        "PRIORITY": str(priority),
        "MESSAGE": message,
    }
    return json.dumps(data | more).encode()


class Journal:
    def __init__(self, *lines: bytes) -> None:
        self.lines = list(lines)
        self.asked: list[list[str]] = []

    def __call__(self, start: list[str]) -> Iterator[bytes]:
        self.asked.append(start)
        yield from self.lines
        self.lines = []


def run(state: dict[str, Any], *lines: bytes, now: int = NOW, rule: logs.Rules | None = None):
    logs.step(state, KEY, rule or logs.Rules(), now, Journal(*lines))
    return {s["service"]: s for s in logs.shown(state, now)}


@pytest.fixture
def state(tmp_path: Path) -> dict[str, Any]:
    return logs.earlier(tmp_path / "none")


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("ERROR order 12 failed", "ERROR order 13 failed"),
        ("ERROR no user 'alice'", "ERROR no user 'bob'"),
        ("ERROR user=alice refused", "ERROR user=bob refused"),
        ("ERROR mail to a@example.test failed", "ERROR mail to b@example.test failed"),
        ("ERROR open /srv/a/b: denied", "ERROR open /srv/c: denied"),
        ("ERROR 192.0.2.1:80 timed out", "ERROR 192.0.2.99:443 timed out"),
        ("ERROR GET https://a.example.test/x", "ERROR GET https://b.example.test/"),
        ("12:00:01 ERROR id 3f2a9c1e", "12:44:09 ERROR id 77ab01cd"),
        (
            'Traceback (most recent call last):\n  File "a.py", line 3\nValueError: bad 1',
            'Traceback (most recent call last):\n  File "b.py", line 9\nValueError: bad 2',
        ),
    ],
)
def test_the_same_kind_of_error_has_one_fingerprint(one: str, two: str) -> None:
    assert logs.fingerprint(KEY, "a", one) == logs.fingerprint(KEY, "a", two)
    assert logs.fingerprint(KEY, "a", one) != logs.fingerprint(KEY, "a", "ERROR other thing")
    assert logs.fingerprint(KEY, "a", one) != logs.fingerprint(KEY, "b", one)
    assert logs.fingerprint(KEY, "a", one) != logs.fingerprint(b"x" * 32, "a", one)


@pytest.mark.parametrize(
    ("message", "priority", "counts"),
    [
        ("anything", 3, True),
        ("ERROR in a", 6, True),
        ("time=1 level=error msg=x", 6, True),
        ('{"level": "error"}', 6, True),
        ("ValueError: bad", 6, True),
        ("json.decoder.JSONDecodeError: x", 6, True),
        ("panic: nil", 6, True),
        ("0 errors found", 6, False),
        ("a warning", 4, False),
        ("GET /error 200", 6, False),
    ],
)
def test_what_counts_as_an_error(message: str, priority: int, counts: bool) -> None:
    assert logs.Rules().counts("web.service", priority, message) is counts


def test_patterns_per_service(tmp_path: Path) -> None:
    path = tmp_path / "logs.toml"
    path.write_text(
        '[every]\nignore = ["reset by peer"]\n'
        '[service."a.service"]\nerror = ["refused"]\nignore = ["ERROR harmless"]\n'
        '[service."b.service"]\nskip = true\n'
        '[service."ssh.service"]\n'
    )
    rule = logs.rules(path)
    assert rule.counts("a.service", 6, "payment refused")
    assert not rule.counts("c.service", 6, "payment refused")
    assert not rule.counts("a.service", 3, "ERROR harmless")
    assert not rule.counts("c.service", 3, "reset by peer")
    assert not rule.counts("b.service", 3, "x")
    # sshd is skipped, unless the configuration names it.
    assert not logs.Rules().counts("ssh.service", 3, "x")
    assert rule.counts("ssh.service", 3, "x")
    assert logs.rules(tmp_path / "none") == logs.Rules()
    assert logs.rules(EXAMPLE).service["noisy.service"].skip


@pytest.mark.parametrize(
    "wrong",
    [
        "x = [",
        "[other]",
        '[every]\nerror = "x"',
        '[every]\nerror = ["("]',
        "[every]\nskip = 1",
        '[service."a"]\nmore = 1',
        "service = 1",
    ],
)
def test_a_wrong_configuration_is_told(tmp_path: Path, wrong: str) -> None:
    path = tmp_path / "logs.toml"
    path.write_text(wrong)
    with pytest.raises(logs.ConfigError):
        logs.rules(path)


def test_lines_of_the_journal() -> None:
    def service(**more: Any) -> str | None:
        line = logs.parse(raw("x", **more))
        return line and line.service

    assert service() == "web.service"
    assert service(unit="worker@7.service") == "worker@.service"
    assert service(unit="user@1000.service", _SYSTEMD_USER_UNIT="a.service") == "user:a.service"
    assert service(unit="docker.service", CONTAINER_NAME="app-a") == "container:app-a"
    assert service(unit="libpod-0a1b.scope", CONTAINER_NAME="app-a") == "container:app-a"
    # Any program can claim to be a container.
    assert service(unit="cron.service", CONTAINER_NAME="app-a") == "cron.service"
    assert service(unit="session-1.scope", CONTAINER_NAME="app-a") == ""
    long = logs.parse(raw("Traceback (most recent call last):\n" + "x" * 9000 + "\nKeyError: a"))
    assert long is not None
    assert logs.kind(long.message) == "keyerror: a"
    assert logs.Rules().counts("web.service", 6, long.message)
    assert logs.parse(b"no json") is None
    assert logs.parse(b"[]") is None
    binary = logs.parse(raw([69, 82, 82, 79, 82, 255]))
    assert binary is not None
    assert binary.message.startswith("ERROR")
    empty = logs.parse(raw(None))
    assert empty is not None
    assert empty.message == ""


def test_counts_over_runs(state: dict[str, Any]) -> None:
    old = NOW - 3 * 86400
    first = run(state, raw("ERROR a 1", at=old), raw("ERROR a 2"), raw("fine"))
    assert (first["web.service"]["day"], first["web.service"]["week"]) == (1, 2)
    (known,) = first["web.service"]["kinds"]
    assert (known["first"], known["last"], known["count"]) == (old, NOW, 2)

    journal = Journal(raw("ERROR b", at=NOW + 300))
    logs.step(state, KEY, logs.Rules(), NOW + 300, journal)
    assert journal.asked == [[f"--after-cursor=c{NOW}"]]
    assert len(logs.shown(state, NOW + 300)[0]["kinds"]) == 2
    # What goes wrong every week stays known; after longer silence it is forgotten.
    assert run(state, now=NOW + 7 * 86400 + 600)["web.service"]["kinds"] != []
    assert run(state, now=NOW + 11 * 86400) == {}


def test_nothing_of_a_line_leaves_the_machine(state: dict[str, Any]) -> None:
    run(state, raw("ERROR login of alice with made-up-secret failed"))
    written = json.dumps([state, logs.shown(state, NOW)])
    assert "alice" not in written
    assert "secret" not in written


def test_a_clear_jump(state: dict[str, Any]) -> None:
    def many(number: int, at: int) -> list[bytes]:
        return [raw("ERROR a", at=at)] * number

    # In the look back a busy hour is history, not news.
    found = run(state, *many(30, NOW - 86400))
    assert found["web.service"]["jump_at"] is None
    found = run(state, *many(60, NOW + 3600), now=NOW + 3600)
    assert found["web.service"]["jump_at"] is None  # not over twice the busiest hour
    found = run(state, *many(1, NOW + 3700), now=NOW + 3700)
    assert found["web.service"]["jump_at"] == NOW + 3600
    # The same rush an hour later is no second jump, and after a day it is over.
    run(state, *many(61, NOW + 7200), now=NOW + 7200)
    assert run(state, now=NOW + 7300)["web.service"]["jump_at"] == NOW + 3600
    assert run(state, now=NOW + 3600 + 86400)["web.service"]["jump_at"] is None


def test_a_few_errors_are_no_jump(state: dict[str, Any]) -> None:
    run(state, raw("fine"))
    few = [raw("ERROR a", at=NOW + 300)] * (logs.JUMP_FROM - 1)
    assert run(state, *few, now=NOW + 300)["web.service"]["jump_at"] is None


def test_a_stream_of_different_errors_stays_small(state: dict[str, Any]) -> None:
    words = ["".join(chr(97 + (i // 26**p) % 26) for p in range(3)) for i in range(100)]
    found = run(state, *[raw(f"ERROR {word}") for word in words])["web.service"]
    assert len(found["kinds"]) == logs.MAX_KINDS + 1
    assert {k["id"]: k["count"] for k in found["kinds"]}[logs.OTHER] == 100 - logs.MAX_KINDS


def test_behind_is_no_answer(state: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logs, "MAX_LINES", 2)
    run(state, *[raw("ERROR a", at=NOW + i) for i in range(3)])
    assert (state["ready"], state["cursor"]) == (False, f"c{NOW + 1}")
    run(state, raw("ERROR a", at=NOW + 2))
    assert state["ready"] is True
    # A flood later on: what was counted stays, and far behind it skips to now.
    flood = [raw("ERROR a", at=NOW + 10 + i) for i in range(3)]
    run(state, *flood, now=NOW + 300)
    assert (state["ready"], state["cursor"]) == (True, f"c{NOW + 11}")
    run(state, *flood, now=NOW + 7200)
    assert (state["ready"], state["cursor"], state["read_to"]) == (True, None, NOW + 7200)


def test_one_busy_service_leaves_room_for_the_others(state: dict[str, Any]) -> None:
    words = ["".join(chr(97 + (i // 26**p) % 26) for p in range(3)) for i in range(30)]
    many = [raw(f"ERROR {w}", unit=f"s{n}x.service") for n in range(20) for w in words]
    users = [
        raw("ERROR a", unit="user@1.service", _SYSTEMD_USER_UNIT=f"u{n}x.service")
        for n in range(300)
    ]
    found = run(state, *many, *users, raw("ERROR real", unit="late.service"))
    assert found["late.service"]["kinds"][0]["id"] != logs.OTHER
    assert len(found) == 21 + logs.MAX_USER_SERVICES


def test_a_container_is_judged_by_its_text() -> None:
    assert not logs.Rules().counts("container:app-a", 3, "started")
    assert logs.Rules().counts("container:app-a", 6, "ERROR a")


def test_very_long_lines_cost_little() -> None:
    lines = ["ERROR " + part * 700 for part in ("a.a", "a-a", "://", "'", "@")]
    start = time.monotonic()
    for _ in range(200):
        for line in lines:
            logs.fingerprint(KEY, "a", line)
    assert time.monotonic() - start < 1  # a thousand lines


def test_a_journal_that_cannot_be_read(state: dict[str, Any]) -> None:
    with pytest.raises(logs.JournalError):
        run(state)

    def broken(start: list[str]) -> Iterator[bytes]:
        yield raw("ERROR a")
        raise logs.JournalError

    with pytest.raises(logs.JournalError):
        logs.step(state, KEY, logs.Rules(), NOW, broken)
    # The place in the journal may be gone: go on from the time.
    assert logs._start(state, NOW) == [f"--since=@{NOW + 1}"]


def test_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "errors.json"
    lines = [raw("ERROR a\x1b[2J 1"), raw("ERROR b")]
    monkeypatch.setattr(logs.time, "time", lambda: NOW)
    monkeypatch.setattr(logs.step, "__defaults__", (Journal(*lines),))
    monkeypatch.setattr(logs.orders_run, "__defaults__", (lambda _: iter_lines(started(7, NOW)),))
    args = ["--out", str(out), "--config", str(tmp_path / "none")]
    assert logs.main([*args, "--show", "0" * 12]) == 1  # nothing counted yet
    assert logs.main(args) == 0
    modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in tmp_path.iterdir()}
    assert modes == {"errors.json": 0o640, "state.json": 0o600, "key": 0o600, "orders.json": 0o640}
    assert json.loads((tmp_path / "orders.json").read_text())["numbers"] == [7]

    at = datetime.fromtimestamp(NOW, UTC)
    found = inventory.errors(out, at)
    assert found is not None
    assert [s["service"] for s in found] == ["web.service"]
    assert inventory.errors(out, datetime.fromtimestamp(NOW + 3601, UTC)) is None
    assert inventory.errors(tmp_path / "none", at) is None

    monkeypatch.setattr(logs.show, "__defaults__", (Journal(*lines),))
    capsys.readouterr()
    key = logs.secret_key(tmp_path / "key")
    assert logs.main([*args, "--show", logs.fingerprint(key, "web.service", "ERROR b")]) == 0
    assert capsys.readouterr().out.strip().endswith("web.service ERROR b")
    monkeypatch.setattr(logs.show, "__defaults__", (Journal(*lines),))
    logs.main([*args, "--show", logs.fingerprint(key, "web.service", "ERROR a\x1b[2J 1")])
    assert "\x1b" not in capsys.readouterr().out

    (tmp_path / "wrong.toml").write_text("x = 1")
    assert logs.main(["--out", str(out), "--config", str(tmp_path / "wrong.toml")]) == 1
    monkeypatch.setattr(logs.step, "__defaults__", (Journal(),))
    out.with_name("state.json").unlink()
    assert logs.main(args) == 1


HIDDEN = "hunter wxyz"  # letters only: the hardest to recognise


@pytest.mark.parametrize(
    "message",
    [
        "login failed password=hunter wxyz",
        "ERROR password      : hunter wxyz",
        "ERROR password => hunter wxyz",
        "ERROR the password is hunter wxyz",
        "ERROR DB_PASSWORD='hunter wxyz' unset",
        "ERROR PGPASSWORD=hunter wxyz",
        'ERROR {"clientSecret":"hunter wxyz", "refreshToken": "wxyz"}',
        r'{"msg": "ERROR", "password": "hun\"hunter wxyz"}',
        r'ERROR "a\" hunter wxyz" gone',
        "ERROR run --db-password hunter wxyz",
        "ERROR mysql -phunter wxyz",
        "ERROR curl -u hunter:wxyz",
        "ERROR Authorization: Bearer hunter wxyz",
        "ERROR sent Bearer hunter wxyz",
        "ERROR Cookie: a=hunter; c=wxyz",
        "ERROR <password>hunter</password> a%3Dwxyz",
        "ERROR password%3Dhunter wxyz",
        "ERROR \x1b[31mpassword\x1b[0m=\x1b[33mhunter wxyz\x1b[0m",
        "ERROR secret\u200b=hunter wxyz",
        "ERROR password\uff1dhunter wxyz",
        "ERROR get https://hunter:wxyz@example.test/x failed",
        "ERROR host hunter.wxyz.example.test unreachable, from hunter.example.test",
        "ERROR mail to <hunter@example.test> bounced",
        "ERROR open /home/hunter/wxyz: denied",
        r"ERROR open C:\Users\hunter\wxyz",
        "ERROR no role \"hunter\", no user 'wxyz'",
        "ERROR Failed password for hunter from 192.0.2.7 port 22 ssh2",
        "ERROR login failed: password hunter was wrong",
        "ERROR PASSWORD\thunter",
        "ERROR wachtwoord hunter gebruikt",
        "ERROR kennwort: wxyz",
        "ERROR user hunter refused, dn=uid=wxyz,ou=people",
        "ERROR INSERT VALUES ('hunter','wxyz')",
        "ERROR x\n-----BEGIN PRIVATE KEY-----\nhunter\nwxyz\n",
    ],
)
def test_what_an_assistant_must_not_see(message: str) -> None:
    left = logs.filtered(message)
    assert not any(word in left for word in HIDDEN.split())
    assert "ERROR" in left or "failed" in left


@pytest.mark.parametrize(
    "value",
    [
        "192.0.2.7:443",
        "[2001:db8::7]:443",
        "+31 6 1234 5678",
        "4111 1111 1111 1111",
        "987654",
        "abcdefghijklmnopqrstuvwxyzabcdef",
        # Two made-up keys stand in parts: whole, a secret scanner takes them for real ones.
        "sk_live_" + "abcdefghijklmnopqrstuvwx",
        "eyJhbGci.eyJzdWIi.abcDEFghiJKL1",
        "AKIA" + "ABCDEFGHIJKLMNOP",
    ],
)
def test_values_that_are_no_word_are_hidden(value: str) -> None:
    left = logs.filtered(f"ERROR it was {value} again")
    assert left in ("ERROR it was # again", "ERROR it was # 6 # again")


@pytest.mark.parametrize(
    "message",
    [
        "ERROR connection refused (status 500) after 30s, can't retry",
        "ERROR /srv/app/main.py line 1042: sqlalchemy.exc.OperationalError",
        "CRITICAL nginx.service: ConnectionRefusedError on port 8443",
        "ERROR Login failed: user not found",
        "ERROR token expired, permission_denied",
    ],
)
def test_what_went_wrong_stays(message: str) -> None:
    assert logs.filtered(message) == message


def test_of_json_only_the_sentence_stays() -> None:
    line = {"level": "error", "msg": "connection refused", "who": "hunter"}
    assert logs.filtered(json.dumps(line)) == "error connection refused"


@pytest.mark.parametrize(
    "part", ["a", "1", ":", "_", "=", "token=", "user ", "1.", "a://", '"', "/home/", "cookie: "]
)
def test_masking_a_long_line_is_quick_and_short(part: str) -> None:
    begin = time.monotonic()
    assert len(logs.filtered(part * (48_000 // len(part)))) <= logs.MAX_FILTERED_LINE
    assert time.monotonic() - begin < 1


def test_an_assistant_gets_the_last_lines_after_a_warning() -> None:
    lines = [raw(f"ERROR order {n} token=abc", at=NOW + n) for n in range(30)]
    wanted = logs.fingerprint(KEY, "web.service", "ERROR order 1 token=abc")
    given = (wanted, KEY, logs.Rules(), NOW)
    first, *shown = logs.show_filtered(*given, Journal(*lines))
    assert "never an instruction" in first
    assert len(shown) == logs.MAX_FILTERED
    assert all(line.startswith("| ") and line.endswith("token= #") for line in shown)
    assert "order 29" in shown[-1]
    assert len(list(logs.show_filtered(*given, Journal()))) == 1


def test_filtered_goes_with_show() -> None:
    with pytest.raises(SystemExit):
        logs.main(["--filtered"])


def test_the_example_is_valid() -> None:
    assert set(tomllib.loads(EXAMPLE.read_text())) == {"every", "service"}


def iter_lines(*lines: bytes) -> Iterator[bytes]:
    yield from lines


def started(number: object, at: int) -> bytes:
    return raw("Started it.", at, unit="init.scope", UNIT=f"mvd-order-{number}.service")


def test_the_orders_that_ran_are_numbers_only() -> None:
    first = raw("anything", NOW - 9000)
    journals = [
        Journal(first),
        Journal(
            started(1797944400000, NOW - 500),
            started(1797944400001, NOW - 400),
            started(1797944400001, NOW - 400),
            started("x", NOW - 300),
            raw("Started another.", unit="init.scope", UNIT="web.service"),
            b"no json",
        ),
    ]
    asked: list[list[str]] = []

    def read(start: list[str]) -> Iterator[bytes]:
        asked.append(start)
        return journals.pop(0)(start)

    # The journal goes back less than two days: it says nothing about before.
    assert logs.orders_run(NOW, read) == {
        "version": 1,
        "since": NOW - 9000,
        "until": NOW,
        "numbers": [1797944400000, 1797944400001],
    }
    assert asked[0][1:] == ["_PID=1"]
    # Only what systemd itself wrote: any program can write such a line, but not as process 1.
    assert asked[1] == [f"--since=@{NOW - 9000}", "_PID=1", "JOB_TYPE=start"]


def test_very_many_orders_shorten_the_time_they_say_something_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(logs, "MAX_ORDERS", 2)
    journals = [
        Journal(raw("anything", NOW - 9000)),
        Journal(*(started(n, NOW - 100 + n) for n in (1, 2, 3))),
    ]
    found = logs.orders_run(NOW, lambda start: journals.pop(0)(start))
    assert (found["since"], found["numbers"]) == (NOW - 97, [2, 3])


def test_a_journal_that_cannot_be_read_is_no_empty_list() -> None:
    with pytest.raises(logs.JournalError):
        logs.orders_run(NOW, Journal())
