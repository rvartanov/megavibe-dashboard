"""Check type ``snmp``: a network device (a router, a switch) read over SNMPv3.

Only SNMPv3 with ``authPriv``: every message is signed (SHA) and encrypted (AES-128). There
is no v1 or v2c and there are no community strings. Only a fixed set of values is read, with
GET and GETBULK, never SET: the time since the device started, and per watched network port
its name, whether it is up, the 64-bit traffic counters and the error counters.

The check is ``failed`` when the device does not answer or a watched port is not up,
``degraded`` when a port counts more errors a minute than allowed, and ``unknown`` when it
could not be measured (the device refused the sign-in, the secret could not be read). Traffic
and errors a minute come from the difference with the previous measurement, so the first
measurement has none, nor does the first one after the device restarted.

The settings hold a reference to a vault item, never the secret. The item is JSON::

    {"user": "...", "auth_password": "...", "priv_password": "..."}

Needs the extra ``mvd-agent[snmp]`` (pysnmp and cryptography); the rest of the agent stays
on the standard library.
"""

from __future__ import annotations

import asyncio
import json
import queue
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from mvd_agent.vault import split_reference

SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
# The columns read per watched port, by the name they get here.
COLUMNS = {
    "oper_status": "1.3.6.1.2.1.2.2.1.8",
    "in_octets": "1.3.6.1.2.1.31.1.1.1.6",
    "out_octets": "1.3.6.1.2.1.31.1.1.1.10",
    "in_errors": "1.3.6.1.2.1.2.2.1.14",
    "out_errors": "1.3.6.1.2.1.2.2.1.20",
}
UP = 1
# ifOperStatus (IF-MIB), as facts.
OPER_STATUS = {
    1: "up",
    2: "down",
    3: "testing",
    4: "unknown",
    5: "dormant",
    6: "not_present",
    7: "lower_layer_down",
}
MAX_PORTS = 6  # an observation holds at most 50 metrics
MAX_DEVICE_PORTS = 1024  # a device that keeps naming ports is cut off here
MAX_TIMEOUT = 60.0
MIN_RATE_SECONDS = 10.0  # shorter than this, one error would look like many a minute
TRY_SECONDS = 2.0
RETRIES = 2
NO_ACCESS = (6, 16)  # noAccess and authorizationError (RFC 3416)
MIN_PASSWORD = 8  # RFC 3414 section 11.2
AUTH = ("sha", "sha256", "sha512")
PORT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@-]{0,63}")
KEYS = frozenset(
    {
        "host",
        "port",
        "interfaces",
        "credential",
        "auth_protocol",
        "max_errors_per_minute",
        "timeout_seconds",
    }
)


class SnmpError(Exception):
    """The device could not be read. The code is all it says; it never holds a secret."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Settings:
    host: str
    interfaces: tuple[str, ...]
    credential: str
    port: int = 161
    auth_protocol: str = "sha"
    max_errors_per_minute: float = 10.0
    timeout_seconds: float = 10.0

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> Settings:
        """The settings of a check, checked; ``ValueError`` says which one is wrong."""
        unknown = sorted(set(raw) - KEYS)
        if unknown:
            raise ValueError(f"unknown setting {unknown[0]!r}")
        host = raw.get("host")
        if (
            not isinstance(host, str)
            or not 0 < len(host) <= 253
            or not host.isprintable()
            or any(c in host for c in "/ @[]")
        ):
            raise ValueError("host must be a plain host name or address")
        ports = raw.get("interfaces")
        if (
            not isinstance(ports, list)
            or not 1 <= len(ports) <= MAX_PORTS
            or not all(isinstance(p, str) and PORT_NAME.fullmatch(p) for p in ports)
            or len(set(ports)) != len(ports)
        ):
            raise ValueError(f"interfaces must be a list of 1 to {MAX_PORTS} different names")
        credential = raw.get("credential")
        try:
            split_reference(credential)
        except ValueError:
            raise ValueError("credential must be a vault reference, folder/name") from None
        port = raw.get("port", 161)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("port must be a whole number from 1 to 65535")
        auth = raw.get("auth_protocol", "sha")
        if auth not in AUTH:
            raise ValueError(f"auth_protocol must be one of {', '.join(AUTH)}")
        return cls(
            host=host,
            interfaces=tuple(ports),
            credential=str(credential),
            port=port,
            auth_protocol=auth,
            max_errors_per_minute=_positive(raw, "max_errors_per_minute", 10.0),
            timeout_seconds=min(_positive(raw, "timeout_seconds", 10.0), MAX_TIMEOUT),
        )


def _positive(raw: Mapping[str, Any], name: str, default: float) -> float:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 1e9:
        raise ValueError(f"{name} must be a positive number")
    return float(value)


@dataclass(frozen=True)
class Credentials:
    user: str
    auth_password: str = field(repr=False)
    priv_password: str = field(repr=False)

    @classmethod
    def parse(cls, text: str) -> Credentials:
        """The vault item; the error never repeats any of it."""
        try:
            raw = json.loads(text)
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            user, auth, priv = (raw.get(k) for k in ("user", "auth_password", "priv_password"))
            if (
                isinstance(user, str)
                and 1 <= len(user) <= 32
                and isinstance(auth, str)
                and isinstance(priv, str)
                and min(len(auth), len(priv)) >= MIN_PASSWORD
                and (user + auth + priv).isascii()
            ):
                return cls(user, auth, priv)
        raise SnmpError("credential_invalid")


@dataclass(frozen=True)
class Reading:
    """What the device said: the uptime in seconds, and per watched port it knows the
    values of :data:`COLUMNS` it gave."""

    uptime_seconds: float
    ports: dict[str, dict[str, int]]


@dataclass(frozen=True)
class Result:
    status: str  # healthy, degraded, failed or unknown
    summary_en: str
    summary_nl: str
    metrics: dict[str, float] = field(default_factory=dict)
    facts: dict[str, str | int | float | bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Previous:
    """The measurement before this one: when it was taken and its metrics."""

    at: datetime
    metrics: Mapping[str, float]


Reader = Callable[[Settings, Credentials], Reading]


# -- reading the device -------------------------------------------------------------------


def read_device(settings: Settings, credentials: Credentials) -> Reading:
    """One reading, within ``timeout_seconds`` in all; :class:`SnmpError` when it fails.
    Call it from a thread without a running event loop."""
    end = time.monotonic() + settings.timeout_seconds
    try:
        import pysnmp.hlapi.v3arch.asyncio  # noqa: F401
    except ImportError:
        raise SnmpError("not_installed") from None

    address = resolve(settings.host, settings.port, settings.timeout_seconds)

    async def limited() -> Reading:
        left = max(0.0, end - time.monotonic())
        return await asyncio.wait_for(_read(settings, credentials, address), left)

    try:
        return asyncio.run(limited())
    except TimeoutError:
        raise SnmpError("no_answer") from None


def resolve(host: str, port: int, seconds: float) -> str:
    """The address of a name, IPv4 first (many devices answer SNMP only there). The system's
    lookup cannot be cut off, so it runs in a thread that is left behind when it takes too
    long."""
    answer: queue.Queue[str | None] = queue.Queue()

    def look_up() -> None:
        try:
            found = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
            found.sort(key=lambda entry: entry[0] != socket.AF_INET)
            answer.put(str(found[0][4][0]))
        except (OSError, ValueError, IndexError):  # ValueError: not a name at all
            answer.put(None)

    threading.Thread(target=look_up, daemon=True).start()
    try:
        address = answer.get(timeout=seconds)
    except queue.Empty:
        address = None
    if address is None:
        raise SnmpError("name_unknown")
    return address


async def _read(settings: Settings, credentials: Credentials, address: str) -> Reading:
    from pysnmp.error import PySnmpError
    from pysnmp.hlapi.v3arch import asyncio as snmp
    from pysnmp.proto.rfc1902 import OctetString

    protocols = {
        "sha": snmp.USM_AUTH_HMAC96_SHA,
        "sha256": snmp.USM_AUTH_HMAC192_SHA256,
        "sha512": snmp.USM_AUTH_HMAC384_SHA512,
    }
    user = snmp.UsmUserData(
        credentials.user,
        authKey=credentials.auth_password,
        privKey=credentials.priv_password,
        authProtocol=protocols[settings.auth_protocol],
        privProtocol=snmp.USM_PRIV_CFB128_AES,
    )
    family = snmp.Udp6TransportTarget if ":" in address else snmp.UdpTransportTarget
    engine = snmp.SnmpEngine()
    try:
        try:
            target = await family.create(
                (address, settings.port), timeout=TRY_SECONDS, retries=RETRIES
            )
        except (PySnmpError, OSError, ValueError):
            raise SnmpError("name_unknown") from None

        def wanted(oids: list[str]) -> list[Any]:
            return [snmp.ObjectType(snmp.ObjectIdentity(oid)) for oid in oids]

        async def get(oids: list[str]) -> dict[str, Any]:
            answer = await snmp.get_cmd(
                engine, user, target, snmp.ContextData(), *wanted(oids), lookupMib=False
            )
            return dict(_checked(answer))

        async def names() -> dict[str, str]:
            """Port name to row number, for the watched ports (rows move after a restart)."""
            found: dict[str, str] = {}
            last = IF_NAME
            seen = 0
            while seen < MAX_DEVICE_PORTS:
                answer = await snmp.bulk_cmd(
                    engine,
                    user,
                    target,
                    snmp.ContextData(),
                    0,
                    25,
                    *wanted([last]),
                    lookupMib=False,
                )
                rows = _checked(answer)
                for oid, value in rows:
                    if not oid.startswith(IF_NAME + ".") or value is None:
                        return found
                    if _order(oid) <= _order(last):
                        raise SnmpError("bad_answer")  # going round in circles
                    last = oid
                    seen += 1
                    if not isinstance(value, OctetString):
                        raise SnmpError("bad_answer")
                    name = value.asOctets().decode("utf-8", "replace")
                    if name in settings.interfaces:
                        found.setdefault(name, oid[len(IF_NAME) + 1 :])
                if not rows:
                    return found
            return found

        try:
            uptime = _number((await get([SYS_UPTIME])).get(SYS_UPTIME))
            if uptime is None:
                raise SnmpError("not_allowed")
            ports: dict[str, dict[str, int]] = {}
            for name, row in (await names()).items():
                values = await get([f"{column}.{row}" for column in COLUMNS.values()])
                ports[name] = {
                    key: number
                    for key, column in COLUMNS.items()
                    if (number := _number(values.get(f"{column}.{row}"))) is not None
                }
        except (PySnmpError, ValueError, TypeError):
            raise SnmpError("bad_answer") from None
        return Reading(uptime / 100, ports)
    finally:
        engine.close_dispatcher()


def _order(oid: str) -> tuple[int, ...]:
    return tuple(int(part) for part in oid.split("."))


def _number(value: Any) -> int | None:
    if value is None:
        return None
    from pyasn1.type.univ import Integer

    # A text of digits would convert too, to a number of any size.
    number = int(value) if isinstance(value, Integer) else -1
    if not 0 <= number < 2**64:
        raise SnmpError("bad_answer")
    return number


def _checked(answer: Any) -> list[tuple[str, Any]]:
    """The values of one answer by number; a value the device does not have is ``None``."""
    from pysnmp.proto import errind, rfc1905

    indication, status, _, rows = answer
    if indication:
        if isinstance(indication, errind.RequestTimedOut):
            raise SnmpError("no_answer")
        refused = (
            errind.AuthenticationFailure,
            errind.AuthenticationError,
            errind.WrongDigest,
            errind.UnknownUserName,
            errind.UnknownSecurityName,
            errind.UnsupportedSecurityLevel,
            errind.UnsupportedAuthProtocol,
            errind.UnsupportedPrivProtocol,
            errind.DecryptionError,
        )
        raise SnmpError("refused" if isinstance(indication, refused) else "bad_answer")
    if status:
        raise SnmpError("not_allowed" if int(status) in NO_ACCESS else "bad_answer")
    missing = (rfc1905.NoSuchObject, rfc1905.NoSuchInstance, rfc1905.EndOfMibView)
    return [(str(oid), None if isinstance(value, missing) else value) for oid, value in rows]


# -- judging the reading ------------------------------------------------------------------

# Why there is no reading: the status it gives and what a person reads.
FAILURES: dict[str, tuple[str, str, str]] = {
    "no_answer": (
        "failed",
        "The device does not answer.",
        "Het apparaat antwoordt niet.",
    ),
    "name_unknown": (
        "failed",
        "The name of the device cannot be found.",
        "De naam van het apparaat is niet te vinden.",
    ),
    "refused": (
        "unknown",
        "The device refused the sign-in. Check the name and passwords in the vault.",
        "Het apparaat weigerde het inloggen. Controleer de naam en wachtwoorden in de kluis.",
    ),
    "not_allowed": (
        "unknown",
        "The device does not let this user read the values.",
        "Het apparaat laat deze gebruiker de waarden niet lezen.",
    ),
    "bad_answer": (
        "unknown",
        "The answer of the device is not understood.",
        "Het antwoord van het apparaat is niet te begrijpen.",
    ),
    "credential_missing": (
        "unknown",
        "The sign-in for the device could not be read from the vault.",
        "De inlog voor het apparaat kon niet uit de kluis worden gelezen.",
    ),
    "credential_invalid": (
        "unknown",
        "The sign-in for the device in the vault is not complete.",
        "De inlog voor het apparaat in de kluis is niet compleet.",
    ),
    "not_installed": (
        "unknown",
        "The measuring machine has no SNMP support installed.",
        "Op de machine die meet is SNMP niet geïnstalleerd.",
    ),
}


def failure(code: str) -> Result:
    status, en, nl = FAILURES[code]
    return Result(status, en, nl, facts={"error": code})


def judge(settings: Settings, reading: Reading, now: datetime, previous: Previous | None) -> Result:
    """The status of a reading. Nothing here touches the network."""
    metrics: dict[str, float] = {"uptime_seconds": reading.uptime_seconds}
    facts: dict[str, str | int | float | bool] = {}
    elapsed = 0.0 if previous is None else (now - previous.at).total_seconds()
    # Counters start at zero again when the device restarts: then there is no difference.
    restarted = previous is not None and (
        reading.uptime_seconds < elapsed
        or reading.uptime_seconds < previous.metrics.get("uptime_seconds", 0)
    )
    if restarted:
        facts["restarted"] = True
    down: list[str] = []
    missing: list[str] = []
    unclear: list[str] = []
    errors: list[tuple[str, float]] = []
    for name in settings.interfaces:
        values = reading.ports.get(name)
        if values is None:
            # A dialled connection (PPPoE) leaves the list when it is down.
            facts[f"{name}.state"] = "missing"
            missing.append(name)
            continue
        state = values.get("oper_status")
        facts[f"{name}.state"] = OPER_STATUS.get(state or 0, "unknown")
        if state is None or state not in OPER_STATUS or OPER_STATUS[state] == "unknown":
            unclear.append(name)
        elif state != UP:
            down.append(name)
        for key in ("in_octets", "out_octets", "in_errors", "out_errors"):
            if key in values:
                metrics[f"{name}.{key}"] = values[key]
        if previous is None or restarted or elapsed < MIN_RATE_SECONDS:
            continue
        for way in ("in", "out"):
            octets = _grown(metrics, previous.metrics, f"{name}.{way}_octets")
            if octets is not None:
                metrics[f"{name}.{way}_bps"] = round(octets * 8 / elapsed, 1)
        grown = [_grown(metrics, previous.metrics, f"{name}.{w}_errors") for w in ("in", "out")]
        known = [g for g in grown if g is not None]
        if known:
            rate = round(sum(known) * 60 / elapsed, 2)
            metrics[f"{name}.errors_per_minute"] = rate
            if rate > settings.max_errors_per_minute:
                errors.append((name, rate))
    if down:
        names = ", ".join(down)
        return Result(
            "failed", f"No connection on {names}", f"Geen verbinding op {names}", metrics, facts
        )
    if missing:
        names = ", ".join(missing)
        return Result(
            "failed",
            f"Not found on the device: {names} (down, or the name is different)",
            f"Niet gevonden op het apparaat: {names} (geen verbinding, of de naam is anders)",
            metrics,
            facts,
        )
    if unclear:
        names = ", ".join(unclear)
        return Result(
            "unknown",
            f"The device does not say whether {names} is up",
            f"Het apparaat zegt niet of {names} werkt",
            metrics,
            facts,
        )
    if errors:
        name, rate = max(errors, key=lambda e: e[1])
        return Result(
            "degraded",
            f"Many errors on {name} ({rate:.0f} a minute)",
            f"Veel fouten op {name} ({rate:.0f} per minuut)",
            metrics,
            facts,
        )
    return Result("healthy", "Connected", "Verbonden", metrics, facts)


def _grown(now: Mapping[str, float], before: Mapping[str, float], key: str) -> float | None:
    """How much a counter grew; None without both values or when it was reset."""
    if key not in now or key not in before or now[key] < before[key]:
        return None
    return now[key] - before[key]


# -- the check ----------------------------------------------------------------------------


@dataclass(frozen=True)
class SnmpCheck:
    """Measures one device. ``secret`` gives a vault item by reference and ``forget`` drops
    a kept copy (:class:`mvd_agent.vault.VaultReader`)."""

    secret: Callable[[str], str]
    forget: Callable[[str], None] = lambda reference: None
    read: Reader = read_device

    def measure(self, raw: Mapping[str, Any], now: datetime, previous: Previous | None) -> Result:
        """One measurement; ``ValueError`` for settings that are not valid."""
        settings = Settings.parse(raw)
        try:
            try:
                item = self.secret(settings.credential)
            except Exception:  # noqa: BLE001 - whatever went wrong there, it was not the device
                raise SnmpError("credential_missing") from None
            credentials = Credentials.parse(item)
            return judge(settings, self.read(settings, credentials), now, previous)
        except SnmpError as exc:
            if exc.code in ("refused", "credential_invalid"):
                # Perhaps changed in the vault: read it again next time. A silent device is not
                # a reason to, so a long outage does not read the secret every minute.
                self.forget(settings.credential)
            return failure(exc.code)
        except Exception:  # noqa: BLE001 - one check never stops the agent; nothing is repeated
            return failure("bad_answer")
