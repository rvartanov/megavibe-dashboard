"""The SNMPv3 check against a made-up device on loopback, and its judgement of a reading.
Synthetic names and passwords only."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import vault
from mvd_agent.checks import snmp
from mvd_agent.checks.result import Previous, Result
from mvd_agent.client import AgentError, read_token
from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config, engine
from pysnmp.entity.rfc3413 import cmdrsp, context
from pysnmp.proto import rfc1902, rfc1905
from pysnmp.proto.api import v2c

USER = "reader"
AUTH = "synthetic-auth-1"
PRIV = "synthetic-priv-1"
ENGINE_ID = "8000000001020304"

UPTIME = "1.3.6.1.2.1.1.3.0"
NAME = "1.3.6.1.2.1.31.1.1.1.1"
STATUS = "1.3.6.1.2.1.2.2.1.8"
IN_OCTETS = "1.3.6.1.2.1.31.1.1.1.6"
OUT_OCTETS = "1.3.6.1.2.1.31.1.1.1.10"
IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"


def router() -> dict[str, Any]:
    """Three ports; ``wan`` is the second row."""
    values: dict[str, Any] = {UPTIME: rfc1902.TimeTicks(360_000)}
    for row, name in ((1, "lan"), (2, "wan"), (30, "wifi")):
        values[f"{NAME}.{row}"] = rfc1902.OctetString(name)
        values[f"{STATUS}.{row}"] = rfc1902.Integer32(1)
        values[f"{IN_OCTETS}.{row}"] = rfc1902.Counter64(2**40 + row)
        values[f"{OUT_OCTETS}.{row}"] = rfc1902.Counter64(1000 * row)
        values[f"{IN_ERRORS}.{row}"] = rfc1902.Counter32(0)
        values[f"{OUT_ERRORS}.{row}"] = rfc1902.Counter32(0)
    return values


def _key(oid: str) -> tuple[int, ...]:
    return tuple(int(part) for part in oid.split("."))


@dataclass
class Device:
    values: dict[str, Any]
    port: int = 0
    kinds: list[str] = field(default_factory=list)  # which requests came in


class _Table:
    """The device's values, as the library asks for them."""

    def __init__(self, device: Device) -> None:
        self.device = device

    def read_variables(self, *asked: Any, **_: Any) -> list[tuple[Any, Any]]:
        self.device.kinds.append("read")
        missing = rfc1905.noSuchInstance
        return [(oid, self.device.values.get(str(oid), missing)) for oid, _ in asked]

    def read_next_variables(self, *asked: Any, **_: Any) -> list[tuple[Any, Any]]:
        self.device.kinds.append("next")
        found = []
        for oid, _ in asked:
            later = [k for k in self.device.values if _key(k) > tuple(oid)]
            if later:
                first = min(later, key=_key)
                found.append((v2c.ObjectIdentifier(first), self.device.values[first]))
            else:
                found.append((oid, rfc1905.endOfMibView))
        return found

    def write_variables(self, *asked: Any, **_: Any) -> list[tuple[Any, Any]]:
        self.device.kinds.append("write")
        return list(asked)


@contextmanager
def running(values: dict[str, Any], *, auth: Any = config.USM_AUTH_HMAC96_SHA) -> Iterator[Device]:
    device = Device(values)
    ready = threading.Event()
    loop = asyncio.new_event_loop()

    def serve() -> None:
        asyncio.set_event_loop(loop)
        snmp = engine.SnmpEngine(snmpEngineID=v2c.OctetString(hexValue=ENGINE_ID))
        transport = udp.UdpAsyncioTransport().open_server_mode(("127.0.0.1", 0))
        config.add_transport(snmp, udp.DOMAIN_NAME, transport)
        config.add_v3_user(snmp, USER, auth, AUTH, config.USM_PRIV_CFB128_AES, PRIV)
        everything = (1, 3, 6)
        config.add_vacm_user(snmp, 3, USER, "authPriv", everything, everything)
        around = context.SnmpContext(snmp)
        around.unregister_context_name(b"")
        around.register_context_name(b"", _Table(device))
        for responder in (
            cmdrsp.GetCommandResponder,
            cmdrsp.NextCommandResponder,
            cmdrsp.BulkCommandResponder,
            cmdrsp.SetCommandResponder,
        ):
            responder(snmp, around)

        async def opened() -> None:
            while transport.transport is None:
                await asyncio.sleep(0.01)
            device.port = transport.transport.get_extra_info("sockname")[1]
            ready.set()

        loop.run_until_complete(opened())
        loop.run_forever()
        snmp.close_dispatcher()
        loop.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        assert ready.wait(10), "the made-up device did not start"
        yield device
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)


GOOD = snmp.Credentials(USER, AUTH, PRIV)
T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def raw(port: int = 161, **changes: Any) -> dict[str, Any]:
    base = {
        "host": "127.0.0.1",
        "port": port,
        "interfaces": ["wan"],
        "credential": "shared/network/router",
    }
    return base | changes


def settings(port: int = 161, **changes: Any) -> snmp.Settings:
    return snmp.Settings.parse(raw(port, **changes))


@pytest.fixture(autouse=True)
def private_temp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The made-up device keeps its restart counter in the temporary directory.
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))


# -- reading ------------------------------------------------------------------------------


def test_reads_the_watched_port_and_only_reads() -> None:
    with running(router()) as device:
        reading = snmp.read_device(settings(device.port), GOOD)
    assert reading.uptime_seconds == 3600
    assert reading.ports == {
        "wan": {
            "oper_status": 1,
            "in_octets": 2**40 + 2,  # the 64-bit counter
            "out_octets": 2000,
            "in_errors": 0,
            "out_errors": 0,
        }
    }
    assert "write" not in device.kinds


def test_a_port_the_device_does_not_have_is_left_out() -> None:
    with running(router()) as device:
        reading = snmp.read_device(settings(device.port, interfaces=["wan", "ppp0"]), GOOD)
    assert set(reading.ports) == {"wan"}


def test_finds_a_port_beyond_the_first_batch_of_names() -> None:
    values = router()
    for row in range(100, 160):
        values[f"{NAME}.{row}"] = rfc1902.OctetString(f"port{row}")
        values[f"{STATUS}.{row}"] = rfc1902.Integer32(2)
    with running(values) as device:
        reading = snmp.read_device(settings(device.port, interfaces=["port159"]), GOOD)
    assert reading.ports == {"port159": {"oper_status": 2}}


def test_sha256_works() -> None:
    with running(router(), auth=config.USM_AUTH_HMAC192_SHA256) as device:
        reading = snmp.read_device(settings(device.port, auth_protocol="sha256"), GOOD)
    assert reading.ports["wan"]["oper_status"] == 1


@pytest.mark.parametrize(
    "wrong",
    [
        replace(GOOD, user="nobody"),
        replace(GOOD, auth_password="wrong-synthetic"),
        replace(GOOD, priv_password="wrong-synthetic"),
    ],
)
def test_a_wrong_sign_in_is_refused_and_says_nothing_secret(
    wrong: snmp.Credentials, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with running(router()) as device, pytest.raises(snmp.SnmpError) as error:
        snmp.read_device(settings(device.port), wrong)
    assert error.value.code == "refused"
    shown = str(error.value) + repr(wrong) + caplog.text
    assert wrong.auth_password not in shown
    assert wrong.priv_password not in shown


def test_a_silent_device_is_cut_off_at_the_time_limit() -> None:
    # The socket stays bound and never answers. A port that was only just closed can go to
    # the device of a test that runs in parallel, which does answer.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent:
        silent.bind(("127.0.0.1", 0))
        port = silent.getsockname()[1]
        with pytest.raises(snmp.SnmpError) as error:
            snmp.read_device(settings(port, timeout_seconds=0.5), GOOD)
    assert error.value.code == "no_answer"


def test_without_the_extra_the_check_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pysnmp.hlapi.v3arch.asyncio", None)
    with pytest.raises(snmp.SnmpError) as error:
        snmp.read_device(settings(), GOOD)
    assert error.value.code == "not_installed"


@pytest.mark.parametrize(
    ("oid", "value"),
    [
        (f"{NAME}.1", rfc1902.Counter64(2**62)),  # would ask for that many bytes
        (f"{NAME}.1", rfc1902.Integer32(-1)),
        (UPTIME, rfc1902.Integer32(-100)),
        (UPTIME, rfc1902.OctetString("soon")),
        (f"{IN_ERRORS}.2", rfc1902.Integer32(-5)),
        (f"{IN_OCTETS}.2", rfc1902.OctetString("9" * 400)),
    ],
)
def test_odd_values_are_not_understood(oid: str, value: Any) -> None:
    with running(router() | {oid: value}) as device, pytest.raises(snmp.SnmpError) as error:
        snmp.read_device(settings(device.port), GOOD)
    assert error.value.code == "bad_answer"


def test_a_slow_name_lookup_stays_within_the_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(snmp.socket, "getaddrinfo", lambda *_, **__: [][: release.wait(20)])
    started = time.monotonic()
    with pytest.raises(snmp.SnmpError) as error:
        snmp.read_device(settings(host="router.example.test", timeout_seconds=0.3), GOOD)
    release.set()
    assert error.value.code == "name_unknown"
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("host", ["a" * 253, "xn--\u00e9"])
def test_a_host_that_is_not_a_name_is_not_found(host: str) -> None:
    with pytest.raises(snmp.SnmpError) as error:
        snmp.read_device(settings(host=host), GOOD)
    assert error.value.code == "name_unknown"


# -- judging ------------------------------------------------------------------------------


def reading(uptime: float = 90_000, **changes: int) -> snmp.Reading:
    values = {"oper_status": 1, "in_octets": 0, "out_octets": 0, "in_errors": 0, "out_errors": 0}
    return snmp.Reading(uptime, {"wan": values | changes})


def after(seconds: float, before: snmp.Reading, now: snmp.Reading, **changes: Any) -> Result:
    chosen = settings(**changes)
    first = snmp.judge(chosen, before, T0, None)
    later = T0 + timedelta(seconds=seconds)
    return snmp.judge(chosen, now, later, Previous(T0, first.metrics))


def test_the_first_reading_has_no_traffic_yet() -> None:
    result = snmp.judge(settings(), reading(in_octets=5000), T0, None)
    assert result.status == "healthy"
    assert result.metrics["wan.in_octets"] == 5000
    assert "wan.in_bps" not in result.metrics


def test_traffic_is_the_difference_over_the_time_between() -> None:
    result = after(60, reading(in_octets=1000), reading(in_octets=76_000, out_octets=7500))
    assert result.status == "healthy"
    assert result.metrics["wan.in_bps"] == 10_000
    assert result.metrics["wan.out_bps"] == 1000
    assert result.metrics["wan.errors_per_minute"] == 0


@pytest.mark.parametrize("state", [2, 3, 5, 6, 7])
def test_a_port_that_is_not_up_fails(state: int) -> None:
    result = snmp.judge(settings(), reading(oper_status=state), T0, None)
    assert result.status == "failed"
    assert result.summary_en == "No connection on wan"
    assert result.facts["wan.state"] == snmp.OPER_STATUS[state]


def test_a_port_that_left_the_list_fails() -> None:
    result = snmp.judge(settings(), snmp.Reading(10, {}), T0, None)
    assert (result.status, result.facts["wan.state"]) == ("failed", "missing")


@pytest.mark.parametrize("values", [{"oper_status": 4}, {"oper_status": 99}, {}])
def test_a_port_with_an_unclear_state_is_unknown(values: dict[str, int]) -> None:
    result = snmp.judge(settings(), snmp.Reading(10, {"wan": values}), T0, None)
    assert result.status == "unknown"


def test_errors_count_in_both_directions_against_the_limit() -> None:
    before = reading(in_errors=100, out_errors=50)
    fine = after(120, before, reading(in_errors=110, out_errors=60))
    assert (fine.status, fine.metrics["wan.errors_per_minute"]) == ("healthy", 10)
    many = after(120, before, reading(in_errors=112, out_errors=60))
    assert (many.status, many.metrics["wan.errors_per_minute"]) == ("degraded", 11)
    allowed = after(120, before, reading(in_errors=112, out_errors=60), max_errors_per_minute=20)
    assert allowed.status == "healthy"


def test_a_port_that_is_down_wins_over_errors() -> None:
    result = after(60, reading(), reading(in_errors=9999, oper_status=2))
    assert result.status == "failed"


def test_a_restart_never_looks_like_errors_or_traffic() -> None:
    # The device started 30 seconds ago, the last measurement was 60 seconds ago, and its
    # counters already passed the old values.
    result = after(60, reading(in_errors=1), reading(30, in_errors=500, in_octets=10**9))
    assert (result.status, result.facts["restarted"]) == ("healthy", True)
    assert "wan.in_bps" not in result.metrics
    assert "wan.errors_per_minute" not in result.metrics


def test_a_restart_shows_from_the_uptime_even_when_the_clock_is_off() -> None:
    result = after(60, reading(5000), reading(61, in_errors=500))
    assert (result.status, result.facts["restarted"]) == ("healthy", True)


def test_two_readings_close_together_give_no_rate() -> None:
    result = after(2, reading(), reading(in_errors=1))
    assert result.status == "healthy"
    assert "wan.errors_per_minute" not in result.metrics


def test_a_counter_that_went_back_gives_no_number() -> None:
    result = after(60, reading(in_octets=5000), reading(in_octets=10))
    assert "wan.in_bps" not in result.metrics
    assert result.metrics["wan.out_bps"] == 0


def test_the_most_ports_still_fit_one_observation() -> None:
    names = [f"port{i}" for i in range(snmp.MAX_PORTS)]
    ports = {n: reading().ports["wan"] for n in names}
    result = after(60, snmp.Reading(900, ports), snmp.Reading(960, ports), interfaces=names)
    assert result.status == "healthy"
    assert len(result.metrics) <= 50  # MVD's limit for one observation


# -- settings and the sign-in -------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"host": ""},
        {"host": "user@router.example.test"},
        {"host": None},
        {"port": 0},
        {"port": True},
        {"interfaces": []},
        {"interfaces": "wan"},
        {"interfaces": ["wan", "wan"]},
        {"interfaces": ["wan\n"]},
        {"interfaces": [f"port{i}" for i in range(snmp.MAX_PORTS + 1)]},
        {"credential": "router"},
        {"credential": None},
        {"auth_protocol": "md5"},
        {"max_errors_per_minute": 0},
        {"max_errors_per_minute": True},
        {"timeout_seconds": float("nan")},
        {"community": "public"},
        {"version": "2c"},
    ],
)
def test_invalid_settings_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - the texts differ per setting
        snmp.Settings.parse(raw(**change))


ITEM = {"user": USER, "auth_password": AUTH, "priv_password": PRIV}


@pytest.mark.parametrize(
    "item",
    [
        "synthetic-plain-text",
        "[]",
        json.dumps(ITEM | {"user": ""}),
        json.dumps(ITEM | {"auth_password": "short"}),
        json.dumps(ITEM | {"priv_password": None}),
        json.dumps({"user": USER, "auth_password": AUTH}),
        json.dumps(ITEM | {"auth_password": "synthetic-\u20ac"}),
    ],
)
def test_an_incomplete_vault_item_is_unknown_and_not_repeated(item: str) -> None:
    forgotten: list[str] = []
    check = snmp.SnmpCheck(lambda _: item, forgotten.append, lambda *_: pytest.fail("read"))
    result = check.measure(raw(), T0, None)
    assert (result.status, result.facts) == ("unknown", {"error": "credential_invalid"})
    assert forgotten == ["shared/network/router"]
    assert "synthetic" not in repr(result)


def test_a_vault_that_does_not_answer_is_unknown() -> None:
    def refuse(_: str) -> str:
        raise AgentError("error.http", status=403, code="")

    result = snmp.SnmpCheck(refuse).measure(raw(), T0, None)
    assert (result.status, result.facts["error"]) == ("unknown", "credential_missing")


@pytest.mark.parametrize(
    ("code", "status", "again"),
    [("refused", "unknown", True), ("no_answer", "failed", False)],
)
def test_only_a_refused_sign_in_reads_the_vault_again(code: str, status: str, again: bool) -> None:
    def fail(*_: Any) -> snmp.Reading:
        raise snmp.SnmpError(code)

    forgotten: list[str] = []
    check = snmp.SnmpCheck(lambda _: json.dumps(ITEM), forgotten.append, fail)
    assert check.measure(raw(), T0, None).status == status
    assert bool(forgotten) is again


def test_an_unexpected_fault_is_a_result_too() -> None:
    def explode(*_: Any) -> snmp.Reading:
        raise MemoryError

    result = snmp.SnmpCheck(lambda _: json.dumps(ITEM), read=explode).measure(raw(), T0, None)
    assert (result.status, result.facts["error"]) == ("unknown", "bad_answer")


def test_measures_a_device_from_reference_to_result() -> None:
    with running(router()) as device:
        check = snmp.SnmpCheck(lambda _: json.dumps(ITEM))
        first = check.measure(raw(device.port), T0, None)
        device.values[f"{STATUS}.2"] = rfc1902.Integer32(2)
        second = check.measure(
            raw(device.port), T0 + timedelta(seconds=60), Previous(T0, first.metrics)
        )
    assert (first.status, second.status) == ("healthy", "failed")
    assert second.summary_nl == "Geen verbinding op wan"


def test_a_token_file_that_is_not_text_never_shows_the_token(tmp_path: Path) -> None:
    path = tmp_path / "token"
    path.write_bytes(b"\xef\xbb\xbfsynthetic-token")
    path.chmod(0o600)
    with pytest.raises(AgentError) as error:
        read_token(path)
    assert "synthetic" not in repr(error.value)
    assert error.value.__context__ is None  # the decoding error holds the whole file


# -- the vault ----------------------------------------------------------------------------


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def call(base: str, method: str, path: str, body: Any = None, token: Any = None) -> Any:
        calls.append((base, method, path, body, token))
        return {"value": "synthetic-value"}

    monkeypatch.setattr(vault, "call", call)
    monkeypatch.setattr(vault, "read_token", lambda path: "synthetic-token")
    return calls


def test_the_vault_is_read_with_its_own_token_and_kept_for_an_hour(
    asked: list[tuple[Any, ...]],
) -> None:
    now = [0.0]
    reader = vault.VaultReader("https://mvd.example.test/", Path("vault-token"), lambda: now[0])
    assert reader.read("shared/network/router") == "synthetic-value"
    assert asked == [
        (
            "https://mvd.example.test",
            "POST",
            "/api/security/secrets/read",
            {"folder": "shared/network", "name": "router"},
            "synthetic-token",
        )
    ]
    now[0] = vault.KEEP_SECONDS - 1
    reader.read("shared/network/router")
    assert len(asked) == 1
    now[0] = vault.KEEP_SECONDS
    reader.read("shared/network/router")
    assert len(asked) == 2
    reader.forget("shared/network/router")  # just read: a lasting mismatch does not hammer
    reader.read("shared/network/router")
    assert len(asked) == 2
    now[0] += vault.REFUSED_SECONDS
    reader.forget("shared/network/router")
    reader.read("shared/network/router")
    assert len(asked) == 3


@pytest.mark.parametrize("reference", ["", "router", "/router", "a//b", "a/", "a/b\n", None])
def test_a_bad_vault_reference_never_leaves_the_machine(
    reference: Any, asked: list[tuple[Any, ...]]
) -> None:
    reader = vault.VaultReader("https://mvd.example.test", Path("vault-token"))
    with pytest.raises(ValueError, match="folder/name"):
        reader.read(reference)
    assert asked == []


def test_a_refused_vault_read_is_not_asked_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    now, status, calls = [0.0], [403], [0]

    def refuse(*_: Any, **__: Any) -> Any:
        calls[0] += 1
        raise AgentError("error.http", status=status[0], code="")

    monkeypatch.setattr(vault, "call", refuse)
    monkeypatch.setattr(vault, "read_token", lambda path: "synthetic-token")
    reader = vault.VaultReader("https://mvd.example.test", Path("vault-token"), lambda: now[0])

    def attempt() -> int:
        with pytest.raises(AgentError):
            reader.read("shared/network/router")
        return calls[0]

    assert [attempt(), attempt()] == [1, 1]
    now[0] = vault.REFUSED_SECONDS
    status[0] = 503  # MVD is away for a moment: try again at the next measurement
    assert [attempt(), attempt()] == [2, 3]


def test_a_name_with_both_kinds_of_address_uses_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
    both = [
        (snmp.socket.AF_INET6, 2, 17, "", ("2001:db8::1", 161, 0, 0)),
        (snmp.socket.AF_INET, 2, 17, "", ("192.0.2.1", 161)),
    ]
    monkeypatch.setattr(snmp.socket, "getaddrinfo", lambda *_, **__: list(both))
    assert snmp.resolve("router.example.test", 161, 1) == "192.0.2.1"


def test_an_answer_without_a_value_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "call", lambda *_, **__: {"other": 1})
    monkeypatch.setattr(vault, "read_token", lambda path: "synthetic-token")
    reader = vault.VaultReader("https://mvd.example.test", Path("vault-token"))
    with pytest.raises(AgentError):
        reader.read("shared/network/router")
