"""Monitor type `github`: how a repository at GitHub is doing (ADR 0008: a line and a link,
never a copy of GitHub's own screens).

It looks at three things, only reading:

- the default branch: the last finished run of each active workflow that runs on a push. A run
  that somebody started by hand there counts too;
- open pull requests that stay behind: untouched for a day while a check fails or the branch
  conflicts, or untouched for ``stale_days``. One that somebody is working on is left alone;
- open secret alerts and open dependency alerts, as yes or no. Which ones is only for who may
  read the repository: :func:`open_alerts` asks that at the moment such a person looks, and
  nothing of it is kept.

This module knows what to ask and what the answers mean. How GitHub is reached is not its
business: the app hands it a ``Connect`` (the security domain's GitHub App), which gives a
read-only :class:`Connection` for one repository.

Settings: repository (``owner/name``, required), stale_days (14), timeout_seconds (30), and
accepted_alerts: known advisories that count no longer until a day, ``GHSA-xxxx-xxxx-xxxx
2027-02-01`` each. Any other alert still counts, and from that day this one does again.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors.common import Field, result, setting_int, timeout, timeout_field
from mvd.monitoring.registry import Check

TYPE = "github"
SETTINGS = frozenset({"repository", "stale_days", "timeout_seconds", "accepted_alerts"})
FIELDS = (
    Field("repository", "text", required=True),
    Field("stale_days", "int", default=14, minimum=2, maximum=365),
    Field("accepted_alerts", "list"),
    timeout_field(30.0),
)
# Several requests per look: more often is no use and costs GitHub's limit per hour.
MIN_INTERVAL = 300
STUCK_AFTER = timedelta(days=1)
# Pull requests looked at one by one in a single run, longest untouched first.
MAX_LOOKUPS = 20
# Alerts of one kind shown to a person, the most serious of the newest hundred.
MAX_ALERTS = 20
MOST_ASKED = 100
MAX_ALERT_TEXT = 300
SEVERITIES = ("critical", "high", "medium", "low")

FAILING = frozenset({"failure", "timed_out", "startup_failure"})
WORKING = frozenset({"success", "neutral"})

_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")
_GHSA = re.compile(r"GHSA(?:-[0-9a-z]{4}){3}")
_SHA = re.compile(r"[0-9a-f]{40,64}")


class NoConnection(Exception):
    """GitHub cannot be asked about this repository. ``code`` says why (:data:`REASONS`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Connection(Protocol):
    def get(self, path: str) -> tuple[int, Any]:
        """One read below the repository's own address: the status code and the JSON."""

    def permits(self, permission: str) -> bool:
        """Whether this connection may read that part of the repository."""


# A repository and the seconds the whole look may take.
Connect = Callable[[str, float], AbstractContextManager[Connection]]

REASONS: dict[str, tuple[str, str]] = {
    "github_slow": ("GitHub answers too slowly.", "GitHub antwoordt te traag."),
    "github_not_set_up": (
        "GitHub is not set up: Settings, GitHub.",
        "GitHub is niet ingesteld: Instellingen, GitHub.",
    ),
    "github_settings_invalid": (
        "The GitHub App settings do not work: Settings, GitHub.",
        "De instellingen van de GitHub-App werken niet: Instellingen, GitHub.",
    ),
    "github_not_installed": (
        "The GitHub App is not installed on this repository.",
        "De GitHub-App is niet geïnstalleerd op deze repository.",
    ),
    "github_app_refused": (
        "GitHub refuses the App: check its ID and key.",
        "GitHub weigert de App: controleer het ID en de sleutel.",
    ),
    "github_moved": (
        "The repository has a new name or owner.",
        "De repository heeft een nieuwe naam of eigenaar.",
    ),
    "github_suspended": (
        "The GitHub App is suspended at GitHub.",
        "De GitHub-App is bij GitHub stilgezet.",
    ),
    "github_no_permission": (
        "The GitHub App may not read builds and pull requests.",
        "De GitHub-App mag builds en pull requests niet lezen.",
    ),
}
NO_ANSWER = ("GitHub gave no usable answer.", "GitHub gaf geen bruikbaar antwoord.")


def _repository(check: Check) -> str:
    value = check.settings.get("repository")
    if not isinstance(value, str) or not _REPOSITORY.fullmatch(value) or value.endswith(".git"):
        raise ValueError(f"check {check.id}: repository must be owner/name")
    return value


def accepted(check: Check) -> dict[str, date]:
    """The advisories somebody accepted for now, each with the day it counts again."""
    entries = check.settings.get("accepted_alerts", [])
    found: dict[str, date] = {}
    for entry in entries if isinstance(entries, list) else [entries]:
        words = entry.split() if isinstance(entry, str) else []
        try:
            advisory, day = words
            if not _GHSA.fullmatch(advisory):
                raise ValueError(advisory)
            found[advisory] = date.fromisoformat(day)
        except ValueError:
            raise ValueError(
                f"check {check.id}: accepted_alerts takes an advisory and a day each,"
                " like 'GHSA-xxxx-xxxx-xxxx 2027-02-01'"
            ) from None
    return found


def _accepted_now(check: Check, now: datetime) -> dict[str, date]:
    today = now.astimezone(UTC).date()
    return {advisory: day for advisory, day in accepted(check).items() if today < day}


def link(check: Check) -> str | None:
    """Where a person looks further."""
    try:
        return f"https://github.com/{_repository(check)}" if check.type == TYPE else None
    except ValueError:  # a list from elsewhere may hold a wrong name; the check itself says so
        return None


def validate(check: Check) -> None:
    _repository(check)
    unknown = sorted(set(check.settings) - SETTINGS)
    if unknown:
        raise ValueError(f"check {check.id}: unknown setting {unknown[0]!r}")
    if setting_int(check, "stale_days", 14) < 2:
        raise ValueError(f"check {check.id}: stale_days must be 2 or more")
    if check.interval_seconds < MIN_INTERVAL:
        raise ValueError(f"check {check.id}: interval_seconds must be {MIN_INTERVAL} or more")
    accepted(check)
    timeout(check)


class _Look:
    """The questions of one run."""

    def __init__(self, connection: Connection, now: datetime) -> None:
        self._connection = connection
        self._now = now

    def _read(self, path: str) -> Any:
        code, data = self._connection.get(path)
        if code != 200:
            raise NoConnection("github_unavailable")
        return data

    def workflows(self) -> dict[str, int]:
        """How many workflows ever finished on a push to the default branch, and how many of
        them failed the last time, on a push or started by hand. A run that is going, was
        cancelled or skipped, says nothing: the one before it counts. What only ever runs by
        hand is a chore and no build of the branch, so it stays out."""
        branch = quote(self._read("")["default_branch"], safe="")
        counts = {"finished": 0, "failing": 0}
        for workflow in self._read("/actions/workflows?per_page=100")["workflows"]:
            if workflow["state"] != "active":
                continue
            number = int(workflow["id"])
            pushed = self._last_run(number, branch, "push")
            if pushed is None:
                continue
            by_hand = self._last_run(number, branch, "workflow_dispatch")
            _, conclusion = max(pushed, by_hand or pushed)
            counts["finished"] += 1
            counts["failing"] += conclusion in FAILING
        return counts

    def _last_run(self, workflow: int, branch: str, event: str) -> tuple[datetime, str] | None:
        """When the last run that says something began, and how it ended."""
        runs = self._read(
            f"/actions/workflows/{workflow}/runs"
            f"?branch={branch}&event={event}&status=completed&per_page=30"
        )["workflow_runs"]
        for run in runs:  # newest first
            if run["conclusion"] in FAILING | WORKING:
                return datetime.fromisoformat(run["created_at"]), run["conclusion"]
        return None

    def pull_requests(self, stale_days: int) -> dict[str, int]:
        """The open pull requests that stay behind, each counted once."""
        counts = {"open": 0, "failing": 0, "conflicting": 0, "stale": 0, "not_looked_at": 0}
        lookups = 0
        for pull in self._read("/pulls?state=open&sort=updated&direction=asc&per_page=100"):
            counts["open"] += 1
            idle = self._now - datetime.fromisoformat(pull["updated_at"])
            if idle >= timedelta(days=stale_days):
                counts["stale"] += 1
            elif idle >= STUCK_AFTER:
                if lookups == MAX_LOOKUPS:
                    counts["not_looked_at"] += 1
                    continue
                lookups += 1
                why = self._stuck(int(pull["number"]), str(pull["head"]["sha"]))
                if why:
                    counts[why] += 1
        return counts

    def _stuck(self, number: int, sha: str) -> str | None:
        # ``mergeable`` is null while GitHub works it out: then the next run will know.
        if self._read(f"/pulls/{number}")["mergeable"] is False:
            return "conflicting"
        if not _SHA.fullmatch(sha):
            raise ValueError("not a commit")
        checks = self._read(f"/commits/{sha}/check-runs?per_page=100")["check_runs"]
        return "failing" if any(c["conclusion"] in FAILING for c in checks) else None

    def alerts(self, kind: str, permission: str, skip: Collection[str] = ()) -> str:
        """``open``, ``none``, ``off`` (at GitHub), ``no_access`` (for the App), or ``accepted``
        when the advisories in ``skip`` are all that is open."""
        state, found = self.alert_list(kind, permission, MOST_ASKED if skip else 1)
        # A full page may have more behind it: then it stays open.
        if state == "open" and skip and len(found) < MOST_ASKED:
            advisories = [alert["security_advisory"]["ghsa_id"] for alert in found]
            if all(advisory in skip for advisory in advisories):
                return "accepted"
        return state

    def alert_list(self, kind: str, permission: str, most: int) -> tuple[str, list[Any]]:
        """The state of :meth:`alerts`, and the newest open alerts as GitHub gives them."""
        if not self._connection.permits(permission):
            return "no_access", []
        # MVD has no use for the value of a leaked secret, so it asks GitHub to leave it out.
        hide = "&hide_secret=true" if kind == "secret-scanning" else ""
        code, found = self._connection.get(f"/{kind}/alerts?state=open&per_page={most}{hide}")
        if code == 200 and isinstance(found, list):
            return ("open" if found else "none"), found
        # A 403 can also be a limit on requests: that must not look like "nothing to see".
        said = str(found.get("message")).lower() if isinstance(found, dict) else ""
        if code == 404 or (code == 403 and ("disabled" in said or "not available" in said)):
            return "off", []
        raise NoConnection("github_unavailable")


def _word(value: object) -> str | None:
    """A text of GitHub's as one short line, or nothing."""
    if not isinstance(value, str):
        return None
    line = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    return line[:MAX_ALERT_TEXT] or None


def _dependency(alert: Any, address: str, skip: Mapping[str, date]) -> dict[str, Any]:
    package, advisory = alert["dependency"]["package"], alert["security_advisory"]
    flaw = alert["security_vulnerability"]
    severity, ghsa = flaw["severity"], advisory.get("ghsa_id")
    return {
        "package": _word(package["name"]),
        "ecosystem": _word(package.get("ecosystem")),
        "file": _word(alert["dependency"].get("manifest_path")),
        "severity": severity if severity in SEVERITIES else None,
        "summary": _word(advisory.get("summary")),
        "advisory": ghsa if isinstance(ghsa, str) and _GHSA.fullmatch(ghsa) else None,
        "affected": _word(flaw.get("vulnerable_version_range")),
        "fixed_in": _word((flaw.get("first_patched_version") or {}).get("identifier")),
        "accepted_until": skip[ghsa].isoformat() if ghsa in skip else None,
        # Made here from the number: no address of an answer becomes a link.
        "link": f"{address}/security/dependabot/{int(alert['number'])}",
    }


def _secret(alert: Any, address: str, _skip: Mapping[str, date]) -> dict[str, Any]:
    """What kind of secret, never the secret itself."""
    return {
        "name": _word(alert.get("secret_type_display_name")) or _word(alert.get("secret_type")),
        "link": f"{address}/security/secret-scanning/{int(alert['number'])}",
    }


def open_alerts(connect: Connect | None, check: Check) -> dict[str, Any]:
    """Which alerts are open now, the most serious first. Only for who may read the repository;
    the caller sees to that. ``error`` says in both languages why GitHub cannot tell."""
    address = f"https://github.com/{_repository(check)}"
    rank = {severity: at for at, severity in enumerate(SEVERITIES)}
    kinds = (
        ("dependencies", "dependabot", "vulnerability_alerts", _dependency),
        ("secrets", "secret-scanning", "secret_scanning_alerts", _secret),
    )
    skip = _accepted_now(check, datetime.now(UTC))
    out: dict[str, Any] = {"error": None}
    try:
        if connect is None:
            raise NoConnection("github_not_set_up")
        with connect(_repository(check), timeout(check, 30.0)) as connection:
            look = _Look(connection, datetime.now(UTC))
            for name, kind, permission, read in kinds:
                state, found = look.alert_list(kind, permission, MOST_ASKED)
                alerts = [read(alert, address, skip) for alert in found]
                alerts.sort(key=lambda a: rank.get(str(a.get("severity")), len(rank)))
                out[name] = {
                    "state": state,
                    "alerts": alerts[:MAX_ALERTS],
                    "more": len(found) > MAX_ALERTS,
                    "link": f"{address}/security/{kind}",
                }
    except NoConnection as exc:
        en, nl = REASONS.get(exc.code, NO_ANSWER)
        return {"error": {"en": en, "nl": nl}}
    except (AttributeError, KeyError, TypeError, ValueError):  # another shape than GitHub's
        return {"error": dict(zip(("en", "nl"), NO_ANSWER, strict=True))}
    return out


def _judge(
    builds: dict[str, int], pulls: dict[str, int], stale_days: int, alerts: dict[str, str]
) -> tuple[Status, str, str]:
    status = Status.HEALTHY
    said: list[tuple[str, str]] = []
    opened = {key for key, state in alerts.items() if state == "open"}
    if "secret_alerts" in opened:
        status = Status.FAILED
        said.append(("a secret alert is open", "er staat een melding open over een geheim"))
    if builds["failing"]:
        status = Status.FAILED
        said.append(
            (
                "the last build of the main branch failed",
                "de laatste build van de hoofdtak is mislukt",
            )
        )
    if "dependency_alerts" in opened:
        said.append(
            (
                "an alert about a vulnerable dependency is open",
                "er staat een melding open over een kwetsbare afhankelijkheid",
            )
        )
    behind = (
        ("failing", "with a failing check", "met een mislukte controle"),
        ("conflicting", "with a conflict", "met een conflict"),
        ("stale", f"untouched for {stale_days} days", f"al {stale_days} dagen niet aangeraakt"),
    )
    for key, en, nl in behind:
        if n := pulls[key]:
            noun = "pull request" if n == 1 else "pull requests"
            said.append((f"{n} {noun} {en}", f"{n} {noun} {nl}"))
    if said and status is Status.HEALTHY:
        status = Status.DEGRADED
    if not said and builds["finished"]:
        said.append(
            (
                "the main branch builds, nothing is waiting",
                "de hoofdtak bouwt goed, er blijft niets liggen",
            )
        )
    elif not said:
        said.append(
            (
                "nothing is waiting; the main branch has no builds",
                "er blijft niets liggen; de hoofdtak heeft geen builds",
            )
        )
    if n := pulls["not_looked_at"]:
        said.append((f"{n} more not looked at", f"{n} andere niet bekeken"))
    for key, en, nl in (
        ("secret_alerts", "secrets", "geheimen"),
        ("dependency_alerts", "dependencies", "afhankelijkheden"),
    ):
        if alerts[key] == "off":
            said.append((f"alerts about {en} are off", f"meldingen over {nl} staan uit"))
        elif alerts[key] == "no_access":
            said.append(
                (
                    f"the App may not read alerts about {en}",
                    f"de App mag meldingen over {nl} niet lezen",
                )
            )
    if alerts["dependency_alerts"] == "accepted":
        said.append(
            (
                "a known alert about a dependency is accepted for now",
                "een bekende melding over een afhankelijkheid is voorlopig geaccepteerd",
            )
        )
    en, nl = ("; ".join(parts) + "." for parts in zip(*said, strict=True))
    return status, en[0].upper() + en[1:], nl[0].upper() + nl[1:]


def monitor(connect: Connect | None) -> Callable[[Check, datetime], Observation]:
    """The ``run`` of this type over a way to reach GitHub (None: there is none here)."""

    def run(check: Check, now: datetime) -> Observation:
        validate(check)
        stale_days = setting_int(check, "stale_days", 14)
        skip = _accepted_now(check, now)
        try:
            if connect is None:
                raise NoConnection("github_not_set_up")
            with connect(_repository(check), timeout(check, 30.0)) as connection:
                look = _Look(connection, now)
                builds = look.workflows()
                pulls = look.pull_requests(stale_days)
                alerts = {
                    "secret_alerts": look.alerts("secret-scanning", "secret_scanning_alerts"),
                    "dependency_alerts": look.alerts("dependabot", "vulnerability_alerts", skip),
                }
        except NoConnection as exc:
            # Not knowing is never healthy, but it says nothing bad about the repository.
            en, nl = REASONS.get(exc.code, NO_ANSWER)
            return result(check, now, Status.UNKNOWN, en, nl, facts={"error": exc.code})
        except (KeyError, TypeError, ValueError):  # an answer in another shape than GitHub's
            return result(check, now, Status.UNKNOWN, *NO_ANSWER, facts={"error": "unreadable"})
        status, en, nl = _judge(builds, pulls, stale_days, alerts)
        return result(
            check,
            now,
            status,
            en,
            nl,
            metrics={
                "workflows_failing": builds["failing"],
                **{f"pull_requests_{name}": n for name, n in pulls.items()},
            },
            facts={**alerts},
        )

    return run
