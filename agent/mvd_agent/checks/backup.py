"""Check type ``backup``: how old are the last good backup and the last restore test.

A backup script touches a marker file after a success, and the restore test another one. The
time the file was changed is the time of the success; its content is never read. The registry
names a marker, never a path: which file belongs to a name is in the agent's own configuration
on the machine, so MVD cannot make the agent look at any other file.

A name can also belong to the backup files themselves, which the agent may often not see. Then
``mvd-agent-facts --backup-file NAME=PATTERN`` tells when the newest one was made.
"""

from __future__ import annotations

import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd_agent.checks import facts_file
from mvd_agent.checks.result import Previous, Result, only, positive

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
CLOCK_SLACK = 300
KEYS = frozenset({"marker", "max_age_hours", "restore_marker", "restore_max_age_days"})


class Unreadable(Exception):
    """The age of a marker is not known; the code says why."""


def markers(pairs: list[str]) -> dict[str, Path]:
    """The ``NAME=PATH`` pairs of the agent's configuration, checked."""
    found: dict[str, Path] = {}
    for pair in pairs:
        name, _, path = pair.partition("=")
        if not NAME.fullmatch(name) or not path.startswith("/") or name in found:
            raise ValueError("a marker is NAME=/absolute/path, each name once")
        found[name] = Path(path)
    return found


def _name(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError(f"{key} must be the name of a marker in the agent's configuration")
    return value


@dataclass(frozen=True)
class BackupCheck:
    markers: Mapping[str, Path]
    facts: Path | None = None

    def _age(self, name: str, now: datetime) -> float | None:
        """Seconds since the success; None when there never was one."""
        path = self.markers.get(name)
        if path is None:
            made = self._newest(name, now)
            if made is None:
                return None
        else:
            try:
                info = path.stat()
            except FileNotFoundError:
                return None
            except OSError:
                raise Unreadable("unreadable") from None
            if not stat.S_ISREG(info.st_mode):
                raise Unreadable("not_a_file")
            made = info.st_mtime
        age = now.timestamp() - made
        if age < -CLOCK_SLACK:
            raise Unreadable("in_the_future")
        return max(age, 0.0)

    def _newest(self, name: str, now: datetime) -> float | None:
        """When the newest backup file of this name was made, from ``mvd-agent-facts``."""
        if self.facts is None:
            raise Unreadable("not_configured")
        try:
            found = facts_file.read(self.facts, now).get("backups")
        except facts_file.FactsError as exc:
            raise Unreadable(
                "not_configured" if exc.code == "facts_missing" else exc.code
            ) from None
        if not isinstance(found, dict) or name not in found:
            raise Unreadable("not_configured")
        made = found[name]
        if made is not None and (isinstance(made, bool) or not isinstance(made, int)):
            raise Unreadable("facts_unreadable")
        return made

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        only(raw, KEYS)
        marker = _name(raw, "marker")
        max_age = positive(raw, "max_age_hours", 26) * 3600
        restore = _name(raw, "restore_marker") if "restore_marker" in raw else None
        if restore is None and "restore_max_age_days" in raw:
            raise ValueError("restore_max_age_days needs restore_marker")
        restore_max = positive(raw, "restore_max_age_days", 35) * 86400
        metrics: dict[str, float] = {}
        try:
            age = self._age(marker, now)
        except Unreadable as exc:
            return _unknown("backup", str(exc), metrics)
        if age is None:
            return Result("failed", "No good backup yet", "Nog geen geslaagde back-up", metrics)
        metrics["backup_age_hours"] = round(age / 3600, 1)
        if age > max_age:
            return Result(
                "failed",
                f"Last good backup is {_span(age, 'en')} old",
                f"Laatste geslaagde back-up is {_span(age, 'nl')} oud",
                metrics,
            )
        if restore is not None:
            try:
                tested = self._age(restore, now)
            except Unreadable as exc:
                return _unknown("restore", str(exc), metrics)
            if tested is None:
                return Result(
                    "degraded",
                    "Backup is recent, but restoring was never tested",
                    "Back-up is recent, maar terugzetten is nooit getest",
                    metrics,
                )
            metrics["restore_test_age_days"] = round(tested / 86400, 1)
            if tested > restore_max:
                return Result(
                    "degraded",
                    f"Backup is recent, but the last restore test is {_span(tested, 'en')} old",
                    f"Back-up is recent, maar de laatste hersteltest is {_span(tested, 'nl')} oud",
                    metrics,
                )
        return Result("healthy", "Backup is recent", "Back-up is recent", metrics)


def _unknown(what: str, code: str, metrics: dict[str, float]) -> Result:
    en, nl = {
        "backup": ("the last backup", "de laatste back-up"),
        "restore": ("the last restore test", "de laatste hersteltest"),
    }[what]
    return Result(
        "unknown",
        f"The age of {en} is not known",
        f"De ouderdom van {nl} is niet bekend",
        metrics,
        {"error": code},
    )


def _span(seconds: float, language: str) -> str:
    hours = int(seconds // 3600)
    if hours < 48:
        return f"{hours} hours" if language == "en" else f"{hours} uur"
    days = hours // 24
    return f"{days} days" if language == "en" else f"{days} dagen"
