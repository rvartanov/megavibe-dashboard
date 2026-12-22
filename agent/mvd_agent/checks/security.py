"""Check types ``security_updates``, ``firewall``, ``ssh`` and ``fail2ban``.

What a machine should have according to the security baseline. All four judge the file of
``mvd-agent-facts``; nothing here runs a program. What is asked for but not there (no firewall,
no fail2ban) is ``failed``; what could not be read is ``unknown``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks import facts_file
from mvd_agent.checks.result import (
    Fact,
    Previous,
    Result,
    not_available,
    only,
    positive,
    rising,
)
from mvd_agent.facts import DEFAULT_OUT
from mvd_agent.facts_security import DAY, INTERFACE, JAIL, MAX_JAILS, whole

Judge = Callable[[Mapping[str, Any], Mapping[str, Any], datetime], Result]


def _unknown(en: str, nl: str) -> Result:
    return Result("unknown", en, nl, facts={"error": "not_read"})


def _flag(raw: Mapping[str, Any], name: str) -> bool:
    value = raw.get(name, False)
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _days(seconds: float) -> float:
    return round(max(seconds, 0) / DAY, 1)


# -- security updates ---------------------------------------------------------------------


def security_updates(raw: Mapping[str, Any], part: Mapping[str, Any], now: datetime) -> Result:
    only(raw, {"warn_days", "fail_days", "max_list_age_days"})
    warn, fail = rising(raw, ("warn_days", 2), ("fail_days", 7))
    max_age = positive(raw, "max_list_age_days", 3)
    if part.get("state") == "absent":
        return _unknown(
            "Updates are only read on Debian and Ubuntu",
            "Updates worden alleen op Debian en Ubuntu gelezen",
        )
    waiting, fetched = part.get("waiting"), whole(part.get("fetched_at"))
    if part.get("state") != "ok" or not isinstance(waiting, Mapping) or fetched is None:
        return _unknown("The updates could not be read", "De updates zijn niet te lezen")
    if part.get("security_archive") is not True:
        return Result(
            "degraded",
            "No archive with security updates is set up",
            "Er is geen bron met beveiligingsupdates ingesteld",
        )
    since = [s for s in map(whole, waiting.values()) if s is not None]
    oldest = _days(now.timestamp() - min(since)) if since else 0.0
    list_age = _days(now.timestamp() - fetched)
    metrics = {
        "security_updates": float(len(waiting)),
        "waiting_days": oldest,
        "list_age_days": list_age,
        "other_updates": float(whole(part.get("others")) or 0),
    }
    count = len(waiting)
    if count and oldest >= warn:
        return Result(
            "failed" if oldest >= fail else "degraded",
            f"Security updates waiting for {oldest:.0f} days ({count})",
            f"Beveiligingsupdates wachten al {oldest:.0f} dagen ({count})",
            metrics,
        )
    if list_age > max_age:
        return Result(
            "degraded",
            f"Not looked for updates for {list_age:.0f} days",
            f"Al {list_age:.0f} dagen niet naar updates gekeken",
            metrics,
        )
    if count:
        return Result(
            "healthy",
            f"New security updates ({count})",
            f"Nieuwe beveiligingsupdates ({count})",
            metrics,
        )
    return Result("healthy", "Up to date", "Bijgewerkt", metrics)


# -- firewall -----------------------------------------------------------------------------


def firewall(raw: Mapping[str, Any], part: Mapping[str, Any], now: datetime) -> Result:
    only(raw, {"trusted_interfaces"})
    trusted = raw.get("trusted_interfaces", [])
    if not isinstance(trusted, list) or not all(
        isinstance(n, str) and INTERFACE.fullmatch(n) for n in trusted
    ):
        raise ValueError("trusted_interfaces must be a list of interface names")
    if part.get("state") == "absent":
        return _unknown(
            "Not measured: the program nft is not installed",
            "Niet gemeten: het programma nft is niet geïnstalleerd",
        )
    if part.get("state") != "ok":
        return _unknown("The firewall could not be read", "De firewall is niet te lezen")
    v4, v6 = part.get("ipv4") is True, part.get("ipv6") is True
    has_v6 = part.get("has_ipv6") is not False
    facts: dict[str, Fact] = {"ipv4": v4, "ipv6": v6, "has_ipv6": has_v6}
    if not v4:
        return Result("failed", "The firewall is off", "De firewall staat uit", facts=facts)
    if has_v6 and not v6:
        return Result(
            "failed",
            "The firewall is off for IPv6",
            "De firewall staat uit voor IPv6",
            facts=facts,
        )
    found = part.get("open_interfaces")
    if not isinstance(found, list):
        return _unknown("The firewall could not be read", "De firewall is niet te lezen")
    wide = [str(name) for name in found if name not in trusted]
    if wide:
        listed = ", ".join(wide[:3])
        facts["open_interfaces"] = ", ".join(wide)[:200]
        return Result(
            "degraded",
            f"The firewall lets everything in over {listed}",
            f"De firewall laat alles binnen via {listed}",
            facts=facts,
        )
    return Result("healthy", "The firewall is on", "De firewall staat aan", facts=facts)


# -- SSH ----------------------------------------------------------------------------------


def ssh(raw: Mapping[str, Any], part: Mapping[str, Any], now: datetime) -> Result:
    only(raw, {"allow_password_for_some", "allow_root_key"})
    some_allowed = _flag(raw, "allow_password_for_some")
    root_key_allowed = _flag(raw, "allow_root_key")
    if part.get("state") == "absent":
        return not_available(
            "Not available: this machine has no SSH server",
            "Niet beschikbaar: deze machine heeft geen SSH-server",
        )
    root = part.get("root")
    if part.get("state") != "ok" or root not in ("no", "key", "yes"):
        return _unknown(
            "The SSH settings could not be read", "De SSH-instellingen zijn niet te lezen"
        )
    password = part.get("password") is not False
    some = part.get("password_for_some") is not False
    facts: dict[str, Fact] = {"password": password, "password_for_some": some, "root": root}
    if password:
        return Result(
            "failed",
            "SSH accepts a password",
            "SSH accepteert een wachtwoord",
            facts=facts,
        )
    if some and not some_allowed:
        return Result(
            "degraded",
            "SSH accepts a password for some users or addresses",
            "SSH accepteert een wachtwoord voor sommige gebruikers of adressen",
            facts=facts,
        )
    if root == "yes" or (root == "key" and not root_key_allowed):
        return Result(
            "degraded",
            "SSH lets root sign in",
            "SSH laat root inloggen",
            facts=facts,
        )
    return (
        Result(
            "healthy",
            "SSH accepts keys only",
            "SSH accepteert alleen sleutels",
            facts=facts,
        )
        if not some
        else Result(
            "healthy",
            "SSH accepts keys, and a password only where allowed",
            "SSH accepteert sleutels, en een wachtwoord alleen waar dat mag",
            facts=facts,
        )
    )


# -- fail2ban -----------------------------------------------------------------------------


def _jails(raw: Mapping[str, Any]) -> list[str]:
    names = raw.get("jails")
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= MAX_JAILS
        or not all(isinstance(n, str) and JAIL.fullmatch(n) for n in names)
    ):
        raise ValueError(f"jails must be a list of 1 to {MAX_JAILS} names")
    return names


def _jumped(jail: Mapping[str, Any], now: datetime, least: float, factor: float) -> bool:
    """Many more bans in a day than on an average day of the week before it."""
    day, week = whole(jail.get("bans_day")) or 0, whole(jail.get("bans_week")) or 0
    since = whole(jail.get("since"))
    if day < least or since is None:
        return False
    days_before = min((now.timestamp() - since) / DAY, 7) - 1
    return days_before >= 1 and day > factor * (week - day) / days_before


def fail2ban(raw: Mapping[str, Any], part: Mapping[str, Any], now: datetime) -> Result:
    only(raw, {"jails", "jump_least", "jump_factor", "max_log_quiet_hours"})
    expected = _jails(raw)
    least = positive(raw, "jump_least", 20)
    factor = positive(raw, "jump_factor", 3)
    quiet = positive(raw, "max_log_quiet_hours", 48) * 3600
    found = part.get("jails")
    if part.get("state") != "ok" or not isinstance(found, Mapping):
        absent = part.get("state") == "absent"
        return Result(
            "failed",
            "fail2ban is not installed" if absent else "fail2ban is not running",
            "fail2ban is niet geïnstalleerd" if absent else "fail2ban loopt niet",
        )
    metrics: dict[str, float] = {}
    missing: list[str] = []
    unread: list[str] = []
    silent: list[str] = []
    lost: list[str] = []
    jumped: list[str] = []
    for name in expected:
        jail = found.get(name)
        if not isinstance(jail, Mapping):
            missing.append(name)
            continue
        numbers = [whole(jail.get(k)) for k in ("banned", "bans_week")]
        if jail.get("state") != "ok" or None in numbers:
            unread.append(name)
            continue
        metrics[f"{name}.banned"] = float(numbers[0] or 0)
        metrics[f"{name}.bans_7d"] = float(numbers[1] or 0)
        if jail.get("log") not in ("file", "journal"):
            lost.append(name)
        changed = whole(jail.get("log_changed_at"))
        if changed is not None and now.timestamp() - changed > quiet:
            silent.append(name)
        if _jumped(jail, now, least, factor):
            jumped.append(name)
    for names, status, en, nl in (
        (missing, "failed", "fail2ban does not guard", "fail2ban bewaakt dit niet"),
        (unread, "unknown", "fail2ban gives no numbers for", "fail2ban geeft geen cijfers voor"),
        (
            lost,
            "unknown",
            "The log fail2ban reads cannot be found",
            "Het log dat fail2ban leest is niet te vinden",
        ),
        (
            silent,
            "degraded",
            "The log fail2ban reads stopped growing",
            "Het log dat fail2ban leest groeit niet meer",
        ),
        (jumped, "degraded", "Many more bans than usual", "Veel meer blokkades dan anders"),
    ):
        if names:
            listed = ", ".join(names[:3])
            return Result(status, f"{en}: {listed}", f"{nl}: {listed}", metrics)
    now_banned = int(sum(v for k, v in metrics.items() if k.endswith(".banned")))
    return Result(
        "healthy",
        f"fail2ban runs ({now_banned} blocked now)",
        f"fail2ban loopt (nu {now_banned} geblokkeerd)",
        metrics,
    )


# -- the checks ---------------------------------------------------------------------------

JUDGES: dict[str, tuple[str, Judge]] = {
    "security_updates": ("updates", security_updates),
    "firewall": ("firewall", firewall),
    "ssh": ("ssh", ssh),
    "fail2ban": ("fail2ban", fail2ban),
}


@dataclass(frozen=True)
class SecurityCheck:
    kind: str
    facts: Path = DEFAULT_OUT

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        key, judge = JUDGES[self.kind]
        judge(raw, {}, now)  # wrong settings are an error, also when nothing can be read
        try:
            security = facts_file.read(self.facts, now).get("security")
        except facts_file.FactsError as exc:
            return exc.result()
        part = security.get(key) if isinstance(security, dict) else None
        if not isinstance(part, dict):
            return _unknown("Not measured on this machine", "Niet gemeten op deze machine")
        return judge(raw, part, now)
