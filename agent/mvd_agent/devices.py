"""The devices on the machine's own network, from what that network already tells it.

Read are the kernel's neighbour table (``ip neigh``) and the names that avahi heard (mDNS; avahi
may ask for the address of such a name), never a scan: no other port or address is tried. Only a
device that somebody added in MVD is asked for a sign of life, with one ``ping`` to its last
address, and only when that address is on the machine's own private network. A device that blocks a
ping still shows, because the kernel has to find its hardware address first.

This is off unless the agent is started with ``--devices``, and works on Linux only.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from mvd_agent.checks.result import Previous, Result, only
from mvd_agent.collect import _run

MAX_DEVICES = 300
MAX_ASKED = 50
MAX_NAME = 80
# Not a device in the house: what containers and virtual machines are connected to.
NOT_HOME = re.compile(r"(docker|br-|veth|virbr|vnet|podman|cni|tailscale|tun|tap|wg|lo)")
MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")
SEEN = {"REACHABLE", "STALE", "DELAY", "PROBE", "PERMANENT"}
IP = "/usr/sbin/ip"
PING = "/usr/bin/ping"
AVAHI = "/usr/bin/avahi-browse"

Runner = Callable[[list[str]], "str | None"]
Network = ipaddress.IPv4Network


def _json(text: str | None) -> list[dict[str, Any]]:
    try:
        found = json.loads(text) if text else []
    except ValueError:
        return []
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def networks(runner: Runner = _run) -> dict[str, list[Network]]:
    """The private IPv4 networks this machine is on, per interface of the house."""
    found: dict[str, list[Network]] = {}
    for link in _json(runner([IP, "-j", "-4", "addr", "show", "scope", "global"])):
        name = str(link.get("ifname", ""))
        if not name or NOT_HOME.match(name):
            continue
        for address in link.get("addr_info") or []:
            try:
                net = Network(f"{address['local']}/{address['prefixlen']}", strict=False)
            except (ValueError, KeyError, TypeError):
                continue
            if net.is_private and 16 <= net.prefixlen <= 30:
                found.setdefault(name, []).append(net)
    return found


def neighbours(text: str | None, home: Mapping[str, list[Network]]) -> dict[str, dict[str, Any]]:
    """Per hardware address the newest address and how many seconds ago it was confirmed."""
    found: dict[str, dict[str, Any]] = {}
    for entry in _json(text):
        mac = str(entry.get("lladdr", "")).lower()
        state = entry.get("state")
        state = state if isinstance(state, list) else []
        try:
            address = ipaddress.IPv4Address(str(entry.get("dst")))
        except ValueError:
            continue
        if (
            not MAC.fullmatch(mac)
            or int(mac[:2], 16) & 1  # a group, not one device
            or mac == "00:00:00:00:00:00"
            or not any(s in SEEN for s in state if isinstance(s, str))
            or not any(address in net for net in home.get(str(entry.get("dev")), []))
        ):
            continue
        ago = entry.get("confirmed")
        # Without the time only a fresh entry says that the device is there now.
        if type(ago) is not int or ago < 0:
            if "REACHABLE" not in state:
                continue
            ago = 0
        if mac not in found or ago < found[mac]["ago"]:
            found[mac] = {"mac": mac, "address": str(address), "ago": ago, "name": None}
    return found


def names(text: str | None) -> dict[str, str]:
    """Per address the name from ``avahi-browse -p``: nine fields, the host 7th, its address 8th."""
    found: dict[str, str] = {}
    for line in (text or "").splitlines():
        words = line.split(";")
        if len(words) < 9 or words[0] != "=" or words[2] != "IPv4":
            continue
        name = words[6].removesuffix(".local")
        name = "".join(c for c in name if c.isprintable()).strip()[:MAX_NAME]
        if name:
            found.setdefault(words[7], name)
    return found


def ask(addresses: Iterable[str], home: Mapping[str, list[Network]], runner: Runner) -> set[str]:
    """One ping to each added device; which addresses answered. The kernel does not count such an
    answer as a confirmation: of an old entry it asks the hardware address seconds later."""
    nets = [net for some in home.values() for net in some]
    good = []
    for text in addresses:
        try:
            address = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if any(
            address in net and address not in (net.network_address, net.broadcast_address)
            for net in nets
        ):
            good.append(str(address))
    asked = good[:MAX_ASKED]
    if not asked:
        return set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = pool.map(lambda a: runner([PING, "-n", "-q", "-c", "1", "-W", "2", a]), asked)
        return {a for a, answer in zip(asked, answers, strict=True) if answer is not None}


def _table(
    home: Mapping[str, list[Network]], answered: set[str], runner: Runner
) -> dict[str, dict[str, Any]] | None:
    text = runner([IP, "-j", "-s", "-4", "neigh", "show"])
    if text is None:
        return None
    found = neighbours(text, home)
    for device in found.values():
        if device["address"] in answered:
            device["ago"] = 0
    return found


FRESH = 120  # seconds
PATIENCE = 8.0  # seconds; by then the kernel has asked for the hardware address and knows


def measure(
    raw: Mapping[str, Any],
    now: datetime,
    previous: Previous | None,
    runner: Runner = _run,
    wait: Callable[[float], None] = time.sleep,
) -> Result:
    """The check type ``device``: does one added device answer. It counts under any of its
    hardware addresses, so also when the router gave it another address. One that blocks a ping
    still tells its hardware address, a few seconds later. That is waited for once: while the last
    answer was no, what the ping of the round before brought up counts, so that many dead devices
    do not hold up the agent."""
    only(raw, {"address", "macs"})
    macs = raw.get("macs")
    if not isinstance(macs, list) or not macs:
        return Result(
            "unknown", "This device is not in the list", "Dit apparaat staat niet op de lijst"
        )
    home = networks(runner)
    answered = ask([str(raw.get("address"))], home, runner)
    gone, fresh = False, float(FRESH)
    if previous is not None and previous.metrics.get("answers") == 0:
        gone, fresh = True, (now - previous.at).total_seconds()  # only what came after it
    for pause in (0.0,) if gone else (0.0, PATIENCE):
        if pause:
            wait(pause)
        found = _table(home, answered, runner) if home else None
        if found is None:
            return Result(
                "unknown", "The network could not be read", "Het netwerk kon niet worden gelezen"
            )
        if any(str(mac) in found and found[str(mac)]["ago"] <= fresh for mac in macs):
            return Result("healthy", "It answers", "Het antwoordt", {"answers": 1.0})
    return Result("failed", "It does not answer", "Het antwoordt niet", {"answers": 0.0})


def collect(added: Iterable[str], runner: Runner = _run) -> list[dict[str, Any]] | None:
    """The devices, newest first; None when the table could not be read."""
    home = networks(runner)
    if not home:
        return None
    found = _table(home, ask(added, home, runner), runner)
    if found is None:
        return None
    known = names(runner([AVAHI, "-a", "-c", "-r", "-p", "-t"]))
    for device in found.values():
        device["name"] = known.get(device["address"])
    return sorted(found.values(), key=lambda d: (d["ago"], d["mac"]))[:MAX_DEVICES]
