"""Small helpers shared by the pull monitor types."""

from __future__ import annotations

import errno
import socket
import ssl
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from mvd.monitoring.model import MAX_TEXT, Observation, Status, clean
from mvd.monitoring.registry import Check

MAX_TIMEOUT = 60.0


@dataclass(frozen=True)
class Field:
    """One setting of a monitor type, for whoever edits a check: the page builds its form
    from it and the server refuses what does not fit. ``validate`` of the type still has the
    last word. ``hours`` is a table of names with a number of hours each. A ``server_only``
    setting is shown but only set with ``mvd monitoring merge``."""

    name: str
    kind: Literal["text", "int", "number", "flag", "list", "hours"]
    required: bool = False
    default: str | int | float | bool | None = None
    minimum: float | None = None
    maximum: float | None = None
    server_only: bool = False
    # The only values a text may have; empty: any text.
    choices: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def timeout_field(default: float = 10.0) -> Field:
    return Field("timeout_seconds", "number", default=default, minimum=1, maximum=MAX_TIMEOUT)


def port_field(default: int | None = None) -> Field:
    return Field("port", "int", required=default is None, default=default, minimum=1, maximum=65535)


def slow_field(default: int) -> Field:
    return Field("slow_ms", "int", default=default, minimum=1, maximum=60_000)


EXPIRY_FIELDS = (
    Field("warn_days", "int", default=30, minimum=1, maximum=365),
    Field("fail_days", "int", default=7, minimum=0, maximum=364),
)


def fresh_for(check: Check) -> int:
    """A pull result stays fresh for two intervals plus a minute of slack."""
    return min(2 * check.interval_seconds + 60, 2 * 24 * 3600)


def timeout(check: Check, default: float = 10.0) -> float:
    value = check.settings.get("timeout_seconds", default)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"check {check.id}: timeout_seconds must be a positive number")
    return min(float(value), MAX_TIMEOUT)


def setting_int(check: Check, name: str, default: int) -> int:
    value: Any = check.settings.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"check {check.id}: {name} must be an integer")
    return value


def result(
    check: Check,
    now: datetime,
    status: Status,
    en: str,
    nl: str,
    metrics: dict[str, float] | None = None,
    facts: dict[str, str | int | float | bool] | None = None,
) -> Observation:
    return Observation(
        resource_id=check.system,
        source=f"monitoring.{check.type}",
        observed_at=now,
        fresh_for_seconds=fresh_for(check),
        status=status,
        summary_en=clean(en)[:MAX_TEXT],
        summary_nl=clean(nl)[:MAX_TEXT],
        metrics=metrics or {},
        facts={
            k: clean(v)[:MAX_TEXT] if isinstance(v, str) else v for k, v in (facts or {}).items()
        },
        generated=True,
    )


def plain_error(exc: BaseException) -> tuple[str, str]:
    """A network error as a person reads it, ``(en, nl)``: never the raw exception text,
    which is meant for programmers (``[Errno -2] Name or service not known``)."""
    from mvd.monitoring.monitors.net import NotPublic

    if isinstance(exc, TimeoutError):
        return "No answer in time.", "Geen antwoord op tijd."
    if isinstance(exc, socket.gaierror):
        missing = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}
        if exc.errno in missing:
            return "This name does not exist.", "Deze naam bestaat niet."
        return (
            "The name could not be looked up right now.",
            "De naam kon nu niet worden opgezocht.",
        )
    if isinstance(exc, NotPublic):
        return "The name points to a private address.", "De naam wijst naar een intern adres."
    if isinstance(exc, ConnectionRefusedError):
        return "The connection was refused.", "De verbinding werd geweigerd."
    if isinstance(exc, ConnectionResetError | BrokenPipeError | ConnectionAbortedError):
        return "The connection was broken off.", "De verbinding werd verbroken."
    if isinstance(exc, ssl.SSLError):
        return "The secure connection failed.", "De beveiligde verbinding mislukte."
    if isinstance(exc, OSError) and exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "The server cannot be reached.", "De server is niet bereikbaar."
    if isinstance(exc, OSError) and "no address" in str(exc):
        return "This name has no address.", "Deze naam heeft geen adres."
    if isinstance(exc, ValueError):
        return "The address is not understood.", "Het adres wordt niet begrepen."
    return "No answer from the server.", "Geen antwoord van de server."
