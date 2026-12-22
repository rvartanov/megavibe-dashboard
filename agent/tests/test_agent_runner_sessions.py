"""Commands in a session and the accounts of roles (ADR 0016 step 4), on the machine's side."""

from __future__ import annotations

import base64
import json
import os
import pwd
from pathlib import Path
from typing import Any

import pytest
from mvd_agent.runner import Refused, accounts
from mvd_agent.runner.accounts import COMMENT, SHELL, Accounts
from mvd_agent.runner.service import Runner

from .test_agent_runner import NOW, Machine
from .test_agent_runner_service import ME, Place, result, tool

NAME = "mvd-r-director"
POLICY = """[role.director]
account = "mvd-r-director"
allow = ["actions", "ssh", "sudo", "root"]
max_minutes = 60
"""


def line(**changes: Any) -> dict[str, Any]:
    return {
        "id": "ms_0123456789abcdef",
        "opened_at": NOW - 600,
        "ends_at": NOW + 1200,
        "command": "echo $((1 + 1)); echo ~",
        "seconds": 300,
        **changes,
    }


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    os.umask(0o022)
    found = Machine(tmp_path)
    found.write("policy.toml", POLICY)
    return found


def ask(machine: Machine, right: str = "ssh", order: dict[str, Any] | None = None, **c: Any) -> Any:
    body = machine.order(right=right, session=line(**c), **(order or {}))
    del body["action"]
    return machine.gate.decide(machine.sign(json.dumps(body).encode()))


# -- the checks -------------------------------------------------------------------------------


def test_a_command_runs_as_the_roles_account_or_as_root(machine: Machine) -> None:
    mine = ask(machine)
    assert (mine.account, mine.own_account, mine.seconds) == (NAME, True, 300)
    assert mine.argv[0] == "/bin/bash"
    assert mine.argv[-2:] == ("-c", "echo $((1 + 1)); echo ~")
    root = ask(machine, "root")
    assert (root.account, root.own_account) == ("root", False)


def test_a_command_ends_with_its_session(machine: Machine) -> None:
    assert ask(machine, ends_at=NOW + 20).seconds == 20
    with pytest.raises(Refused, match="session_over"):
        ask(machine, ends_at=NOW)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"opened_at": NOW - 1, "ends_at": NOW + 3600}, "session_too_long"),
        ({"opened_at": NOW + 10}, "order_malformed"),
        ({"opened_at": NOW + 10, "ends_at": NOW + 5}, "session_too_long"),
        ({"id": "ms_1"}, "order_malformed"),
        ({"id": "ms_0123456789abcdef\n"}, "order_malformed"),
        ({"command": ""}, "order_malformed"),
        ({"command": " \n"}, "order_malformed"),
        ({"command": "a\0b"}, "order_malformed"),
        ({"command": "\ud800"}, "order_malformed"),
        ({"command": "é" * 9000}, "order_malformed"),
        ({"command": ["id"]}, "order_malformed"),
        ({"seconds": 0}, "order_malformed"),
        ({"seconds": 3601}, "order_malformed"),
        ({"seconds": True}, "order_malformed"),
        ({"ends_at": "later"}, "order_malformed"),
        ({"more": 1}, "order_malformed"),
    ],
)
def test_a_wrong_session_is_refused(machine: Machine, changes: dict[str, Any], code: str) -> None:
    with pytest.raises(Refused, match=code):
        ask(machine, **changes)


def test_a_shorter_limit_on_the_machine_wins(machine: Machine) -> None:
    text = (machine.folder / "policy.toml").read_text()
    machine.write("policy.toml", text.replace("max_minutes = 60", "max_minutes = 20"))
    with pytest.raises(Refused, match="session_too_long"):
        ask(machine)


@pytest.mark.parametrize("right", ["actions", "sudo"])
def test_the_right_for_actions_gives_no_free_command(machine: Machine, right: str) -> None:
    with pytest.raises(Refused, match="right_differs"):
        ask(machine, right)


@pytest.mark.parametrize("right", ["ssh", "root"])
def test_the_right_for_a_session_gives_no_action(machine: Machine, right: str) -> None:
    with pytest.raises(Refused, match="right_differs"):
        machine.ask(right=right)


def test_a_right_the_machine_leaves_out_is_refused(machine: Machine) -> None:
    text = (machine.folder / "policy.toml").read_text()
    machine.write("policy.toml", text.replace(', "root"', ""))
    with pytest.raises(Refused, match="not_allowed_here"):
        ask(machine, "root")


def test_an_order_is_an_action_or_a_command_never_both_or_neither(machine: Machine) -> None:
    for body in (machine.order(session=line()), machine.order()):
        if "session" not in body:
            del body["action"]
        with pytest.raises(Refused, match="order_malformed"):
            machine.gate.decide(machine.sign(json.dumps(body).encode()))


# -- the accounts -----------------------------------------------------------------------------


class Users:
    """The machine's list of accounts; ``useradd`` adds to it through the stand-in program."""

    def __init__(self, base: Path) -> None:
        self.calls = base / "useradd-calls"
        self.calls.touch()
        self.known: dict[str, pwd.struct_passwd] = {}
        self.works = True
        self.run = tool(
            base / "systemd-run-accounts",
            '#!/bin/sh\necho "$@" >> "{base}/useradd-calls"\n'
            'case "$*" in *usermod*) [ -e "{base}/no-usermod" ] || '
            """sed -i '/^mvd/s/::$/:1:/' "{base}/shadow";; esac\n""",
        )
        self.homes = base / "homes"
        self.shadow = base / "shadow"
        self.home_uid = 990

    def add(self, name: str, uid: int = 990, **changes: Any) -> None:
        found = {"gecos": COMMENT, "home": str(self.homes / name), "shell": SHELL, **changes}
        self.known[name] = pwd.struct_passwd(
            (name, "x", uid, uid, found["gecos"], found["home"], found["shell"])
        )

    def look(self, name: str) -> pwd.struct_passwd | None:
        if self.works and name not in self.known and name in self.calls.read_text():
            self.add(name)
        return self.known.get(name)


@pytest.fixture
def users(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Users:
    found = Users(tmp_path)
    monkeypatch.setattr(accounts, "_entry", found.look)
    monkeypatch.setattr(accounts, "_owner", lambda _folder: found.home_uid)
    monkeypatch.setattr(accounts, "SHADOW", tmp_path / "shadow")
    found.shadow = tmp_path / "shadow"
    found.shadow.write_text(f"root:!:1:0:9:7:::\n{NAME}:!:1::::::\n")
    return found


def ours(tmp_path: Path, users: Users) -> Accounts:
    return Accounts(tmp_path, systemd_run=users.run, homes=users.homes)


def test_an_account_is_made_once_and_cannot_sign_in(tmp_path: Path, users: Users) -> None:
    for _ in range(2):
        ours(tmp_path, users).ensure(NAME)
    call, ended = users.calls.read_text().splitlines()
    assert call.endswith(f" {NAME}")
    assert ended.endswith(f"/usermod --expiredate=1970-01-02 {NAME}")
    for wanted in ("--system", "--shell=/usr/sbin/nologin"):
        assert wanted in call
    assert json.loads((tmp_path / "accounts" / NAME).read_text()) == {"uid": 990}


def test_an_account_that_does_not_expire_is_not_used(tmp_path: Path, users: Users) -> None:
    """``useradd --system`` leaves the date out, seen on Debian 13."""
    (tmp_path / "no-usermod").touch()
    with pytest.raises(Refused, match="account_failed"):
        ours(tmp_path, users).ensure(NAME)
    (tmp_path / "no-usermod").unlink()
    ours(tmp_path, users).ensure(NAME)  # made good for one that is there already
    assert users.shadow.read_text().splitlines()[1].split(":")[7] == "1"


@pytest.mark.parametrize(
    "shadow", [None, "", f"{NAME}:!:1", f"{NAME}:!:1:::::0:", f"{NAME}:!:1\n{NAME}:!:1:::::1:"]
)
def test_only_the_first_day_counts_as_expired(
    tmp_path: Path, users: Users, shadow: str | None
) -> None:
    (tmp_path / "no-usermod").touch()
    if shadow is None:
        users.shadow.unlink()
    else:
        users.shadow.write_text(shadow)
    with pytest.raises(Refused, match="account_failed"):
        ours(tmp_path, users).ensure(NAME)


def test_an_account_somebody_else_made_is_never_used(tmp_path: Path, users: Users) -> None:
    users.add(NAME)
    with pytest.raises(Refused, match="account_taken"):
        ours(tmp_path, users).ensure(NAME)
    assert users.calls.read_text() == ""


@pytest.mark.parametrize(
    "changed", [{"uid": 991}, {"uid": 0}, {"shell": "/bin/bash"}, {"home": "/root"}]
)
def test_an_account_that_was_changed_is_not_used(
    tmp_path: Path, users: Users, changed: dict[str, Any]
) -> None:
    ours(tmp_path, users).ensure(NAME)
    users.add(NAME, **changed)
    with pytest.raises(Refused, match="account_taken"):
        ours(tmp_path, users).ensure(NAME)


def test_an_account_that_is_gone_is_not_made_again(tmp_path: Path, users: Users) -> None:
    ours(tmp_path, users).ensure(NAME)
    users.known.clear()
    users.works = False
    with pytest.raises(Refused, match="account_failed"):
        ours(tmp_path, users).ensure(NAME)
    assert users.calls.read_text().count("useradd --system") == 1


def test_a_stop_halfway_or_a_failure_is_made_good(tmp_path: Path, users: Users) -> None:
    users.works = False
    with pytest.raises(Refused, match="account_failed"):
        ours(tmp_path, users).ensure(NAME)
    users.works = True
    ours(tmp_path, users).ensure(NAME)
    assert json.loads((tmp_path / "accounts" / NAME).read_text()) == {"uid": 990}


def test_a_home_left_by_another_is_not_taken_over(tmp_path: Path, users: Users) -> None:
    users.home_uid = 1234
    for _ in range(2):
        with pytest.raises(Refused, match="account_taken"):
            ours(tmp_path, users).ensure(NAME)


def test_the_owner_of_a_home_is_that_of_a_real_folder(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    assert accounts._owner(str(tmp_path)) == tmp_path.stat().st_uid
    assert accounts._owner(str(link)) is None


def test_a_broken_note_is_a_plain_refusal(tmp_path: Path, users: Users) -> None:
    (tmp_path / "accounts").mkdir()
    (tmp_path / "accounts" / NAME).write_text("[1]")
    with pytest.raises(Refused, match="account_failed"):
        ours(tmp_path, users).ensure(NAME)


@pytest.mark.parametrize("name", ["root", "mvd-r-", "mvd-r-../x", "mvd-r-a b"])
def test_only_names_for_roles(tmp_path: Path, users: Users, name: str) -> None:
    with pytest.raises(Refused, match="account_unusable"):
        ours(tmp_path, users).ensure(name)


# -- together ---------------------------------------------------------------------------------


def test_a_command_starts_at_home_and_says_what_it_did(
    tmp_path: Path, machine: Machine, users: Users, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = Place(tmp_path)
    me = pwd.getpwnam(ME)
    real = pwd.getpwnam
    monkeypatch.setattr(pwd, "getpwnam", lambda name: me if name == NAME else real(name))
    users.home_uid = 990
    runner = Runner(machine.gate, place.work, place.state, ours(tmp_path, users))
    body = {"right": "ssh", "session": line(command="echo hi; exit 4")}
    order = machine.order(**body)
    del order["action"]
    message = json.loads(machine.sign(json.dumps(order).encode()))
    assert runner.answer({"do": "order", "message": message}) == {"taken": machine.number}
    found = result(place.work)
    assert (found["status"], found["exit_code"]) == ("done", 4)
    assert base64.b64decode(found["output"]) == b"hi\n"
    args = (place.tools / f"mvd-order-{machine.number}.service.args").read_text().splitlines()
    assert f"--working-directory={me.pw_dir}" in args
    assert f"--description=MVD order {machine.number}" in args
    assert f"--uid={NAME}" in args


def test_without_an_account_nothing_runs(tmp_path: Path, machine: Machine, users: Users) -> None:
    users.add(NAME, home="/home/of-a-person")
    place = Place(tmp_path)
    runner = Runner(machine.gate, place.work, place.state, ours(tmp_path, users))
    order = machine.order(right="ssh", session=line())
    del order["action"]
    message = json.loads(machine.sign(json.dumps(order).encode()))
    assert runner.answer({"do": "order", "message": message}) == {"taken": machine.number}
    found = result(place.work)
    assert (found["status"], found["code"]) == ("refused", "account_taken")
    assert not list(place.tools.glob("*.args"))
