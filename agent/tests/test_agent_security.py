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


POLICY = (0, "release v=13,o=Debian,a=stable-security,n=example-security,l=Debian-Security")


def test_an_update_keeps_the_day_it_was_first_seen(tmp_path: Path) -> None:
    lists = tmp_path / "var/lib/apt/lists"
    lists.mkdir(parents=True)
    os.utime(lists, (T - 60, T - 60))
    before = {"waiting": {"libexample1": T - DAY, "gone": T - 9 * DAY, "example-tool": T + 99}}
    good = answers(apt_get=(0, APT), apt_cache=POLICY)
    found = facts_security.updates(T, before, good, tmp_path)
    assert found == {
        "state": "ok",
        "waiting": {"libexample1": T - DAY, "example-tool": T},
        "others": 1,
        "security_archive": True,
        "fetched_at": T - 60,
    }
    # A run that fails in between does not start the days again.
    failed = facts_security.updates(T, found, answers(apt_get=(100, "")), tmp_path)
    assert failed["state"] == "error"
    again = facts_security.updates(T + 60, failed, good, tmp_path)
    assert again["waiting"]["libexample1"] == T - DAY
    assert facts_security.updates(T, None, answers(), tmp_path) == {"state": "absent"}


def test_when_the_lists_were_fetched(tmp_path: Path) -> None:
    good = answers(apt_get=(0, ""), apt_cache=(0, "release a=stable"))
    found = facts_security.updates(T, None, good, tmp_path)
    assert (found["fetched_at"], found["security_archive"]) == (None, False)
    (tmp_path / "var/lib/apt/lists/partial").mkdir(parents=True)
    stamp = tmp_path / "var/lib/apt/periodic/update-success-stamp"
    stamp.parent.mkdir()
    stamp.touch()
    os.utime(stamp, (T - 9 * DAY, T - 9 * DAY))  # the folders changed later: that was no success
    assert facts_security.updates(T, None, good, tmp_path)["fetched_at"] == T - 9 * DAY


# -- firewall -----------------------------------------------------------------------------


def chain(family: str, policy: str, hook: str = "input", name: str = "c") -> dict[str, Any]:
    names = {"family": family, "table": "t", "name": name}
    return {"chain": {**names, "type": "filter", "hook": hook, "prio": 0, "policy": policy}}


def sub(name: str, *rules: list[Any]) -> list[dict[str, Any]]:
    """A chain another one jumps to, with its rules."""
    return [
        {"chain": {"family": "inet", "table": "t", "name": name}},
        *({"rule": {"family": "inet", "table": "t", "chain": name, "expr": e}} for e in rules),
    ]


def rule(family: str, *expr: Any) -> dict[str, Any]:
    return {"rule": {"family": family, "table": "t", "chain": "c", "expr": list(expr)}}


def over(*names: str, op: str = "==") -> dict[str, Any]:
    right: Any = names[0] if len(names) == 1 else {"set": list(names)}
    return {"match": {"op": op, "left": {"meta": {"key": "iifname"}}, "right": right}}


def jump(target: str, kind: str = "jump") -> dict[str, Any]:
    return {kind: {"target": target}}


ACCEPT, DROP, REJECT, RETURN = {"accept": None}, {"drop": None}, {"reject": {}}, {"return": None}
COUNTER = {"counter": {"packets": 0, "bytes": 0}}
SSH_PORT = {
    "match": {"op": "==", "left": {"payload": {"protocol": "tcp", "field": "dport"}}, "right": 22}
}
STATE = {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": "established"}}
NEW = {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": ["new", "established"]}}
ANYWHERE = {
    "match": {
        "op": "==",
        "left": {"payload": {"protocol": "ip", "field": "saddr"}},
        "right": {"prefix": {"addr": "0.0.0.0", "len": 0}},
    }
}


def meta(key: str, right: Any) -> dict[str, Any]:
    return {"match": {"op": "==", "left": {"meta": {"key": key}}, "right": right}}


VMAP = {"vmap": {"key": {"meta": {"key": "iifname"}}, "data": {"set": [["eth1", jump("all")]]}}}
NAMED = {"vmap": {"key": {"meta": {"key": "iifname"}}, "data": "@zones"}}
BASE = chain("inet", "drop")
OPEN = chain("inet", "accept")


@pytest.mark.parametrize(
    ("items", "closed"),
    [
        ([], None),
        ([BASE, rule("inet", over("lo"), ACCEPT), rule("inet", SSH_PORT, ACCEPT)], set()),
        ([chain("ip", "drop")], set()),
        ([chain("ip6", "drop")], None),
        ([OPEN], None),
        ([chain("inet", "drop", hook="forward")], None),
        ([OPEN, rule("inet", COUNTER, REJECT)], set()),
        ([OPEN, rule("inet", over("eth0"), DROP)], None),
        ([BASE, rule("inet", ACCEPT)], None),
        ([BASE, rule("inet", ACCEPT), rule("inet", DROP)], None),
        ([OPEN, chain("inet", "drop", name="other")], set()),
        # Everything over one interface.
        ([BASE, rule("inet", over("eth1"), COUNTER, ACCEPT)], {"eth1"}),
        ([BASE, rule("inet", over("a", "b"), ACCEPT)], {"a, b"}),
        ([BASE, rule("inet", over("x", op="!="), ACCEPT)], {"not x"}),
        ([BASE, rule("inet", over("eth1"), SSH_PORT, ACCEPT)], set()),
        # Chains that jump.
        ([BASE, *sub("all", [ACCEPT]), rule("inet", COUNTER, jump("all"))], None),
        ([BASE, *sub("ssh", [SSH_PORT, ACCEPT]), rule("inet", jump("ssh"))], set()),
        ([BASE, *sub("vpn", [over("vpn0"), ACCEPT]), rule("inet", jump("vpn"))], {"vpn0"}),
        ([BASE, *sub("all", [ACCEPT]), rule("inet", over("eth1"), jump("all"))], {"eth1"}),
        ([BASE, *sub("all", [ACCEPT]), rule("inet", VMAP)], {"eth1"}),
        ([BASE, rule("inet", NAMED)], {"?"}),
        ([BASE, rule("inet", jump("gone"))], None),
        ([OPEN, *sub("no", [STATE, RETURN], [DROP]), rule("inet", jump("no"))], set()),
        # ufw: what is for this machine goes back, only the rest is dropped there.
        ([OPEN, *sub("no", [SSH_PORT, RETURN], [DROP]), rule("inet", jump("no"))], None),
        # firewalld: a chain per zone, one of them trusted.
        (
            [
                OPEN,
                *sub("zones", [over("eth1"), jump("all", "goto")], [jump("public", "goto")]),
                *sub("all", [ACCEPT]),
                *sub("public", [SSH_PORT, ACCEPT], [REJECT]),
                rule("inet", STATE, ACCEPT),
                rule("inet", jump("zones")),
                rule("inet", REJECT),
            ],
            {"eth1"},
        ),
        ([OPEN, rule("inet", RETURN), rule("inet", DROP)], None),
        ([OPEN, *sub("no", [RETURN], [DROP]), rule("inet", jump("no"))], None),
        # Almost everything is accepted.
        ([BASE, rule("inet", meta("nfproto", "ipv4"), ACCEPT)], None),
        ([BASE, rule("inet", meta("nfproto", "ipv6"), ACCEPT)], set()),
        ([BASE, rule("inet", meta("l4proto", {"set": ["tcp", "udp"]}), ACCEPT)], None),
        ([BASE, rule("inet", meta("l4proto", "icmp"), ACCEPT)], set()),
        ([BASE, rule("inet", NEW, ACCEPT)], None),
        ([BASE, rule("inet", STATE, ACCEPT)], set()),
        ([BASE, rule("inet", ANYWHERE, ACCEPT)], None),
        ([BASE, rule("inet", over("eth1"), NEW, ACCEPT)], {"eth1"}),
        ([OPEN, rule("inet", meta("l4proto", "tcp"), DROP)], None),
        ([BASE, {"table": {"family": "inet", "name": "t", "flags": "dormant"}}], None),
        (["odd", {"chain": 1}, {"rule": {"expr": 1}}, {"rule": {"expr": [1]}}], None),
    ],
)
def test_a_firewall_is_on_when_the_rest_is_refused(items: list[Any], closed: Any) -> None:
    assert facts_security.Rules(items).closed("ip") == closed


def test_chains_in_a_circle_end() -> None:
    items = [BASE, *sub("a", [jump("b")]), *sub("b", [jump("a")]), rule("inet", jump("a"))]
    assert facts_security.Rules(items).closed("ip") is None


def test_firewall_facts(tmp_path: Path) -> None:
    on = answers(nft=(0, json.dumps({"nftables": [chain("ip", "drop")]})))
    found = facts_security.firewall(on, tmp_path)
    assert found == {
        "state": "ok",
        "ipv4": True,
        "ipv6": False,
        "has_ipv6": False,
        "open_interfaces": [],
    }
    net = tmp_path / "proc/net"
    net.mkdir(parents=True)
    (net / "if_inet6").write_text("0001 01 80 10 80 lo\n")
    assert facts_security.firewall(on, tmp_path)["has_ipv6"] is False
    (net / "if_inet6").write_text("0001 01 80 10 80 lo\nfe80 02 40 20 80 eth0\n")
    assert facts_security.firewall(on, tmp_path)["has_ipv6"] is True
    (net / "if_inet6").unlink()
    (net / "if_inet6").mkdir()
    assert facts_security.firewall(on, tmp_path)["has_ipv6"] is None
    for bad in ((1, "{}"), (0, "x"), (0, "[]"), (0, "{}")):
        assert facts_security.firewall(answers(nft=bad), tmp_path) == {"state": "error"}
    off = answers(nft=(0, '{"nftables": []}'))
    assert facts_security.firewall(off, tmp_path)["ipv4"] is False
    (net / "ip_tables_names").write_text("filter\n")  # rules nft does not show
    assert facts_security.firewall(off, tmp_path) == {"state": "error"}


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
    (folder.parent / "sshd_config").write_text("Include /etc/ssh/sshd_config.d/*.conf\n")
    found = facts_security.ssh(answers(sshd=sshd()), tmp_path)
    assert found["password_for_some"] is some


def test_every_included_ssh_file_counts(tmp_path: Path) -> None:
    folder = tmp_path / "etc/ssh"
    (folder / "other").mkdir(parents=True)
    main = folder / "sshd_config"
    main.write_text("Match User example\n  Include other/*\n")
    (folder / "other/one").write_text("PasswordAuthentication yes\nPermitRootLogin yes\n")
    found = facts_security.ssh(answers(sshd=sshd()), tmp_path)
    assert (found["password_for_some"], found["root"]) == (True, "yes")
    (folder / "other/one").write_text("PermitRootLogin forced-commands-only\n")
    assert facts_security.ssh(answers(sshd=sshd()), tmp_path)["root"] == "key"
    (folder / "other/folder").mkdir()  # cannot be read as a file
    assert facts_security.ssh(answers(sshd=sshd()), tmp_path) == {"state": "error"}
    main.write_text("Include sshd_config\n")
    assert facts_security.ssh(answers(sshd=sshd()), tmp_path) == {"state": "error"}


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


def jail(
    when: int, before: dict[str, Any], banned: int, total: int, started: int = 1
) -> dict[str, Any]:
    return facts_security.jail(when, before, jail_text(banned, total), started)


def test_bans_over_time_come_from_the_growth() -> None:
    first = jail(T, {}, 2, 40)
    assert (first["banned"], first["bans_day"], first["bans_week"]) == (2, 0, 0)
    second = jail(T + 3600, first, 3, 45)
    third = jail(T + 2 * DAY, second, 1, 46)
    assert (third["bans_day"], third["bans_week"]) == (1, 6)
    # Bans that are put back after a restart are not new ones.
    restarted = jail(T + 2 * DAY + 60, third, 50, 90, started=2)
    assert (restarted["bans_day"], restarted["since"]) == (1, T)
    restarted = jail(T + 2 * DAY + 120, restarted, 50, 92, started=2)
    assert restarted["bans_day"] == 3
    unread = facts_security.jail(T + 2 * DAY + 180, restarted, "", 2)
    assert unread["state"] == "error"
    assert jail(T + 2 * DAY + 240, unread, 50, 92, started=2)["bans_day"] == 3
    later = jail(T + 20 * DAY, restarted, 0, 92, started=2)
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
    gone = facts_security.jail(T, {}, jail_text(0, 0))
    assert (gone["log"], gone["log_changed_at"]) == ("missing", None)
    journal = jail_text(0, 0).replace("File list", "Journal matches")
    assert facts_security.jail(T, {}, journal)["log"] == "journal"


def test_fail2ban_that_does_not_answer() -> None:
    assert facts_security.fail2ban(T, None, answers()) == {"state": "absent"}
    before = {"jails": {"sshd": {"total": 3}}}
    stopped = facts_security.fail2ban(T, before, answers(fail2ban_client=(255, "")))
    assert stopped == {"state": "error", **before}
    assert facts_security.jail(T, {}, "nonsense") == {"state": "error"}


def test_a_part_that_fails_does_not_lose_the_others() -> None:
    odd = json.dumps({"nftables": [{"chain": {"family": ["odd"]}}]})
    before = {"updates": {"waiting": {"example": T}}}
    found = facts_security.collect(T, before, answers(nft=(0, odd)), Path("/nowhere"))
    assert found["firewall"] == {"state": "error"}
    assert found["ssh"] == {"state": "absent"}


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
    part = {
        "state": "ok",
        "waiting": waiting,
        "security_archive": True,
        "fetched_at": T - list_days * DAY,
    }
    result = judge("security_updates", part)
    assert result.status == status
    assert result.metrics["security_updates"] == len(waiting_days)
    assert judge("security_updates", {**part, "security_archive": False}).status == "degraded"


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
    part = {"state": "ok", "ipv4": v4, "ipv6": v6, "has_ipv6": has_v6, "open_interfaces": []}
    assert judge("firewall", part).status == status


def test_an_interface_that_is_open_must_be_declared() -> None:
    part = {"state": "ok", "ipv4": True, "ipv6": True, "open_interfaces": ["vpn0", "eth1"]}
    result = judge("firewall", part, trusted_interfaces=["vpn0"])
    assert (result.status, result.facts["open_interfaces"]) == ("degraded", "eth1")
    assert judge("firewall", part, trusted_interfaces=["vpn0", "eth1"]).status == "healthy"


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
    "log": "file",
    "log_changed_at": T - 60,
}


@pytest.mark.parametrize(
    ("jail", "status"),
    [
        (JAIL, "healthy"),
        ({**JAIL, "log": "journal", "log_changed_at": None}, "healthy"),
        ({**JAIL, "log": "missing", "log_changed_at": None}, "unknown"),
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
        ("firewall", {"trusted_interfaces": "eth0"}),
        ("ssh", {"allow_root_key": "yes"}),
        ("fail2ban", {}),
        ("fail2ban", {"jails": ["--help"]}),
    ],
)
def test_wrong_settings_are_refused(tmp_path: Path, kind: str, raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"."):
        SecurityCheck(kind, tmp_path / "none").measure(raw, NOW, None)
