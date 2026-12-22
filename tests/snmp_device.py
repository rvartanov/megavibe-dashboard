"""A made-up network device on loopback that answers SNMPv3 (``authPriv``), for the tests of
the agent and of the whole path. Synthetic names and passwords only."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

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
