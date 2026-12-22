"""The security facts that ``mvd-agent-facts`` (:mod:`mvd_agent.facts`) reads as root.

Pending security updates, the firewall, the SSH server's settings and fail2ban. Every program
here only reads, with fixed arguments; the one name that comes from elsewhere, that of a
fail2ban jail, is checked first. Addresses, users and rules stay out of the facts: only
counts, dates and yes or no.

Each part gives a ``state``: ``ok``, ``absent`` (that program is not on this machine) or
``error`` (it is there but gave no usable answer).
"""

from __future__ import annotations

import glob
import json
import re
import shlex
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
MAX_INTERFACES = 10
KEEP_BANS = 7 * DAY
INTERFACE = re.compile(r"[A-Za-z0-9_.*@-]{1,16}")
JAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.:-]{0,127}")


def whole(value: Any) -> int | None:
    good = isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63
    return value if good else None


def _table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


# -- updates ------------------------------------------------------------------------------

# When the package lists were last fetched. The first is written only after a success, but not on
# every system; without it the newest of the others counts. Not ``lists/partial``: that folder
# changes when fetching fails, too.
FETCHED = "var/lib/apt/periodic/update-success-stamp"
FETCHED_PERHAPS = (
    "var/lib/apt/periodic/update-stamp",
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
    """The waiting security updates, each with when it was first seen; held ones too."""
    seen = _table(_table(before).get("waiting"))
    # A run that fails must not forget since when an update waits.
    failed = {**ERROR, "waiting": seen}
    answer = runner(
        [
            "apt-get",
            "--simulate",
            "--ignore-hold",
            "-o",
            "Debug::NoLocking=1",
            "-o",
            "APT::Get::Always-Include-Phased-Updates=true",
            "dist-upgrade",
        ]
    )
    if answer is None:
        return ABSENT
    policy = runner(["apt-cache", "policy"])
    if answer[0] != 0 or policy is None or policy[0] != 0:
        return failed
    names = security_packages(answer[1])
    waiting = {}
    for name in names:
        since = whole(seen.get(name))
        waiting[name] = int(now) if since is None or since > now else since
    fetched = _changed(root / FETCHED)
    if fetched is None:
        perhaps = [t for t in (_changed(root / name) for name in FETCHED_PERHAPS) if t is not None]
        fetched = max(perhaps, default=None)
    every = sum(line.startswith("Inst ") for line in answer[1].splitlines())
    return {
        "state": "ok",
        "waiting": waiting,
        "others": max(every - len(names), 0),
        "security_archive": "-security" in policy[1].lower(),
        "fetched_at": None if fetched is None else int(fetched),
    }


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
    rules = Rules(items)
    ipv4, ipv6 = rules.closed("ip"), rules.closed("ip6")
    if ipv4 is None and _old_iptables(root):
        return ERROR  # there are rules, but not where they can be read
    return {
        "state": "ok",
        "ipv4": ipv4 is not None,
        "ipv6": ipv6 is not None,
        "has_ipv6": _has_ipv6(root),
        # Where everything may come in, for example the network card of a private network.
        "open_interfaces": sorted((ipv4 or set()) | (ipv6 or set()))[:MAX_INTERFACES],
    }


ACCEPT, REFUSE, GO_ON, UNCLEAR = "accept", "refuse", "go on", "unclear"
FINAL = {"accept": ACCEPT, "drop": REFUSE, "reject": REFUSE, "return": GO_ON}


class Rules:
    """The rules as ``nft --json`` gives them, and what happens to a packet no rule names."""

    def __init__(self, items: list[Any]) -> None:
        self.chains: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
        self.rules: dict[tuple[Any, Any, Any], list[list[Any]]] = {}
        asleep = set()
        for item in items:
            table = _table(_table(item).get("table"))
            if "dormant" in str(table.get("flags", "")):
                asleep.add((table.get("family"), table.get("name")))
            chain = _table(_table(item).get("chain"))
            if chain:
                self.chains[self._key(chain, "name")] = chain
            rule = _table(_table(item).get("rule"))
            if isinstance(rule.get("expr"), list):
                self.rules.setdefault(self._key(rule, "chain"), []).append(rule["expr"])
        for key in [k for k in self.chains if k[:2] in asleep]:
            del self.chains[key]

    @staticmethod
    def _key(item: Mapping[str, Any], name: str) -> tuple[Any, Any, Any]:
        return item.get("family"), item.get("table"), item.get(name)

    def closed(self, family: str) -> set[str] | None:
        """None when nothing refuses the rest; otherwise the interfaces that are open anyway."""
        for key, chain in self.chains.items():
            if key[0] not in (family, "inet"):
                continue
            if chain.get("hook") != "input" or chain.get("type") != "filter":
                continue
            open_to: set[str] = set()
            end = self._walk(key, open_to, 0, family)
            if end == GO_ON:
                end = FINAL.get(str(chain.get("policy")), ACCEPT)
            if end == REFUSE:
                return open_to  # refusing is final, whatever another chain accepts
        return None

    def _walk(self, key: tuple[Any, Any, Any], open_to: set[str], depth: int, family: str) -> str:
        """Where a packet that matches no condition ends in this chain."""
        if key not in self.chains or depth > 32:
            return UNCLEAR
        some_return = False
        for expr in self.rules.get(key, []):
            parts = [part for part in expr if isinstance(part, dict)]
            parts = [p for p in parts if not set(p) <= {"counter", "log", "comment"}]
            if not parts:
                continue
            *conditions, last = parts
            # Almost everything: enough to be open, not enough to be closed.
            narrow = [c for c in conditions if not _broad(c, family)]
            interfaces = [self._interface(c) for c in narrow]
            if None in interfaces:
                # About a port, an address or a state, not about everything. But what goes back
                # here is not refused further on in this chain (ufw does this); an answer to
                # the machine's own traffic is always welcome and does not count.
                if "return" in last and depth and not any(_by_state(c) for c in conditions):
                    some_return = True
                continue
            for name, verdict in self._verdicts(last):
                names = {n for n in (*interfaces, name) if n}
                inner: set[str] = set()
                end = self._follow(key, verdict, inner, depth, family)
                open_to |= inner
                if names:  # only what comes in there
                    if end in (ACCEPT, UNCLEAR):
                        open_to |= names - {"lo"}
                    continue
                if len(narrow) < len(conditions) and end != ACCEPT:
                    continue
                if end == REFUSE and some_return:
                    return GO_ON
                if end != GO_ON:
                    return end
                if "goto" in verdict or "return" in verdict:
                    return GO_ON
        return GO_ON

    def _follow(
        self,
        key: tuple[Any, Any, Any],
        verdict: Mapping[str, Any],
        open_to: set[str],
        depth: int,
        family: str,
    ) -> str:
        for kind in ("jump", "goto"):
            if kind in verdict:
                target = _table(verdict[kind]).get("target")
                return self._walk((key[0], key[1], target), open_to, depth + 1, family)
        return next((FINAL[kind] for kind in verdict if kind in FINAL), GO_ON)

    @staticmethod
    def _verdicts(last: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        """The verdicts at the end of a rule, each with the interface it is for (or "")."""
        if "vmap" not in last:
            return [("", dict(last))]
        table = _table(last["vmap"])
        if not _by_interface(table.get("key")):
            return []  # by state or port
        pairs = _table(table.get("data")).get("set")
        found = []
        for pair in pairs if isinstance(pairs, list) else []:
            if isinstance(pair, list) and len(pair) == 2:
                found.append((_name(pair[0]), _table(pair[1])))
        return found or [("?", {"accept": None})]  # a named map: not known, so say so

    @staticmethod
    def _interface(condition: Mapping[str, Any]) -> str | None:
        """The interface a condition is about; None for a condition about something else."""
        match = _table(condition.get("match"))
        if not _by_interface(match.get("left")):
            return None
        name = _name(match.get("right"))
        return name if match.get("op") in ("==", "in") else f"not {name}"


def _by_interface(value: Any) -> bool:
    return _table(_table(value).get("meta")).get("key") in ("iif", "iifname")


def _broad(condition: Mapping[str, Any], family: str) -> bool:
    """A condition that new traffic from anywhere meets: any new connection, all of TCP or of
    this IP version, or every address."""
    match = _table(condition.get("match"))
    left, right = _table(match.get("left")), match.get("right")
    if match.get("op") not in ("==", "in"):
        return False
    values = right.get("set") if isinstance(right, dict) and "set" in right else right
    values = values if isinstance(values, list) else [values]
    if _by_state(condition):
        return "new" in values
    key = _table(left.get("meta")).get("key")
    if key == "nfproto":
        return ("ipv6" if family == "ip6" else "ipv4") in values
    if key == "l4proto":
        return "tcp" in values
    return any(_table(_table(v).get("prefix")).get("len") == 0 for v in values)


def _by_state(condition: Mapping[str, Any]) -> bool:
    left = _table(_table(condition.get("match")).get("left"))
    return _table(left.get("ct")).get("key") == "state"


def _name(value: Any) -> str:
    if isinstance(value, dict) and isinstance(value.get("set"), list):
        return ", ".join(_name(v) for v in value["set"])[:64]
    good = isinstance(value, str) and INTERFACE.fullmatch(value)
    return str(value) if good else "?"


def _old_iptables(root: Path) -> bool:
    try:
        return bool((root / "proc/net/ip_tables_names").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return False


def _has_ipv6(root: Path) -> bool | None:
    """Whether the machine has an IPv6 address besides its own loopback; None: not known."""
    try:
        lines = (root / "proc/net/if_inet6").read_text(encoding="ascii").splitlines()
    except FileNotFoundError:
        return False  # the kernel has no IPv6
    except (OSError, ValueError):
        return None
    return any(line.split()[-1:] != ["lo"] for line in lines if line.strip())


# -- SSH ----------------------------------------------------------------------------------


ROOT = ("no", "key", "yes")
PASSWORD_KEYS = (
    "passwordauthentication",
    "kbdinteractiveauthentication",
    "challengeresponseauthentication",
)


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
    try:
        some = _in_match(root)
    except (OSError, ValueError):
        return ERROR
    return {
        "state": "ok",
        "password": settings["passwordauthentication"] == "yes"
        or settings.get("kbdinteractiveauthentication") == "yes",
        "password_for_some": "password" in some,
        "root": max(
            [
                {"no": "no", "yes": "yes"}.get(settings.get("permitrootlogin", ""), "key"),
                *(some - {"password"}),
            ],
            key=ROOT.index,
        ),
    }


def _in_match(root: Path) -> set[str]:
    """What the ``Match`` blocks, which ``sshd -T`` leaves out, allow: ``password``, and
    ``key`` or ``yes`` for root. Follows ``Include``; raises when a file cannot be read."""
    found: set[str] = set()
    files = 0

    def scan(path: Path, inside: bool, depth: int) -> None:
        nonlocal files
        files += 1
        if depth > 16 or files > 200:
            raise ValueError("too many files")
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            words = shlex.split(line.replace("=", " ", 1), comments=True)
            if not words:
                continue
            key, values = words[0].lower(), words[1:]
            value = values[0].lower() if values else ""
            if key == "match":
                inside = [v.lower() for v in values] != ["all"]
            elif key == "include":
                for pattern in values:
                    inner = pattern if pattern.startswith("/") else f"/etc/ssh/{pattern}"
                    for name in sorted(glob.glob(str(root) + inner)):
                        scan(Path(name), inside, depth + 1)
            elif inside and key in PASSWORD_KEYS and value == "yes":
                found.add("password")
            elif inside and key == "permitrootlogin" and value != "no":
                found.add("yes" if value == "yes" else "key")

    main = root / "etc/ssh/sshd_config"
    if main.exists():
        scan(main, False, 0)
    return found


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


def fail2ban(now: float, before: Any, runner: Run, root: Path = Path("/")) -> dict[str, Any]:
    """The jails: bans now and over a day and a week, and whether their logs still grow."""
    answer = runner(["fail2ban-client", "status"])
    if answer is None:
        return ABSENT
    names = _field(answer[1], "Jail list")
    earlier = _table(_table(before).get("jails"))
    if answer[0] != 0 or names is None:
        return {**ERROR, "jails": earlier}  # not running; keep the bans of the week
    # The socket is made anew when fail2ban starts, and with it the count of bans.
    socket = _changed(root / "run/fail2ban/fail2ban.sock")
    started = None if socket is None else int(socket)
    jails = {}
    for name in [n.strip() for n in names.split(",") if JAIL.fullmatch(n.strip())][:MAX_JAILS]:
        status = runner(["fail2ban-client", "status", name])
        known = _table(earlier.get(name))
        text = status[1] if status is not None and status[0] == 0 else ""
        jails[name] = jail(now, known, text, started)
    return {"state": "ok", "jails": jails}


def jail(
    now: float, before: Mapping[str, Any], text: str, started: int | None = None
) -> dict[str, Any]:
    """One jail. fail2ban counts since its own start, so the bans over time come from the
    growth of that count between two runs, kept as ``[time, bans]`` for a week."""
    banned, total = _count(text, "Currently banned"), _count(text, "Total banned")
    if banned is None or total is None:
        return {**before, **ERROR}
    history = [
        [when, count]
        for when, count in _pairs(before.get("history"))
        if now - KEEP_BANS < when <= now
    ]
    last = whole(before.get("total"))
    since = whole(before.get("since"))
    if last is None or since is None or since > now:
        since, history = int(now), []  # the first time there is nothing to compare with
    elif before.get("started") == started and total > last:
        history.append([int(now), total - last])
    # After a restart the count starts again, with the bans fail2ban puts back in it: which of
    # them are new is not known, so that run only gives a new starting point.
    files = (_field(text, "File list") or "").split()
    return {
        "state": "ok",
        "banned": banned,
        "total": total,
        "started": started,
        "since": since,
        "history": history,
        "bans_day": sum(count for when, count in history if when > now - DAY),
        "bans_week": sum(count for _, count in history),
        "log": ("file" if (changed := _newest(files)) else "missing") if files else "journal",
        "log_changed_at": changed if files else None,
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
    parts: dict[str, Callable[[], dict[str, Any]]] = {
        "updates": lambda: updates(now, known.get("updates"), runner, root),
        "firewall": lambda: firewall(runner, root),
        "ssh": lambda: ssh(runner, root),
        "fail2ban": lambda: fail2ban(now, known.get("fail2ban"), runner, root),
    }
    found = {}
    for name, read in parts.items():
        try:
            found[name] = read()
        except Exception:  # noqa: BLE001 - one part that fails must not lose the others
            found[name] = {**_table(known.get(name)), **ERROR}
    return found
