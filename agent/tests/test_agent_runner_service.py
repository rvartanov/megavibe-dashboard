"""The runner as a program: what it starts, stops, keeps and answers (ADR 0016 step 2b), and the
courier between it and MVD. ``systemd-run`` and ``systemctl`` are small stand-ins."""

from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import json
import os
import pwd
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from listening import answering
from mvd_agent import client, courier
from mvd_agent.client import AgentError
from mvd_agent.runner import Refused, actions, policy, service, work
from mvd_agent.runner.gate import Command
from mvd_agent.runner.service import Runner
from mvd_agent.runner.work import Work

from .test_agent_runner import Machine

ME = getpass.getuser()
# Runs what comes after "--" and keeps its process id under the unit's name.
RUN = """#!/bin/sh
for a in "$@"; do case "$a" in --unit=*) unit="${a#--unit=}";; esac; done
printf '%s\\n' "$@" > "{base}/$unit.args"
while [ "$1" != "--" ]; do shift; done
shift
echo $$ > "{base}/$unit.pid"
exec "$@"
"""
STOP = """#!/bin/sh
for unit; do :; done
echo "$unit" >> "{base}/stopped-units"
[ -f "{base}/$unit.pid" ] && kill "$(cat "{base}/$unit.pid")"
exit 0
"""


def tool(path: Path, body: str) -> str:
    path.write_text(body.replace("{base}", str(path.parent)))
    path.chmod(0o755)
    return str(path)


class Place:
    def __init__(self, base: Path) -> None:
        self.tools = base / "tools"
        self.tools.mkdir()
        self.state = base / "state"
        self.state.mkdir(mode=0o700, exist_ok=True)
        self.run = tool(self.tools / "systemd-run", RUN)
        self.stop = tool(self.tools / "systemctl", STOP)
        self.work = self.again()

    def again(self) -> Work:
        made = Work(self.state, systemd_run=self.run, systemctl=self.stop)
        made.begin()
        return made


@pytest.fixture(autouse=True)
def _no_real_systemctl(monkeypatch: pytest.MonkeyPatch) -> None:
    """``mvd-agent-runner stop`` asks systemd itself: never that of the machine of the tests."""
    monkeypatch.setattr(work, "SYSTEMCTL", "/bin/true")


def full_disk(_: object) -> None:
    raise OSError("no space")


def command(number: int, *argv: str, seconds: int = 20, account: str = ME) -> Command:
    return Command(number, "director", "test", argv, account, seconds)


def entry(uid: int, home: str = "/srv/made-up") -> pwd.struct_passwd:
    return pwd.struct_passwd(("made-up", "x", uid, uid, "", home, "/bin/sh"))


def result(place: Work, wait: float = 10) -> dict[str, Any]:
    (found,) = place.results(wait)
    place.delivered(found["number"])
    return found


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(tmp_path)


# -- running ----------------------------------------------------------------------------------


def test_a_command_runs_and_its_result_waits_until_it_is_delivered(place: Place) -> None:
    place.work.start(command(7, "/bin/sh", "-c", "echo out; echo err >&2; exit 3"))
    (first,) = place.work.results(10)
    assert place.work.results() == [first]  # until MVD has it
    assert (first["status"], first["exit_code"], first["truncated"]) == ("done", 3, False)
    assert base64.b64decode(first["output"]) == b"out\nerr\n"
    assert first["output_digest"] == hashlib.sha256(b"out\nerr\n").hexdigest()
    place.work.delivered(7)
    assert place.work.results() == []
    kept = place.state / "output" / "7"
    assert kept.read_bytes() == b"out\nerr\n"
    assert kept.stat().st_mode & 0o777 == 0o600


def test_nothing_in_a_command_is_expanded_and_the_unit_has_its_limits(place: Place) -> None:
    text = "$HOME ${PATH} %n; id"
    place.work.start(command(8, "/bin/echo", text))
    assert base64.b64decode(result(place.work)["output"]).decode() == text + "\n"
    argv = place.work.argv(command(8, "/bin/echo", text, account="mvd-r-director"), entry(990))
    assert argv[argv.index("--") + 1 :] == ["/bin/echo", text]
    for wanted in (
        "--expand-environment=no",
        "--uid=mvd-r-director",
        "--unit=mvd-order-8.service",
        "--property=NoNewPrivileges=yes",
        "--property=RuntimeMaxSec=50",
    ):
        assert wanted in argv
    assert "--property=NoNewPrivileges=yes" not in place.work.argv(command(8, "/bin/id"), entry(0))


def test_a_command_over_its_time_is_stopped(place: Place) -> None:
    place.work.start(command(9, "/bin/sleep", "30", seconds=1))
    found = result(place.work)
    assert (found["status"], found["exit_code"]) == ("timeout", None)
    assert "mvd-order-9.service" in (place.tools / "stopped-units").read_text()


def test_a_stop_reaches_the_named_commands_only(place: Place) -> None:
    place.work.start(command(10, "/bin/sleep", "30"))
    place.work.start(command(11, "/bin/sleep", "1"))
    place.work.stop([10])
    ended = {r["number"]: r["status"] for r in (result(place.work), result(place.work))}
    assert ended == {10: "stopped", 11: "done"}


def test_what_outlives_the_command_does_not_hold_the_result(place: Place) -> None:
    """A process outside the unit that keeps the output open."""
    place.work.start(command(12, "/bin/sh", "-c", "echo hi; sleep 20 & exit 0"))
    began = time.monotonic()
    assert result(place.work)["status"] == "done"
    assert time.monotonic() - began < 8


def test_a_talkative_survivor_does_not_hold_the_result(place: Place) -> None:
    talk = "(for i in $(seq 200); do echo x; sleep 0.05; done) & exit 0"
    place.work.start(command(18, "/bin/sh", "-c", talk, seconds=1))
    began = time.monotonic()
    found = result(place.work)
    assert (found["status"], found["exit_code"]) == ("done", 0)
    assert time.monotonic() - began < 6


def test_a_unit_that_does_not_stop_gives_its_place_back(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "GIVE_UP", 0.5)
    tool(place.tools / "systemctl", "#!/bin/sh\nexit 1\n")
    place.work.start(command(19, "/bin/sleep", "30", seconds=1))
    found = result(place.work)
    assert (found["status"], found["code"]) == ("timeout", "still_running")
    assert not place.work.full()


def test_all_output_together_has_a_limit(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("1", "2", "3"):
        path = place.state / "output" / name
        path.write_bytes(b"x" * 100)
        os.utime(path, (time.time() - 100 + int(name),) * 2)
    # MVD has yet to get the oldest: it stays, and the next one goes.
    record = place.state / "records" / "1.json"
    record.write_text(json.dumps({"number": 1, "status": "done", "output_size": 100}))
    monkeypatch.setattr(work, "KEEP_TOTAL", 250)
    place.work.forget()
    assert sorted(p.name for p in (place.state / "output").iterdir()) == ["1", "3"]


def test_long_output_is_counted_whole_and_sent_from_the_end(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "SEND_OUTPUT", 10)
    place.work.start(command(13, "/bin/sh", "-c", "printf %0100d 7"))
    found = result(place.work)
    assert base64.b64decode(found["output"]) == b"0000000007"
    assert (found["truncated"], found["output_size"]) == (True, 100)
    monkeypatch.setattr(work, "KEEP_OUTPUT", 20)
    place.work.start(command(14, "/bin/sh", "-c", "printf %0100d 7"))
    assert result(place.work)["output_size"] == 100
    assert (place.state / "output" / "14").stat().st_size == 20


def test_a_restart_stops_and_reports_what_ran(place: Place) -> None:
    record = place.state / "records" / "15.json"
    record.write_text(json.dumps({"number": 15, "status": "running", "at": 1}))
    (place.state / "output" / "15").write_bytes(b"half")
    found = result(place.again())
    assert (found["status"], found["code"]) == ("failed", "runner_restarted")
    assert (found["output_size"], found["truncated"]) == (4, False)
    assert "mvd-order-15.service" in (place.tools / "stopped-units").read_text()


def test_a_result_the_disk_does_not_take_is_kept_and_written_later(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = place.state / "records" / "15.json"
    place.work.start(command(15, "/bin/sleep", "1"))
    with monkeypatch.context() as patched:
        patched.setattr(place.work, "_write", full_disk)
        (found,) = place.work.results(10)
        assert (found["status"], found["exit_code"]) == ("done", 0)
        place.work.save()
        assert json.loads(path.read_text())["status"] == "running"
    place.work.save()
    assert result(place.again())["status"] == "done"  # also after a restart
    place.work.delivered(15)
    place.work.save()
    assert not path.exists()


def test_a_start_with_a_full_disk_still_tells_what_ran(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in (15, 16):
        record = place.state / "records" / f"{number}.json"
        record.write_text(json.dumps({"number": number, "status": "running", "at": 1}))
    with monkeypatch.context() as patched:
        patched.setattr(Work, "_write", lambda self, record: full_disk(record))
        again = place.again()
        assert [result(again)["code"] for _ in range(2)] == ["runner_restarted"] * 2
    stopped = (place.tools / "stopped-units").read_text().split()
    assert stopped == ["mvd-order-15.service", "mvd-order-16.service"]


def test_a_command_of_before_that_does_not_stop_is_told_as_such(place: Place) -> None:
    tool(place.tools / "systemctl", "#!/bin/sh\nexit 1\n")
    record = place.state / "records" / "15.json"
    record.write_text(json.dumps({"number": 15, "status": "running", "at": 1}))
    assert result(place.again())["code"] == "still_running"


def test_without_a_thread_the_place_comes_free(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_more(_: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(work, "MAX_AT_ONCE", 1)
    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", no_more)
        with pytest.raises(Refused, match="runner_failed"):
            place.work.start(command(18, "/bin/true"))
    assert not place.work.full()


def test_a_failure_while_it_runs_stops_the_command(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise OSError("read failed")

    monkeypatch.setattr(work._Output, "add", broken)
    began = time.monotonic()
    place.work.start(command(18, "/bin/sh", "-c", "echo hi; exec sleep 30"))
    assert result(place.work)["code"] == "runner_failed"
    assert time.monotonic() - began < 8
    assert "mvd-order-18.service" in (place.tools / "stopped-units").read_text()


def test_what_cannot_start_is_refused_or_told(place: Place) -> None:
    with pytest.raises(Refused, match="account_unknown"):
        place.work.start(command(16, "/bin/true", account="mvd-r-nobody-here"))
    assert place.work.results() == []
    os.unlink(place.run)
    place.work.start(command(17, "/bin/true"))
    assert (result(place.work)["status"], place.work.results()) == ("failed", [])


def test_no_more_than_a_few_at_once(place: Place) -> None:
    for number in range(policy.MAX_AT_ONCE):
        place.work.start(command(20 + number, "/bin/sleep", "30"))
    assert place.work.full()
    place.work.stop()
    for _ in range(policy.MAX_AT_ONCE):
        assert result(place.work)["status"] == "stopped"
    assert not place.work.full()


def test_old_output_goes(place: Place) -> None:
    old, new = (place.state / "output" / name for name in ("1", "2"))
    for path in (old, new):
        path.write_text("x")
    long_ago = time.time() - work.KEEP_SECONDS - 60
    os.utime(old, (long_ago, long_ago))
    place.work.forget()
    assert [old.exists(), new.exists()] == [False, True]


# -- the socket -------------------------------------------------------------------------------


@pytest.fixture
def running(tmp_path: Path) -> Iterator[tuple[Machine, Place, Path]]:
    mask = os.umask(0o022)
    machine, place = Machine(tmp_path), Place(tmp_path)
    tool(machine.program, '#!/bin/sh\necho "$@"\n')
    machine.write("actions.d/restart.toml", machine.restart().replace('"root"', f'"{ME}"'))
    path = tmp_path / "s"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen()
    runner = Runner(machine.gate, place.work, place.state)
    users = frozenset({os.getuid()})
    with answering(listener, lambda: service.serve(listener, runner, users)):
        yield machine, place, path
    os.umask(mask)


def signed(machine: Machine, /, **changes: Any) -> dict[str, Any]:
    return dict(json.loads(machine.sign(json.dumps(machine.order(**changes)).encode())))


def test_no_server_outlives_its_test(tmp_path: Path) -> None:
    """One that does can take a connection of the next test, whose socket gets the same number."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(tmp_path / "s"))
    listener.listen()
    place = Place(tmp_path)
    runner = Runner(Machine(tmp_path / "machine").gate, place.work, place.state)
    users = frozenset({os.getuid()})
    with answering(listener, lambda: service.serve(listener, runner, users)) as server:
        assert courier.ask(tmp_path / "s", {"do": "full"}) == {"full": False}
    assert not server.is_alive()


def test_an_order_over_the_socket(running: tuple[Machine, Place, Path]) -> None:
    machine, _, path = running
    message = signed(machine)
    assert courier.ask(path, {"do": "order", "message": message}) == {"taken": machine.number}
    (found,) = courier.ask(path, {"do": "results", "wait": 10})["results"]
    assert base64.b64decode(found["output"]) == b"restart web-app.service --lines 20\n"
    assert courier.ask(path, {"do": "delivered", "number": found["number"]}) == {}
    again = courier.ask(path, {"do": "order", "message": message})
    assert again == {"refused": "order_repeated"}


def signed_again(machine: Machine) -> dict[str, Any]:
    return signed(machine, number=machine.number)


@pytest.mark.parametrize(
    ("question", "refused"),
    [
        ({"do": "dance"}, "question_unknown"),
        ({"do": "order"}, "order_malformed"),
        ({"do": "order", "message": {"payload": "e30", "signature": "AA"}}, "signature_invalid"),
        ({"do": "stop", "numbers": 1}, "question_malformed"),
        ({"do": "results", "wait": "long"}, "question_malformed"),
        ({"do": "results", "wait": -(10**400)}, "question_malformed"),
        ({"do": "delivered", "number": "../x"}, "question_malformed"),
    ],
)
def test_a_wrong_question(
    running: tuple[Machine, Place, Path], question: dict[str, Any], refused: str
) -> None:
    assert courier.ask(running[2], question) == {"refused": refused}


def test_another_user_gets_no_answer(running: tuple[Machine, Place, Path]) -> None:
    machine, place, _ = running
    here, there = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    runner = Runner(machine.gate, place.work, place.state)
    there.sendall(b'{"do": "describe"}\n')
    service.talk(here, runner, frozenset({os.getuid() + 1}))
    there.settimeout(2)
    with there, contextlib.suppress(ConnectionResetError):
        assert there.recv(100) == b""


def test_a_stop_on_the_machine_itself(running: tuple[Machine, Place, Path]) -> None:
    machine, place, path = running
    service.main(["--state", str(place.state), "stop"])
    assert courier.ask(path, {"do": "order", "message": signed(machine)}) == {
        "refused": "stopped_here"
    }
    service.main(["--state", str(place.state), "start-again"])
    assert "taken" in courier.ask(path, {"do": "order", "message": signed(machine)})


def test_a_stop_on_the_machine_ends_the_commands_itself(
    place: Place, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner may be gone, so systemd is asked, and what it says is told."""
    monkeypatch.setattr(work, "SYSTEMCTL", place.stop)
    stop = ["--state", str(place.state), "stop"]
    assert service.main(stop) == 0
    # Twice: once more when nothing can start any more.
    assert (place.tools / "stopped-units").read_text() == "mvd-orders.slice\n" * 2
    tool(place.tools / "systemctl", "#!/bin/sh\nexit 1\n")
    capsys.readouterr()
    assert service.main(stop) == 1
    told = capsys.readouterr()
    assert (told.out, "mvd-orders.slice" in told.err) == ("", True)


# As systemd-run and systemctl do it: a unit that was asked to stop counts as a success, and a
# unit that is not there yet is no failure.
RUN_CLEAN = """#!/bin/sh
for a in "$@"; do case "$a" in --unit=*) unit="${a#--unit=}";; esac; done
sleep "$(cat "{base}/slow" 2>/dev/null || echo 0)"
while [ "$1" != "--" ]; do shift; done
shift
"$@" &
echo $! > "{base}/pid.tmp"; mv "{base}/pid.tmp" "{base}/pid"
wait
exit 0
"""
STOP_CLEAN = """#!/bin/sh
echo asked >> "{base}/asked"
[ -f "{base}/pid" ] || exit 5
kill "$(cat "{base}/pid")" 2>/dev/null
exit 0
"""


def until(true: Callable[[], object], seconds: float = 10) -> None:
    ends = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < ends
        time.sleep(0.02)


@pytest.fixture
def clean(place: Place, monkeypatch: pytest.MonkeyPatch) -> Place:
    tool(place.tools / "systemd-run", RUN_CLEAN)
    monkeypatch.setattr(work, "SYSTEMCTL", tool(place.tools / "systemctl", STOP_CLEAN))
    return place


def test_a_stop_that_cannot_be_written_still_ends_the_commands(
    clean: Place, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean.work.start(command(15, "/bin/sleep", "30"))
    until((clean.tools / "pid").exists)
    monkeypatch.setattr(Path, "touch", lambda *_, **__: full_disk(None))
    assert service.main(["--state", str(clean.state), "stop"]) == 1
    told = capsys.readouterr()
    assert told.out == ""
    assert told.err.splitlines() == [
        service.text("runner.stop.open", kind="OSError"),
        service.text("runner.stop.ended"),
    ]
    found = result(clean.work)
    assert (found["status"], found["exit_code"]) == ("stopped", None)
    # As it says: new ones are still taken.
    clean.work.start(command(16, "/bin/true"))
    assert result(clean.work)["status"] == "done"


def test_a_stop_of_a_stopped_machine_on_a_read_only_disk_says_that_it_is_stopped(
    clean: Place, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert service.main(["--state", str(clean.state), "stop"]) == 0
    monkeypatch.setattr(Path, "touch", lambda *_, **__: full_disk(None))
    assert service.main(["--state", str(clean.state), "stop"]) == 0
    assert capsys.readouterr().out.splitlines() == [service.text("runner.stop.done")] * 2


def test_a_stop_waits_for_a_command_that_is_being_started(clean: Place) -> None:
    """systemd-run was called, and systemd does not have the unit yet."""
    (clean.tools / "slow").write_text("1")
    mark = clean.tools / "ran-to-its-end"
    clean.work.start(command(15, "/bin/sh", "-c", f"sleep 2; touch {mark}"))
    until(lambda: (clean.state / "output" / "15").exists())
    assert service.main(["--state", str(clean.state), "stop"]) == 0
    assert (clean.tools / "pid").exists()  # it did start, and the stop waited for its end
    assert result(clean.work, 1)["status"] == "stopped"
    time.sleep(2)
    assert not mark.exists()


def test_a_stop_before_a_command_starts_keeps_it_from_starting(
    clean: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    at, on = threading.Event(), threading.Event()
    follow = clean.work._follow

    def slow(*given: Any) -> None:
        at.set()
        on.wait(10)
        follow(*given)

    monkeypatch.setattr(clean.work, "_follow", slow)
    clean.work.start(command(15, "/bin/true"))
    assert at.wait(5)
    assert service.main(["--state", str(clean.state), "stop"]) == 0
    on.set()
    found = result(clean.work)
    assert (found["status"], found["code"]) == ("refused", "stopped_here")
    assert not (clean.tools / "pid").exists()


def test_a_stop_gives_up_in_time_and_says_so(
    clean: Place, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(work, "STOP_ALL", 0.5)
    (clean.tools / "slow").write_text("2")
    clean.work.start(command(15, "/bin/true"))
    until(lambda: (clean.state / "output" / "15").exists())
    assert service.main(["--state", str(clean.state), "stop"]) == 1
    assert service.text("runner.stop.left") in capsys.readouterr().err
    assert result(clean.work)["status"] == "stopped"


@pytest.mark.parametrize("name", ["records", "output"])
def test_a_stop_locks_no_folder_of_someone_else(clean: Place, tmp_path: Path, name: str) -> None:
    folder = clean.state / name
    folder.rmdir()
    (tmp_path / "elsewhere").mkdir(mode=0o700)
    folder.symlink_to(tmp_path / "elsewhere")
    assert service.main(["--state", str(clean.state), "stop"]) == 1
    assert (clean.tools / "asked").exists()  # systemd is asked all the same
    folder.unlink()
    folder.mkdir()
    folder.chmod(0o777)
    assert service.main(["--state", str(clean.state), "stop"]) == 1


@pytest.mark.parametrize("saved", [False, True])
def test_a_disk_that_became_read_only_holds_up_no_later_result(
    place: Place, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    def start() -> None:
        for number in (15, 16):
            place.work.start(command(number, "/bin/sleep", "0.5"))

    def ended() -> None:
        until(lambda: not place.work._running)

    start()
    if saved:
        ended()
    with monkeypatch.context() as patched:
        patched.setattr(place.work, "_write", full_disk)
        patched.setattr(Path, "unlink", lambda *_, **__: full_disk(None))
        ended()
        assert [result(place.work)["number"] for _ in range(2)] == [15, 16]
        place.work.save()
        assert place.work.results() == []
    place.work.save()
    assert list((place.state / "records").iterdir()) == []


def test_a_command_that_systemd_stopped_is_not_told_as_done(place: Place) -> None:
    """systemd calls the end of a unit that was asked to stop a success."""
    place.work.start(command(15, "/bin/sleep", "1"))
    until((place.state / "output" / "15").exists)  # it is past its look at the stop
    (place.state / service.STOPPED).touch()
    found = result(place.work)
    assert (found["status"], found["exit_code"]) == ("stopped", None)


def test_the_commands_end_with_the_service() -> None:
    unit = Path(__file__).parents[2] / "examples/systemd/mvd-agent-runner.service"
    line = f"ExecStopPost=-/usr/bin/systemctl stop {work.SLICE}"
    assert line in unit.read_text(encoding="utf-8").splitlines()


def test_an_order_that_comes_again_is_known_also_when_nothing_is_taken(
    running: tuple[Machine, Place, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any other refusal would become its result in MVD, while it runs or has one."""
    machine, place, path = running
    tool(machine.program, "#!/bin/sh\nsleep 1\n")
    assert "taken" in courier.ask(path, {"do": "order", "message": signed(machine)})
    again = {"do": "order", "message": signed_again(machine)}
    monkeypatch.setattr(work, "MAX_AT_ONCE", 1)
    assert courier.ask(path, again) == {"refused": "order_repeated"}
    new = {"do": "order", "message": signed(machine)}
    assert courier.ask(path, new) == {"refused": "busy"}
    assert place.work.results(10)  # done, and MVD does not have it yet
    (place.state / service.STOPPED).touch()
    assert courier.ask(path, again) == {"refused": "order_repeated"}
    assert courier.ask(path, new) == {"refused": "stopped_here"}
    # Only an order that MVD signed for this machine says which number it is.
    forged = {**again["message"], "signature": "AA"}
    asked = {"do": "order", "message": forged}
    assert courier.ask(path, asked) == {"refused": "signature_invalid"}
    machine.number -= 1
    other = signed(machine, machine="server-b")
    assert courier.ask(path, {"do": "order", "message": other}) == {"refused": "other_machine"}


def test_what_it_tells_about_the_machine(running: tuple[Machine, Place, Path]) -> None:
    machine, _, path = running
    machine.write("actions.d/broken.toml", "right = 1\n")
    told = courier.ask(path, {"do": "describe"})
    assert told["policy"] == machine.digest("policy.toml")
    assert told["roles"]["director"] == {"allow": ["actions", "sudo"], "max_minutes": 60}
    assert told["actions"] == [
        {
            "name": "restart",
            "digest": machine.digest("actions.d/restart.toml"),
            "right": "actions",
            "seconds": 60,
            "parameters": {
                "service": {"values": ["web-app.service", "worker.service"]},
                "lines": {"characters": " 0123456789", "max_length": 4},
            },
        }
    ]
    assert "account" not in json.dumps(told)


def test_the_commands_for_an_operator(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "own"
    assert service.main(["--state", str(state), "init"]) == 0
    assert (state / "last-number").read_text() == "0\n"
    assert service.main(["--state", str(state), "init"]) == 1  # never starts the numbers again
    assert service.main(["--folder", str(tmp_path), "check"]) == 1
    assert "policy.toml" in capsys.readouterr().out
    assert service.main(["serve", "--machine", "server-a"]) == 1  # only through its socket


def test_a_list_of_values_has_an_end() -> None:
    with pytest.raises(ValueError, match="parameter"):
        actions._parameter("service", {"values": [f"v{n}" for n in range(201)]})


# -- the courier ------------------------------------------------------------------------------


class Mvd:
    """Records what the courier sends and answers from a list."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.claims: list[dict[str, Any]] = []
        self.fails: dict[str, AgentError] = {}
        self.token = tmp_path / "token"
        self.token.write_text("mvd_test\n")
        self.token.chmod(0o600)
        monkeypatch.setattr(courier, "call", self.call)

    def call(self, base: str, method: str, path: str, body: Any, token: str) -> Any:
        name = path.removeprefix("/api/system/agent/")
        self.sent.append((name, body))
        if name in self.fails:
            raise self.fails[name]
        if name.startswith("orders/claim"):
            return self.claims.pop(0) if self.claims else {"order": None, "stop": []}
        return {}


@pytest.fixture
def mvd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mvd:
    return Mvd(monkeypatch, tmp_path)


def test_the_courier_brings_an_order_and_its_result(
    running: tuple[Machine, Place, Path], mvd: Mvd
) -> None:
    machine, _, path = running
    carrying = courier.Courier("https://mvd.example.test", mvd.token, path)
    mvd.claims = [{"order": signed(machine), "stop": []}]
    carrying.fetch()
    number = machine.number
    assert [name for name, _ in mvd.sent] == ["access", "orders/claim", f"orders/{number}/taken"]
    # ``taken`` did not reach MVD: the same order comes again and does not run again.
    mvd.claims = [{"order": signed_again(machine), "stop": []}]
    carrying.fetch()
    again = {"status": "refused", "code": "order_repeated"}
    assert mvd.sent[-1] == (f"orders/{number}/result", again)
    mvd.sent.clear()
    carrying.deliver()
    ((name, body),) = mvd.sent
    assert name == f"orders/{number}/result"
    assert (body["status"], body["exit_code"]) == ("done", 0)
    assert "number" not in body
    assert courier.ask(path, {"do": "results"}) == {"results": []}
    mvd.sent.clear()
    carrying.fetch()
    assert [name for name, _ in mvd.sent] == ["orders/claim"]  # the policy is known


def test_a_refusal_goes_back_with_its_reason(
    running: tuple[Machine, Place, Path], mvd: Mvd
) -> None:
    machine, _, path = running
    mvd.claims = [{"order": signed(machine, machine="server-b"), "stop": []}]
    courier.Courier("https://mvd.example.test", mvd.token, path).fetch()
    refused = {"status": "refused", "code": "other_machine"}
    assert mvd.sent[-1] == (f"orders/{machine.number}/result", refused)


def test_a_refusal_after_the_number_was_used_waits_as_a_result(
    running: tuple[Machine, Place, Path],
) -> None:
    machine, _, path = running
    asked = {"do": "order", "message": signed(machine, policy="0" * 64)}
    assert courier.ask(path, asked) == {"taken": machine.number}
    (found,) = courier.ask(path, {"do": "results", "wait": 5})["results"]
    assert (found["status"], found["code"]) == ("refused", "policy_changed")


def test_a_refusal_that_cannot_be_kept_is_answered_at_once(
    running: tuple[Machine, Place, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    machine, place, path = running

    monkeypatch.setattr(place.work, "_write", full_disk)
    asked = {"do": "order", "message": signed(machine)}
    assert courier.ask(path, asked) == {"refused": "record_failed"}
    asked = {"do": "order", "message": signed(machine, policy="0" * 64)}
    assert courier.ask(path, asked) == {"refused": "policy_changed"}


def test_a_full_machine_fetches_no_order_but_hears_a_stop(
    running: tuple[Machine, Place, Path], mvd: Mvd
) -> None:
    _, place, path = running
    for number in range(policy.MAX_AT_ONCE):
        place.work.start(command(20 + number, "/bin/sleep", "30"))
    mvd.claims = [{"order": None, "stop": [20]}]
    courier.Courier("https://mvd.example.test", mvd.token, path).fetch()
    assert mvd.sent[-1][0].startswith("orders/claim?full=true&")
    assert result(place.work)["number"] == 20
    place.work.stop()


def test_a_result_stays_until_mvd_takes_it(running: tuple[Machine, Place, Path], mvd: Mvd) -> None:
    machine, _, path = running
    carrying = courier.Courier("https://mvd.example.test", mvd.token, path)
    courier.ask(path, {"do": "order", "message": signed(machine)})
    name = f"orders/{machine.number}/result"
    mvd.fails[name] = AgentError("error.unreachable", kind="OSError")
    with pytest.raises(AgentError):
        carrying.deliver()
    assert len(courier.ask(path, {"do": "results"})["results"]) == 1
    mvd.fails[name] = AgentError("error.http", status=409, code="order_result_invalid")
    carrying.deliver()  # MVD does not know the order: not again and again
    assert courier.ask(path, {"do": "results"}) == {"results": []}


def test_no_order_is_fetched_without_a_runner(mvd: Mvd, tmp_path: Path) -> None:
    carrying = courier.Courier("https://mvd.example.test", mvd.token, tmp_path / "none")
    with pytest.raises(courier.RunnerAway):
        carrying.fetch()
    assert mvd.sent == []


def test_any_failure_keeps_the_loop_going() -> None:
    steps = iter([RuntimeError("odd"), KeyboardInterrupt()])

    def step() -> None:
        raise next(steps)

    with pytest.raises(KeyboardInterrupt):
        courier._forever(step, lambda _: None)


def test_an_answer_that_is_not_http_is_a_failed_connection() -> None:
    listener = socket.create_server(("127.0.0.1", 0))

    def garbage() -> None:
        connection, _ = listener.accept()
        with connection:
            connection.recv(4096)
            connection.sendall(b"garbage\r\n\r\n")

    threading.Thread(target=garbage, daemon=True).start()
    with listener, pytest.raises(AgentError) as failed:
        client.call(f"http://127.0.0.1:{listener.getsockname()[1]}", "POST", "/", {})
    assert failed.value.away


def test_a_failing_loop_waits_longer_and_says_it_once(capsys: pytest.CaptureFixture[str]) -> None:
    pauses: list[float] = []

    def step() -> None:
        raise courier.RunnerAway

    def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 8:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        courier._forever(step, sleep)
    assert pauses == [1, 2, 4, 8, 16, 32, 60, 60]
    assert capsys.readouterr().err.count("mvd-agent:") == 1


def test_the_orders_that_ran_go_to_mvd_once_a_day(
    running: tuple[Machine, Place, Path],
    mvd: Mvd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(courier.time, "monotonic", lambda: clock[0])
    ran = tmp_path / "orders.json"
    carrying = courier.Courier("https://mvd.example.test", mvd.token, running[2], ran)

    def sent() -> list[Any]:
        carrying.compare()
        found = [body for name, body in mvd.sent if name == "journal"]
        assert all(abs(sent.pop("now") - time.time()) < 60 for sent in found)
        mvd.sent.clear()
        return found

    assert sent() == []  # not there yet: said once, and an order does not wait for it
    now = int(time.time())
    body = {"since": now - 9000, "until": now, "numbers": [1797944400000]}
    ran.write_text(json.dumps({"version": 1, **body}))
    assert sent() == []
    clock[0] += courier.COMPARE_AGAIN
    mvd.fails["journal"] = AgentError("error.unreachable", kind="OSError")
    assert sent() == [body]  # did not arrive
    del mvd.fails["journal"]
    clock[0] += courier.COMPARE_AGAIN
    assert sent() == [body]
    clock[0] += courier.COMPARE_AGAIN
    assert sent() == []
    clock[0] += courier.COMPARE_EVERY
    ran.write_text(json.dumps({"version": 1, **body, "until": now - 7200}))  # old
    assert sent() == []
    assert capsys.readouterr().err.count("mvd-agent-logs") == 2
