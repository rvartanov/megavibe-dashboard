"""The security facts and their checks (synthetic output, made-up names)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import facts, facts_security
from mvd_agent.checks.result import Result
from mvd_agent.checks.security import JUDGES, SecurityCheck
from mvd_agent.facts_security import DAY

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
T = int(NOW.timestamp())

APT = """Reading package lists...
Inst libexample1 [1.0-1] (1.0-1+deb13u1 Debian-Security:13/stable-security [amd64])
Inst example-tool [2.0] (2.1 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64]) []
Inst ordinary [3.0] (3.1 Debian:13.2/stable [amd64])
Conf libexample1 (1.0-1+deb13u1 Debian-Security:13/stable-security [amd64])
"""


def answers(**given: tuple[int, str]) -> facts_security.Run:
    def runner(argv: list[str]) -> tuple[int, str] | None:
        return given.get(argv[0].replace("-", "_"))

    return runner


# -- updates ------------------------------------------------------------------------------


def test_only_security_updates_count() -> None:
    assert facts_security.security_packages(APT) == ["example-tool", "libexample1"]


def test_an_update_keeps_the_day_it_was_first_seen(tmp_path: Path) -> None:
    lists = tmp_path / "var/lib/apt/lists"
    lists.mkdir(parents=True)
    os.utime(lists, (T - 60, T - 60))
    before = {"waiting": {"libexample1": T - DAY, "gone": T - 9 * DAY, "example-tool": T + 99}}
    found = facts_security.updates(T, before, answers(apt_get=(0, APT)), tmp_path)
    assert found == {
        "state": "ok",
        "waiting": {"libexample1": T - DAY, "example-tool": T},
        "fetched_at": T - 60,
    }
    assert facts_security.updates(T, None, answers(), tmp_path) == {"state": "absent"}
    failed = facts_security.updates(T, None, answers(apt_get=(100, "")), tmp_path)
    assert failed == {"state": "error"}


# -- firewall -----------------------------------------------------------------------------


def chain(family: str, policy: str, hook: str = "input") -> dict[str, Any]:
    names = {"family": family, "table": "t", "name": "c"}
    return {"chain": {**names, "type": "filter", "hook": hook, "prio": 0, "policy": policy}}


def rule(family: str, *expr: Any) -> dict[str, Any]:
    return {"rule": {"family": family, "table": "t", "chain": "c", "expr": list(expr)}}


MATCH = {"match": {"op": "==", "left": {"meta": {"key": "iif"}}, "right": "lo"}}


@pytest.mark.parametrize(
    ("items", "closed"),
    [
        ([], set()),
        ([chain("inet", "drop"), rule("inet", MATCH, {"accept": None})], {"inet"}),
        ([chain("ip", "drop"), chain("ip6", "accept")], {"ip"}),
        ([chain("inet", "accept")], set()),
        ([chain("inet", "drop", hook="forward")], set()),
        ([chain("inet", "accept"), rule("inet", {"counter": {}}, {"reject": {}})], {"inet"}),
        ([chain("inet", "accept"), rule("inet", MATCH, {"drop": None})], set()),
        ([chain("inet", "drop"), rule("inet", {"accept": None})], set()),
        (
            [chain("inet", "drop"), rule("inet", {"accept": None}), rule("inet", {"drop": None})],
            set(),
        ),
        (["odd", {"chain": 1}, {"rule": {"expr": 1}}], set()),
    ],
)
def test_a_firewall_is_on_when_the_rest_is_refused(items: list[Any], closed: set[str]) -> None:
    assert facts_security.closed_families(items) == closed


def test_firewall_facts(tmp_path: Path) -> None:
    rules = json.dumps({"nftables": [chain("ip", "drop")]})
    found = facts_security.firewall(answers(nft=(0, rules)), tmp_path)
    assert found == {"state": "ok", "ipv4": True, "ipv6": False, "has_ipv6": False}
    (tmp_path / "proc/net").mkdir(parents=True)
    addresses = tmp_path / "proc/net/if_inet6"
    addresses.write_text("0001 01 80 10 80 lo\n")
    assert not facts_security.firewall(answers(nft=(0, rules)), tmp_path)["has_ipv6"]
    addresses.write_text("0001 01 80 10 80 lo\nfe80 02 40 20 80 eth0\n")
    assert facts_security.firewall(answers(nft=(0, rules)), tmp_path)["has_ipv6"]
    for bad in ((1, rules), (0, "x"), (0, "[]"), (0, "{}")):
        assert facts_security.firewall(answers(nft=bad), tmp_path) == {"state": "error"}


# -- SSH ----------------------------------------------------------------------------------


def sshd(*, password: str = "no", keyboard: str = "no", root: str = "no") -> tuple[int, str]:  # noqa: S107
    return 0, (
        f"port 22\npermitrootlogin {root}\npasswordauthentication {password}\n"
        f"kbdinteractiveauthentication {keyboard}\n"
    )


@pytest.mark.parametrize(
    ("answer", "password", "root"),
    [
        (sshd(), False, "no"),
        (sshd(password="yes"), True, "no"),
        (sshd(keyboard="yes"), True, "no"),
        (sshd(root="without-password"), False, "key"),
        (sshd(root="yes"), False, "yes"),
    ],
)
def test_ssh_facts(tmp_path: Path, answer: tuple[int, str], password: bool, root: str) -> None:
    found = facts_security.ssh(answers(sshd=answer), tmp_path)
    assert (found["password"], found["root"], found["password_for_some"]) == (password, root, False)


@pytest.mark.parametrize(
    ("text", "some"),
    [
        ("Match User example\n  PasswordAuthentication yes\n", True),
        ('match address 192.0.2.0/24\n\tpasswordauthentication="yes"\n', True),
        ("Match User example\n  PasswordAuthentication no\n", False),
        ("Match User example\n  #PasswordAuthentication yes\n", False),
        ("Match User example\nMatch all\nPasswordAuthentication yes\n", False),
        ("\nPasswordAuthentication yes\n", False),
    ],
)
def test_a_password_in_a_match_block_is_seen(tmp_path: Path, text: str, some: bool) -> None:
    folder = tmp_path / "etc/ssh/sshd_config.d"
    folder.mkdir(parents=True)
    (folder / "50-example.conf").write_text(text)
    found = facts_security.ssh(answers(sshd=sshd()), tmp_path)
    assert found["password_for_some"] is some


def test_ssh_that_cannot_be_read(tmp_path: Path) -> None:
    assert facts_security.ssh(answers(), tmp_path) == {"state": "absent"}
    assert facts_security.ssh(answers(sshd=(255, "")), tmp_path) == {"state": "error"}
    assert facts_security.ssh(answers(sshd=(0, "port 22\n")), tmp_path) == {"state": "error"}


# -- fail2ban -----------------------------------------------------------------------------


def jail_text(banned: int, total: int, log: str = "/nowhere/example.log") -> str:
    return (
        "Status for the jail: sshd\n|- Filter\n|  |- Currently failed:\t0\n"
        f"|  `- File list:\t{log}\n`- Actions\n   |- Currently banned:\t{banned}\n"
        f"   |- Total banned:\t{total}\n   `- Banned IP list:\t192.0.2.7 192.0.2.8\n"
    )


def jail(when: int, before: dict[str, Any], banned: int, total: int) -> dict[str, Any]:
    return facts_security.jail(when, before, jail_text(banned, total))


def test_bans_over_time_come_from_the_growth() -> None:
    first = jail(T, {}, 2, 40)
    assert (first["banned"], first["bans_day"], first["bans_week"]) == (2, 0, 0)
    second = jail(T + 3600, first, 3, 45)
    third = jail(T + 2 * DAY, second, 1, 46)
    assert (third["bans_day"], third["bans_week"]) == (1, 6)
    restarted = jail(T + 2 * DAY + 60, third, 4, 6)
    assert restarted["bans_day"] == 3  # 6 counted, 4 of them put back at the start: 2 new
    assert restarted["since"] == T
    later = jail(T + 20 * DAY, restarted, 0, 6)
    assert (later["bans_week"], later["history"]) == (0, [])


def test_addresses_stay_on_the_machine() -> None:
    def runner(argv: list[str]) -> tuple[int, str]:
        if argv[-1] == "status":
            return 0, "Status\n|- Number of jail:\t2\n`- Jail list:\tsshd, --odd\n"
        assert argv == ["fail2ban-client", "status", "sshd"]
        return 0, jail_text(2, 2)

    found = facts_security.fail2ban(T, None, runner)
    assert list(found["jails"]) == ["sshd"]
    assert "192.0.2" not in json.dumps(found)


def test_the_log_of_a_jail(tmp_path: Path) -> None:
    for name, age in (("a", 500), ("b", 100)):
        (tmp_path / name).touch()
        os.utime(tmp_path / name, (T - age, T - age))
    text = jail_text(0, 0, f"{tmp_path}/a {tmp_path}/b relative /nowhere/x")
    assert facts_security.jail(T, {}, text)["log_changed_at"] == T - 100
    journal = jail_text(0, 0).replace("File list", "Journal matches")
    assert facts_security.jail(T, {}, journal)["log_changed_at"] is None


def test_fail2ban_that_does_not_answer() -> None:
    assert facts_security.fail2ban(T, None, answers()) == {"state": "absent"}
    assert facts_security.fail2ban(T, None, answers(fail2ban_client=(255, ""))) == {
        "state": "error"
    }
    assert facts_security.jail(T, {}, "nonsense") == {"state": "error"}


def test_everything_is_in_the_file() -> None:
    found = facts.collect(T, {}, [], answers(), Path("/nowhere"))
    assert set(found["security"]) == {"updates", "firewall", "ssh", "fail2ban"}
    assert all(part == {"state": "absent"} for part in found["security"].values())


# -- the checks ---------------------------------------------------------------------------


def judge(kind: str, part: dict[str, Any], **raw: Any) -> Result:
    return JUDGES[kind][1](raw, part, NOW)


@pytest.mark.parametrize(
    ("waiting_days", "list_days", "status"),
    [
        ([], 0, "healthy"),
        ([1], 0, "healthy"),
        ([0, 3], 0, "degraded"),
        ([8], 0, "failed"),
        ([], 4, "degraded"),
    ],
)
def test_security_updates(waiting_days: list[int], list_days: int, status: str) -> None:
    waiting = {f"p{i}": T - days * DAY for i, days in enumerate(waiting_days)}
    part = {"state": "ok", "waiting": waiting, "fetched_at": T - list_days * DAY}
    result = judge("security_updates", part)
    assert result.status == status
    assert result.metrics["security_updates"] == len(waiting_days)


@pytest.mark.parametrize(
    ("v4", "v6", "has_v6", "status"),
    [
        (True, True, True, "healthy"),
        (True, False, False, "healthy"),
        (True, False, True, "failed"),
        (False, True, True, "failed"),
    ],
)
def test_firewall(v4: bool, v6: bool, has_v6: bool, status: str) -> None:
    part = {"state": "ok", "ipv4": v4, "ipv6": v6, "has_ipv6": has_v6}
    assert judge("firewall", part).status == status


SSH = {"state": "ok", "password": False, "password_for_some": False, "root": "no"}


@pytest.mark.parametrize(
    ("part", "raw", "status"),
    [
        (SSH, {}, "healthy"),
        ({**SSH, "password": True}, {"allow_password_for_some": True}, "failed"),
        ({**SSH, "password_for_some": True}, {}, "degraded"),
        ({**SSH, "password_for_some": True}, {"allow_password_for_some": True}, "healthy"),
        ({**SSH, "root": "key"}, {}, "degraded"),
        ({**SSH, "root": "key"}, {"allow_root_key": True}, "healthy"),
        ({**SSH, "root": "yes"}, {"allow_root_key": True}, "degraded"),
        ({"state": "absent"}, {}, "healthy"),
        ({"state": "ok"}, {}, "unknown"),
    ],
)
def test_ssh(part: dict[str, Any], raw: dict[str, Any], status: str) -> None:
    assert judge("ssh", part, **raw).status == status


JAIL = {
    "state": "ok",
    "banned": 1,
    "bans_day": 2,
    "bans_week": 9,
    "since": T - 9 * DAY,
    "log_changed_at": T - 60,
}


@pytest.mark.parametrize(
    ("jail", "status"),
    [
        (JAIL, "healthy"),
        ({**JAIL, "log_changed_at": None}, "healthy"),
        ({**JAIL, "log_changed_at": T - 3 * DAY}, "degraded"),
        ({**JAIL, "bans_day": 30, "bans_week": 60}, "degraded"),
        ({**JAIL, "bans_day": 30, "bans_week": 210}, "healthy"),
        ({**JAIL, "bans_day": 30, "bans_week": 30, "since": T - DAY}, "healthy"),
        ({"state": "error"}, "unknown"),
        (None, "failed"),
    ],
)
def test_fail2ban(jail: Any, status: str) -> None:
    part = {"state": "ok", "jails": {} if jail is None else {"sshd": jail}}
    assert judge("fail2ban", part, jails=["sshd"]).status == status


def test_fail2ban_that_should_run() -> None:
    for state in ("absent", "error"):
        assert judge("fail2ban", {"state": state}, jails=["sshd"]).status == "failed"


@pytest.mark.parametrize("kind", sorted(JUDGES))
def test_what_was_not_read_is_never_healthy(tmp_path: Path, kind: str) -> None:
    raw = {"jails": ["sshd"]} if kind == "fail2ban" else {}
    path = tmp_path / "facts.json"
    assert SecurityCheck(kind, path).measure(raw, NOW, None).status == "unknown"
    for security in (None, {}, {JUDGES[kind][0]: "odd"}, {JUDGES[kind][0]: {"state": "ok"}}):
        path.write_text(json.dumps({"version": 1, "taken_at": T, "security": security}))
        assert SecurityCheck(kind, path).measure(raw, NOW, None).status != "healthy"


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        ("security_updates", {"warn_days": 9}),
        ("firewall", {"off": True}),
        ("ssh", {"allow_root_key": "yes"}),
        ("fail2ban", {}),
        ("fail2ban", {"jails": ["--help"]}),
    ],
)
def test_wrong_settings_are_refused(tmp_path: Path, kind: str, raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        SecurityCheck(kind, tmp_path / "none").measure(raw, NOW, None)
