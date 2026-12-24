"""Which orders the runner takes, and which command comes out (ADR 0016 decisions 3 to 6)."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mvd_agent.runner import Refused, actions, orders, policy, trusted
from mvd_agent.runner.gate import Command, Gate

NOW = 1_800_000_000
POLICY = """
[role.director]
account = "mvd-r-director"
allow = ["actions", "sudo"]
max_minutes = 60

[role.reader]
account = "mvd-r-reader"
allow = []
max_minutes = 5
"""
RESTART = """
right = "actions"
program = "{program}"
arguments = ["restart", "{service}", "--lines", "{lines}"]
account = "root"
seconds = 60

[parameter.service]
values = ["web-app.service", "worker.service"]

[parameter.lines]
characters = "0-9 "
max_length = 4
"""


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Machine:
    """A machine with the runner's files, and MVD's side of the signature."""

    def __init__(self, base: Path) -> None:
        self.owner = os.getuid()
        self.folder = base / "etc"
        self.actions = self.folder / "actions.d"
        self.actions.mkdir(parents=True, mode=0o755)
        self.program = base / "systemctl"
        self.program.write_text("#!/bin/sh\n")
        self.program.chmod(0o755)
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes_raw()
        self.write("order-key.pub", base64.b64encode(public).decode() + "\n")
        self.write("policy.toml", POLICY)
        self.write("actions.d/restart.toml", self.restart())
        state = base / "state"
        state.mkdir(mode=0o700)
        self.numbers = state / "last-number"
        orders.Numbers(self.numbers, self.owner).create()
        self.clock = NOW
        self.number = NOW * 1000
        self.gate = Gate("server-a", self.folder, self.numbers, self.owner, lambda: self.clock)

    def restart(self) -> str:
        return RESTART.replace("{program}", str(self.program))

    def write(self, name: str, text: str) -> None:
        path = self.folder / name
        path.write_text(text)
        path.chmod(0o644)

    def digest(self, name: str) -> str:
        return hashlib.sha256((self.folder / name).read_bytes()).hexdigest()

    def order(self, **changes: Any) -> dict[str, Any]:
        self.number += 1
        return {
            "version": 1,
            "machine": "server-a",
            "number": self.number,
            "signed_at": self.clock,
            "role": "director",
            "right": "actions",
            "policy": self.digest("policy.toml"),
            "action": {
                "name": "restart",
                "digest": self.digest("actions.d/restart.toml"),
                "parameters": {"service": "web-app.service", "lines": "20"},
            },
            **changes,
        }

    def sign(self, payload: bytes, context: bytes = orders.CONTEXT) -> bytes:
        signature = self.key.sign(context + payload)
        return json.dumps({"payload": b64(payload), "signature": b64(signature)}).encode()

    def ask(self, **changes: Any) -> Command:
        return self.gate.decide(self.sign(json.dumps(self.order(**changes)).encode()))

    def call(self, name: str = "restart", **parameters: str) -> dict[str, Any]:
        given = {"service": "web-app.service", "lines": "20", **parameters}
        path = f"actions.d/{name}.toml"
        digest = self.digest(path) if (self.folder / path).exists() else "0" * 64
        return {"name": name, "digest": digest, "parameters": given}


@pytest.fixture(autouse=True)
def _mask() -> Any:
    old = os.umask(0o022)
    yield
    os.umask(old)


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def code(run: Callable[[], object]) -> str:
    with pytest.raises(Refused) as refused:
        run()
    return refused.value.code


# -- the order --------------------------------------------------------------------------------


def test_a_good_order_gives_exactly_the_command(machine: Machine) -> None:
    command = machine.ask()
    assert command == Command(
        number=machine.number,
        role="director",
        action="restart",
        argv=(str(machine.program), "restart", "web-app.service", "--lines", "20"),
        account="root",
        seconds=60,
    )


def test_an_order_is_taken_once_and_numbers_only_go_up(machine: Machine) -> None:
    first = machine.sign(json.dumps(machine.order()).encode())
    second = machine.sign(json.dumps(machine.order()).encode())
    machine.gate.decide(second)
    assert code(lambda: machine.gate.decide(second)) == "order_repeated"
    assert code(lambda: machine.gate.decide(first)) == "order_repeated"  # held back by the courier
    machine.clock -= 3600  # a clock that goes back does not bring old orders to life
    assert code(lambda: machine.gate.decide(second)) == "order_expired"


def test_a_refused_order_does_not_come_back_when_the_machine_changes(machine: Machine) -> None:
    machine.write("policy.toml", POLICY.replace('"actions", ', ""))
    message = machine.sign(json.dumps(machine.order()).encode())
    assert code(lambda: machine.gate.decide(message)) == "not_allowed_here"
    machine.write("policy.toml", POLICY)
    assert code(lambda: machine.gate.decide(message)) == "order_repeated"


def test_only_mvds_key_and_only_for_orders(machine: Machine) -> None:
    payload = json.dumps(machine.order()).encode()
    stranger = Ed25519PrivateKey.generate().sign(orders.CONTEXT + payload)
    forged = json.dumps({"payload": b64(payload), "signature": b64(stranger)}).encode()
    assert code(lambda: machine.gate.decide(forged)) == "signature_invalid"
    # The same key over the bare payload, as for another purpose.
    assert code(lambda: machine.gate.decide(machine.sign(payload, b""))) == "signature_invalid"
    good = json.loads(machine.sign(payload))
    changed = payload.replace(b"web-app", b"worker_")
    swapped = json.dumps({**good, "payload": b64(changed)}).encode()
    assert code(lambda: machine.gate.decide(swapped)) == "signature_invalid"
    assert machine.gate.decide(machine.sign(payload)).role == "director"  # no number was used up


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"machine": "server-b"}, "other_machine"),
        ({"signed_at": NOW - 66}, "order_expired"),
        ({"signed_at": NOW + 6}, "order_expired"),
        ({"version": 2}, "order_version"),
        ({"version": True}, "order_version"),
        ({"version": 1.0}, "order_version"),
        ({"number": (NOW + 2 * 86400) * 1000}, "order_malformed"),
        ({"number": True}, "order_malformed"),
        ({"number": 1.5}, "order_malformed"),
        ({"number": -1}, "order_malformed"),
        ({"number": 2**53 + 1}, "order_malformed"),
        ({"policy": "0" * 64}, "policy_changed"),
        ({"policy": "x"}, "order_malformed"),
        ({"role": "stranger"}, "not_allowed_here"),
        ({"role": "reader"}, "not_allowed_here"),
        ({"right": "root"}, "not_allowed_here"),
        ({"right": "sudo"}, "right_differs"),
        ({"right": ["actions"]}, "order_malformed"),
        ({"extra": 1}, "order_malformed"),
        ({"action": None}, "order_malformed"),
    ],
)
def test_an_order_that_is_not_right_is_refused(
    machine: Machine, change: dict[str, Any], expected: str
) -> None:
    assert code(lambda: machine.ask(**change)) == expected


@pytest.mark.parametrize("age", [-5, 0, 65])
def test_clocks_may_differ_a_little(machine: Machine, age: int) -> None:
    assert machine.ask(signed_at=NOW - age).role == "director"


@pytest.mark.parametrize(
    "message",
    [
        b"",
        b"[]",
        b"\xff",
        b"[" * 100_000,
        b'{"payload": "e30"}',
        b'{"payload": "e30", "signature": "="}',
        b'{"payload": "e30", "signature": "\xc3\xa9"}',
        b'{"payload": "e30", "signature": 5}',
        b'{"payload": "e30", "payload": "e30", "signature": "e30"}',
        b" " * (orders.MAX_ORDER + 1),
    ],
)
def test_noise_is_refused(machine: Machine, message: bytes) -> None:
    assert code(lambda: machine.gate.decide(message)) == "order_malformed"


def test_a_name_twice_in_a_signed_order_is_refused(machine: Machine) -> None:
    payload = json.dumps(machine.order())[:-1] + ', "role": "reader"}'
    assert code(lambda: machine.gate.decide(machine.sign(payload.encode()))) == "order_malformed"


# -- numbers ------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [None, "", "x\n", "-1\n", "12"])
def test_without_a_good_number_file_nothing_is_taken(machine: Machine, text: str | None) -> None:
    if text is None:
        machine.numbers.unlink()
    else:
        machine.numbers.write_text(text)
    assert code(machine.ask) == "numbers_unusable"


def test_the_number_folder_is_private(machine: Machine) -> None:
    machine.numbers.parent.chmod(0o755)
    assert code(machine.ask) == "numbers_unusable"


def test_creating_does_not_start_again_at_zero(machine: Machine) -> None:
    machine.ask()
    kept = orders.Numbers(machine.numbers, machine.owner)
    assert code(kept.create) == "numbers_unusable"
    assert machine.numbers.read_text() == f"{machine.number}\n"
    assert [p.name for p in machine.numbers.parent.iterdir()] == ["last-number"]


def test_one_number_is_taken_by_one_of_many(machine: Machine) -> None:
    message = machine.sign(json.dumps(machine.order()).encode())
    taken: list[str] = []

    def decide() -> None:
        try:
            machine.gate.decide(message)
            taken.append("ok")
        except Refused as refused:
            taken.append(refused.code)

    threads = [threading.Thread(target=decide) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(taken) == ["ok"] + ["order_repeated"] * 7


def test_a_number_waits_for_another_process(machine: Machine) -> None:
    # A lock belongs to the open folder, so a second one here is the same as another process.
    other = os.open(machine.numbers.parent, os.O_RDONLY)
    fcntl.flock(other, fcntl.LOCK_EX)
    done = threading.Event()

    def ask() -> None:
        machine.ask()
        done.set()

    thread = threading.Thread(target=ask)
    thread.start()
    assert not done.wait(0.2)
    os.close(other)
    thread.join(10)
    assert done.is_set()


def test_a_lock_or_disk_that_fails_is_a_refusal(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> None:
        raise OSError(37, "no locks left")

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", broken)
        assert code(machine.ask) == "numbers_unusable"
    monkeypatch.setattr(os, "fsync", broken)
    assert code(machine.ask) == "numbers_unusable"
    machine.numbers.unlink()
    assert code(orders.Numbers(machine.numbers, machine.owner).create) == "numbers_unusable"
    assert list(machine.numbers.parent.iterdir()) == []


# -- actions ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [
        {"service": "ssh.service"},
        {"service": "web-app.service\n"},
        {"lines": "20\n"},
        {"lines": "20x"},
        {"lines": "20202"},
        {"lines": ""},
        {"lines": "\u0662"},
        {"extra": "x"},
    ],
)
def test_a_parameter_matches_as_a_whole(machine: Machine, given: dict[str, str]) -> None:
    assert code(lambda: machine.ask(action=machine.call(**given))) == "parameters_invalid"


def test_characters_are_ranges_and_single_ones() -> None:
    assert actions._characters("a-c0-1._-") == frozenset("abc01._-")
    assert actions._characters("-") == frozenset("-")


def test_every_parameter_is_needed(machine: Machine) -> None:
    call = machine.call()
    del call["parameters"]["lines"]
    assert code(lambda: machine.ask(action=call)) == "parameters_invalid"


def test_a_value_never_becomes_an_option(machine: Machine) -> None:
    machine.write("actions.d/restart.toml", machine.restart().replace('"0-9 "', '"a-z -"'))
    assert machine.ask(action=machine.call(lines="a b")).argv[-1] == "a b"
    assert code(lambda: machine.ask(action=machine.call(lines="-x"))) == "parameters_invalid"


@pytest.mark.parametrize("name", ["gone", "../policy", "restart.toml", "", "/etc/x", "a" * 64])
def test_an_action_is_named_not_pointed_at(machine: Machine, name: str) -> None:
    call = {**machine.call(), "name": name}
    assert code(lambda: machine.ask(action=call)) == "action_unknown"


def test_a_changed_action_needs_a_new_order(machine: Machine) -> None:
    call = machine.call()
    machine.write(
        "actions.d/restart.toml", machine.restart().replace("seconds = 60", "seconds = 61")
    )
    assert code(lambda: machine.ask(action=call)) == "action_changed"


def test_an_action_can_run_as_the_roles_own_account(machine: Machine) -> None:
    machine.write("actions.d/restart.toml", machine.restart().replace('"root"', '"role"'))
    assert machine.ask().account == "mvd-r-director"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('right = "actions"', 'right = "root"'),
        ('right = "actions"', ""),
        ("seconds = 60", "seconds = 0"),
        ("seconds = 60", "seconds = true"),
        ("seconds = 60", "seconds = 60\nshell = true"),
        ('account = "root"', 'account = "Root!"'),
        ('"{service}"', '"--unit={service}"'),
        ('"{service}"', '"{other}"'),
        ('"{lines}"', '"20"'),
        ('"restart"', "5"),
        ('["web-app.service", "worker.service"]', "[]"),
        ('["web-app.service", "worker.service"]', '["-f"]'),
        ("max_length = 4", ""),
        ("max_length = 4", "max_length = 201"),
        ("max_length = 4", "max_length = true"),
        ("max_length = 4", 'max_length = 4\nvalues = ["a"]'),
        ('characters = "0-9 "', 'pattern = ".*"'),
        ('"0-9 "', '""'),
        ('"0-9 "', '"9-0"'),
        ('"0-9 "', '"A-z"'),
        ('"0-9 "', '"-a"'),
        ('"0-9 "', '"\u00e9"'),
        ("[parameter.lines]", "[parameter.Lines]"),
    ],
)
def test_a_wrong_action_file_is_not_used(machine: Machine, old: str, new: str) -> None:
    text = machine.restart()
    assert old in text
    machine.write("actions.d/restart.toml", text.replace(old, new))
    assert code(machine.ask) == "action_unusable"


def test_a_program_others_can_change_is_not_run(machine: Machine, tmp_path: Path) -> None:
    machine.program.chmod(0o775)
    assert code(machine.ask) == "program_unsafe"
    machine.program.chmod(0o644)  # not a program
    assert code(machine.ask) == "program_unsafe"
    machine.program.unlink()
    assert code(machine.ask) == "program_unsafe"

    real = tmp_path / "open"
    real.mkdir()
    (real / "tool").write_text("")
    (real / "tool").chmod(0o755)
    machine.program.symlink_to("open/tool")
    assert machine.ask().argv[0] == str(machine.program)
    real.chmod(0o777)  # someone else could put another tool there
    assert code(machine.ask) == "program_unsafe"


# -- the machine's files --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("order-key.pub", "key_unusable"),
        ("policy.toml", "policy_unusable"),
        ("actions.d/restart.toml", "action_unusable"),
    ],
)
def test_a_file_others_can_write_is_not_used(machine: Machine, name: str, expected: str) -> None:
    message = machine.sign(json.dumps(machine.order()).encode())
    (machine.folder / name).chmod(0o664)
    assert code(lambda: machine.gate.decide(message)) == expected


def test_a_file_of_someone_else_is_not_used(tmp_path: Path) -> None:
    path = tmp_path / "x"
    path.write_text("")
    if os.getuid() == 0:
        os.chown(path, 12345, 12345)
        assert code(lambda: trusted.check(path, "no", owner=0)) == "no"
    else:
        assert code(lambda: trusted.check(path, "no")) == "no"


def test_writable_by_everyone_counts_too(tmp_path: Path) -> None:
    owner = os.getuid()
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "file").write_text("x")
    folder.chmod(0o757)
    assert code(lambda: trusted.check(folder / "file", "no", owner)) == "no"
    folder.chmod(0o1777)  # sticky: others cannot replace the file
    assert trusted.check(folder / "file", "no", owner).st_size == 1
    (folder / "file").chmod(0o1702)  # on a file that bit means nothing
    assert code(lambda: trusted.check(folder / "file", "no", owner)) == "no"


@pytest.mark.skipif(os.getuid() != 0, reason="needs root to give a link away")
def test_a_link_of_someone_else_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to("file")
    assert trusted.check(tmp_path / "link", "no").st_size == 1
    os.lchown(tmp_path / "link", 12345, 12345)
    assert code(lambda: trusted.check(tmp_path / "link", "no")) == "no"


def test_a_file_is_no_folder(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to("file/../file")
    assert code(lambda: trusted.check(tmp_path / "link", "no", os.getuid())) == "no"


def test_links_are_followed_step_by_step(tmp_path: Path) -> None:
    owner = os.getuid()
    (tmp_path / "a/b").mkdir(parents=True)
    (tmp_path / "file").write_text("x")
    (tmp_path / "a/b/up").symlink_to("../../file")
    assert trusted.check(tmp_path / "a/b/up", "no", owner).st_size == 1
    assert code(lambda: trusted.read(tmp_path / "a/b/up", "no", owner)) == "no"  # itself a link
    (tmp_path / "loop").symlink_to("loop")
    assert code(lambda: trusted.check(tmp_path / "loop", "no", owner)) == "no"
    (tmp_path / "a").chmod(0o777)  # a folder on the way, not where the link ends
    assert code(lambda: trusted.check(tmp_path / "a/b/up", "no", owner)) == "no"


def test_only_plain_small_files_are_read(tmp_path: Path) -> None:
    owner = os.getuid()
    os.mkfifo(tmp_path / "pipe", 0o600)
    (tmp_path / "big").write_bytes(b"x" * (trusted.MAX_BYTES + 1))
    for name in ("pipe", "big", "gone", "."):
        assert code(lambda name=name: trusted.read(tmp_path / name, "no", owner)) == "no"  # type: ignore[misc]
    assert code(lambda: trusted.check(Path("relative"), "no", owner)) == "no"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"mvd-r-director"', '"root"'),
        ('"mvd-r-director"', '"mvd-r-reader"'),
        ('"actions", "sudo"', '"actions", "all"'),
        ("max_minutes = 60", "max_minutes = 61"),
        ("max_minutes = 60", "max_minutes = true"),
        ("max_minutes = 60", ""),
        ("max_minutes = 60", "max_minutes = 60\nfree = true"),
        ("[role.reader]", "[roles.reader]"),
        ("[role.reader]", "[role.Reader]"),
        ("[role.reader]", "[role"),
    ],
)
def test_a_wrong_policy_allows_nothing(machine: Machine, old: str, new: str) -> None:
    assert old in POLICY
    machine.write("policy.toml", POLICY.replace(old, new))
    assert code(lambda: policy.load(machine.folder / "policy.toml", machine.owner)) == (
        "policy_unusable"
    )


def test_a_key_that_is_no_key(machine: Machine) -> None:
    for text in ("", "not base64!", base64.b64encode(b"short").decode()):
        machine.write("order-key.pub", text)
        assert code(machine.ask) == "key_unusable"


def test_an_action_with_a_name_that_is_a_folder(machine: Machine) -> None:
    (machine.actions / "odd.toml").mkdir()
    assert code(lambda: actions.load(machine.actions, "odd", machine.owner)) == "action_unknown"


def test_the_example_for_log_errors_only_shows_filtered_lines(machine: Machine) -> None:
    example = Path(__file__).parents[2] / "examples" / "actions.d" / "log-errors.toml"
    text = example.read_text().replace("/opt/mvd-agent/bin/python", str(machine.program))
    machine.write("actions.d/log-errors.toml", text)

    def ask(fingerprint: str) -> Command:
        action = {
            "name": "log-errors",
            "digest": machine.digest("actions.d/log-errors.toml"),
            "parameters": {"fingerprint": fingerprint},
        }
        return machine.ask(action=action)

    command = ask("0123456789ab")
    assert command.account == "mvd-agent-logs"
    _, *arguments = command.argv
    assert arguments == ["-I", "-m", "mvd_agent.logs", "--filtered", "--show", "0123456789ab"]
    for wrong in ("0123456789abc", "--config", "xyz", ""):
        with pytest.raises(Refused, match="parameters_invalid"):
            ask(wrong)
