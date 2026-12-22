"""The security facts that ``mvd-agent-facts`` (:mod:`mvd_agent.facts`) reads as root.

Pending security updates, the firewall, the SSH server's settings and fail2ban. Every program
here only reads, with fixed arguments; the one name that comes from elsewhere, that of a
fail2ban jail, is checked first. Addresses, users and rules stay out of the facts: only
counts, dates and yes or no.

Each part gives a ``state``: ``ok``, ``absent`` (that program is not on this machine) or
``error`` (it is there but gave no usable answer).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

Run = Callable[[list[str]], "tuple[int, str] | None"]

ABSENT: dict[str, Any] = {"state": "absent"}
ERROR: dict[str, Any] = {"state": "error"}
DAY = 86400
MAX_PACKAGES = 500
MAX_JAILS = 20
MAX_LOGS = 50
KEEP_BANS = 7 * DAY
JAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.:-]{0,127}")


def whole(value: Any) -> int | None:
    good = isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63
    return value if good else None


def _table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


# -- updates ------------------------------------------------------------------------------

# What ``apt`` touches when it fetches the package lists.
LISTS = (
    "var/lib/apt/periodic/update-success-stamp",
    "var/lib/apt/lists/partial",
    "var/lib/apt/lists",
)


def security_packages(output: str) -> list[str]:
    """The packages ``apt-get --simulate`` would install from a security archive."""
    found = set()
    for line in output.splitlines():
        words = line.split()
        if len(words) < 3 or words[0] != "Inst" or not PACKAGE.fullmatch(words[1]):
            continue
        # Inst name [old] (new Archive:1/suite, Archive:1/suite-security [amd64])
        origin = line.partition("(")[2].partition(")")[0].lower()
        if "-security" in origin:  # Debian-Security:13/stable-security, .../noble-security
            found.add(words[1])
    return sorted(found)[:MAX_PACKAGES]


def updates(now: float, before: Any, runner: Run, root: Path = Path("/")) -> dict[str, Any]:
    """The waiting security updates, each with when it was first seen."""
    answer = runner(["apt-get", "--simulate", "-o", "Debug::NoLocking=1", "dist-upgrade"])
    if answer is None:
        return ABSENT
    if answer[0] != 0:
        return ERROR
    seen = _table(_table(before).get("waiting"))
    waiting = {}
    for name in security_packages(answer[1]):
        since = whole(seen.get(name))
        waiting[name] = int(now) if since is None or since > now else since
    fetched = [int(t) for t in (_changed(root / name) for name in LISTS) if t is not None]
    return {"state": "ok", "waiting": waiting, "fetched_at": max(fetched, default=None)}


def _changed(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


# -- firewall -----------------------------------------------------------------------------


def firewall(runner: Run, root: Path = Path("/")) -> dict[str, Any]:
    """Whether what nobody allowed is refused on the way in, for IPv4 and IPv6.

    Read from the rules in the kernel, so it does not matter which program made them (ufw,
    firewalld and iptables all end up there), except rules of the old iptables kind.
    """
    # --terse leaves the contents of address lists out.
    answer = runner(["nft", "--json", "--terse", "list", "ruleset"])
    if answer is None:
        return ABSENT
    try:
        items = json.loads(answer[1])["nftables"] if answer[0] == 0 else None
    except (ValueError, KeyError, TypeError):
        items = None
    if not isinstance(items, list):
        return ERROR
    closed = closed_families(items)
    return {
        "state": "ok",
        "ipv4": bool(closed & {"inet", "ip"}),
        "ipv6": bool(closed & {"inet", "ip6"}),
        "has_ipv6": _has_ipv6(root),
    }


def closed_families(items: list[Any]) -> set[str]:
    """The families with an input chain that refuses what no rule accepts."""
    chains: dict[tuple[Any, Any, Any], str] = {}
    verdicts: dict[tuple[Any, Any, Any], str] = {}
    for item in items:
        chain = _table(_table(item).get("chain"))
        if chain.get("hook") == "input" and chain.get("type") == "filter":
            key = (chain.get("family"), chain.get("table"), chain.get("name"))
            chains[key] = str(chain.get("policy"))
        rule = _table(_table(item).get("rule"))
        key = (rule.get("family"), rule.get("table"), rule.get("chain"))
        if key in chains and key not in verdicts:
            verdict = _for_all(rule.get("expr"))
            if verdict is not None:
                verdicts[key] = verdict  # the rules after this one never count
    return {
        str(key[0])
        for key, policy in chains.items()
        if verdicts.get(key, policy) in ("drop", "reject")
    }


def _for_all(expr: Any) -> str | None:
    """The verdict of a rule that holds for every packet; None for any other rule."""
    if not isinstance(expr, list):
        return None
    parts = [key for part in expr for key in _table(part)]
    rest = [part for part in parts if part not in ("counter", "log")]
    return rest[0] if len(rest) == 1 and rest[0] in ("accept", "drop", "reject") else None


def _has_ipv6(root: Path) -> bool:
    """Whether the machine has an IPv6 address besides its own loopback."""
    try:
        lines = (root / "proc/net/if_inet6").read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return False
    return any(line.split()[-1:] != ["lo"] for line in lines if line.strip())


# -- SSH ----------------------------------------------------------------------------------


def ssh(runner: Run, root: Path = Path("/")) -> dict[str, Any]:
    """How the SSH server lets people in, from the settings it says it uses."""
    answer = runner(["sshd", "-T"])
    if answer is None:
        return ABSENT
    settings = dict(
        line.lower().split(" ", 1) for line in answer[1].splitlines() if " " in line.strip()
    )
    if answer[0] != 0 or "passwordauthentication" not in settings:
        return ERROR
    return {
        "state": "ok",
        "password": settings["passwordauthentication"] == "yes"
        or settings.get("kbdinteractiveauthentication") == "yes",
        "password_for_some": _password_in_match(root / "etc/ssh"),
        "root": {"no": "no", "yes": "yes"}.get(settings.get("permitrootlogin", ""), "key"),
    }


def _password_in_match(folder: Path) -> bool:
    """Whether a ``Match`` block, which ``sshd -T`` leaves out, allows a password."""
    for path in (folder / "sshd_config", *sorted(folder.glob("sshd_config.d/*.conf"))):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").lower().splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            words = re.split(r"[\s=]+", line.split("#", 1)[0].strip().replace('"', ""))
            if words[0] == "match":
                inside = words[1:] != ["all"]
            elif (
                inside
                and words[0]
                in (
                    "passwordauthentication",
                    "kbdinteractiveauthentication",
                    "challengeresponseauthentication",
                )
                and words[1:] == ["yes"]
            ):
                return True
    return False


# -- fail2ban -----------------------------------------------------------------------------


def _field(text: str, label: str) -> str | None:
    for line in text.splitlines():
        name, colon, value = line.partition(":")
        if colon and name.lstrip("|`- ").strip() == label:
            return value.strip()
    return None


def _count(text: str, label: str) -> int | None:
    value = _field(text, label)
    return int(value) if value is not None and re.fullmatch(r"\d{1,12}", value) else None


def fail2ban(now: float, before: Any, runner: Run) -> dict[str, Any]:
    """The jails: bans now and over a day and a week, and whether their logs still grow."""
    answer = runner(["fail2ban-client", "status"])
    if answer is None:
        return ABSENT
    names = _field(answer[1], "Jail list")
    if answer[0] != 0 or names is None:
        return ERROR  # not running
    earlier = _table(_table(before).get("jails"))
    jails = {}
    for name in [n.strip() for n in names.split(",") if JAIL.fullmatch(n.strip())][:MAX_JAILS]:
        status = runner(["fail2ban-client", "status", name])
        jails[name] = (
            jail(now, _table(earlier.get(name)), status[1])
            if status is not None and status[0] == 0
            else ERROR
        )
    return {"state": "ok", "jails": jails}


def jail(now: float, before: Mapping[str, Any], text: str) -> dict[str, Any]:
    """One jail. fail2ban counts since its own start, so the bans over time come from the
    growth of that count between two runs, kept as ``[time, bans]`` for a week."""
    banned, total = _count(text, "Currently banned"), _count(text, "Total banned")
    if banned is None or total is None:
        return ERROR
    history = [
        [when, count]
        for when, count in _pairs(before.get("history"))
        if now - KEEP_BANS < when <= now
    ]
    last = whole(before.get("total"))
    since = whole(before.get("since"))
    if last is None or since is None or since > now:
        since, history = int(now), []  # the first time there is nothing to compare with
    else:
        # After a restart fail2ban counts the bans it puts back as new ones; those are not.
        grown = total - last if total >= last else max(total - banned, 0)
        if grown:
            history.append([int(now), grown])
    files = (_field(text, "File list") or "").split()
    return {
        "state": "ok",
        "banned": banned,
        "total": total,
        "since": since,
        "history": history,
        "bans_day": sum(count for when, count in history if when > now - DAY),
        "bans_week": sum(count for _, count in history),
        "log_changed_at": _newest(files),
    }


def _pairs(value: Any) -> Iterable[tuple[int, int]]:
    for pair in value if isinstance(value, list) else ():
        if isinstance(pair, list) and len(pair) == 2:
            when, count = whole(pair[0]), whole(pair[1])
            if when is not None and count is not None:
                yield when, count


def _newest(files: list[str]) -> int | None:
    """When the newest of the logs last changed; None without a file (the journal)."""
    found = [
        changed
        for name in files[:MAX_LOGS]
        if name.startswith("/") and (changed := _changed(Path(name))) is not None
    ]
    return int(max(found)) if found else None


def collect(now: float, before: Any, runner: Run, root: Path = Path("/")) -> dict[str, Any]:
    known = _table(before)
    return {
        "updates": updates(now, known.get("updates"), runner, root),
        "firewall": firewall(runner, root),
        "ssh": ssh(runner, root),
        "fail2ban": fail2ban(now, known.get("fail2ban"), runner),
    }
