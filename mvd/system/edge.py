"""Tailscale Serve and Funnel for the routes of the access types ``tailnet`` and ``funnel``.

Opt in: without a Tailscale binary every change that needs it is refused. MVD only creates,
changes and removes entries that it owns on dedicated ports (exact mapping of the port to
``http://127.0.0.1:<backend>``); an entry it did not make is never overwritten or removed.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol

from mvd.system import model
from mvd.system.errors import RuntimeFailure

log = logging.getLogger(__name__)

TIMEOUT = 12
MAX_OUTPUT = 1_000_000
_TS_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{1,253}\.ts\.net\.?")


class EdgePort(Protocol):
    """What the service needs from Tailscale; tests replace it."""

    def plan(
        self, old: model.State, new: model.State
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]: ...

    def change(self, mapping: dict[str, Any], on: bool) -> None: ...

    def owned_now(self, mapping: dict[str, Any]) -> bool: ...

    def contradicted_ports(self, mappings: list[dict[str, Any]]) -> set[int]: ...

    def discard(self, mapping: dict[str, Any]) -> None: ...

    def orphans(self, state: model.State) -> list[int]: ...


def target(mapping: dict[str, Any]) -> str:
    return f"http://127.0.0.1:{mapping['backend_port']}"


def ports(node: object) -> set[int]:
    """The listener ports a Serve status uses, without raw or arbitrary values."""
    found: set[int] = set()
    if not isinstance(node, dict):
        return found
    for key in ("TCP", "Web", "AllowFunnel"):
        inner = node.get(key)
        if isinstance(inner, dict):
            for name in inner:
                value = str(name) if key == "TCP" else str(name).rsplit(":", 1)[-1]
                if re.fullmatch(r"[0-9]{1,5}", value):
                    found.add(int(value))
    for key in ("Foreground", "Services"):
        scopes = node.get(key, {})
        if isinstance(scopes, dict):
            for scope in scopes.values():
                found |= ports(scope)
    return found


def mvd_ports(doc: dict[str, Any]) -> set[int]:
    """The listener ports whose entry proxies to the loopback port MVD pairs with it.

    MVD sends a Tailscale port ``p`` to ``http://127.0.0.1:<p + EDGE_BACKEND_OFFSET>``; an
    entry of that shape looks like one that MVD made, whoever made it.
    """
    found: set[int] = set()
    scopes = [doc]
    for key in ("Foreground", "Services"):
        inner = doc.get(key, {})
        if isinstance(inner, dict):
            scopes.extend(v for v in inner.values() if isinstance(v, dict))
    for scope in scopes:
        web = scope.get("Web", {})
        for name, entry in web.items() if isinstance(web, dict) else ():
            port = str(name).rsplit(":", 1)[-1]
            handlers = entry.get("Handlers") if isinstance(entry, dict) else None
            if not port.isdigit() or not isinstance(handlers, dict):
                continue
            wanted = f"http://127.0.0.1:{int(port) + model.EDGE_BACKEND_OFFSET}"
            for handler in handlers.values():
                if isinstance(handler, dict) and handler.get("Proxy") == wanted:
                    found.add(int(port))
    return found


def owned(doc: dict[str, Any], mapping: dict[str, Any]) -> bool:
    """Whether the Serve status holds exactly the entry of this mapping."""
    key = str(mapping["edge_port"])
    tcp = doc.get("TCP", {}).get(key)
    matches = [(h, w) for h, w in doc.get("Web", {}).items() if h.endswith(":" + key)]
    if not isinstance(tcp, dict) or tcp.get("HTTPS") is not True or len(matches) != 1:
        return False
    name, web = matches[0]
    handlers = web.get("Handlers") if isinstance(web, dict) else None
    if (
        not isinstance(handlers, dict)
        or list(handlers) != ["/"]
        or handlers["/"] != {"Proxy": target(mapping)}
    ):
        return False
    is_funnel: bool = doc.get("AllowFunnel", {}).get(name) is True
    return bool(is_funnel == (mapping["access"] == model.FUNNEL))


class Edge:
    """The real thing: the ``tailscale`` command line."""

    def __init__(self, binary: Path | str | None = None) -> None:
        self.binary = (
            str(Path(shutil.which(str(binary)) or str(binary)).resolve()) if binary else None
        )

    def run(self, args: list[str]) -> bytes:
        if not self.binary:
            raise RuntimeFailure("tailscale_off")
        try:
            result = subprocess.run(  # noqa: S603 - fixed arguments, absolute binary
                [self.binary, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeFailure("tailscale_failed") from None
        if result.returncode or len(result.stdout) > MAX_OUTPUT:
            raise RuntimeFailure("tailscale_failed")
        return result.stdout

    def snapshot(self) -> dict[str, Any]:
        try:
            doc = json.loads(self.run(["serve", "status", "--json"]))
        except ValueError:
            raise RuntimeFailure("tailscale_unknown_state") from None
        if doc is None:
            return {}
        if not isinstance(doc, dict) or any(
            doc.get(key) is not None and not isinstance(doc[key], dict)
            for key in ("TCP", "Web", "AllowFunnel", "Foreground", "Services")
        ):
            raise RuntimeFailure("tailscale_unknown_state")
        return {k: v for k, v in doc.items() if v is not None}

    def hostname(self) -> str:
        try:
            info = json.loads(self.run(["status", "--json", "--peers=false"]))
        except ValueError:
            raise RuntimeFailure("tailscale_not_running") from None
        if not isinstance(info, dict) or info.get("BackendState") != "Running":
            raise RuntimeFailure("tailscale_not_running")
        me = info.get("Self")
        name = me.get("DNSName") if isinstance(me, dict) else None
        if not isinstance(name, str) or not _TS_NAME.fullmatch(name.lower()):
            raise RuntimeFailure("tailscale_name")
        return name.rstrip(".").lower()

    def owned_now(self, mapping: dict[str, Any]) -> bool:
        return owned(self.snapshot(), mapping)

    def contradicted_ports(self, mappings: list[dict[str, Any]]) -> set[int]:
        """The ports where an entry sits that is not exactly what the mapping wants.

        One Tailscale status is read for all of them, so the answer is one consistent view.
        """
        doc = self.snapshot()
        present = ports(doc)
        return {m["edge_port"] for m in mappings if m["edge_port"] in present and not owned(doc, m)}

    def plan(
        self, old: model.State, new: model.State
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The entries to take out and to put in, after checks that nothing foreign is hit."""
        a = {m["edge_port"]: m for m in model.ingress(old.routes)}
        b = {m["edge_port"]: m for m in model.ingress(new.routes)}
        remove = [a[n] for n in a if n not in b or a[n]["access"] != b[n]["access"]]
        add = [b[n] for n in b if n not in a or a[n]["access"] != b[n]["access"]]
        if a or b:
            name = self.hostname() if b else None
            if b and any(m["domain"] != name for m in b.values()):
                raise RuntimeFailure("tailscale_name")
            current = self.snapshot()
            leaving = {m["edge_port"] for m in remove}
            gone = ports(current)
            # An entry that is already gone may be removed (the result is what was asked for);
            # an entry that is there but not as MVD made it is never touched.
            if any(
                not owned(current, m)
                and not (m["edge_port"] in leaving and m["edge_port"] not in gone)
                for m in a.values()
            ):
                raise RuntimeFailure("tailscale_drift")
            if any(m["edge_port"] not in a and m["edge_port"] in ports(current) for m in add):
                raise RuntimeFailure("tailscale_port_used")
        return remove, add

    def change(self, mapping: dict[str, Any], on: bool) -> None:
        mode = "funnel" if mapping["access"] == model.FUNNEL else "serve"
        flag = f"--https={mapping['edge_port']}"
        current = self.snapshot()
        seen = mapping["edge_port"] in ports(current)
        if on:
            if seen:
                raise RuntimeFailure("tailscale_port_used")
            self.run([mode, "--bg", flag, target(mapping)])
            after = self.snapshot()
            if not owned(after, mapping):
                # The free-port check does not prove who owns the entry now: another service
                # may have taken or changed it before this confirmation. An entry that fails
                # the ownership check is never switched off here; it is left as it is and the
                # caller pauses changes (``edge_conflict``). Nothing there: not confirmed.
                if mapping["edge_port"] in ports(after):
                    log.error("a Tailscale entry that is not MVD's own was left alone")
                    raise RuntimeFailure("edge_conflict")
                raise RuntimeFailure("tailscale_unconfirmed")
        else:
            if not seen:
                return
            if not owned(current, mapping):
                raise RuntimeFailure("tailscale_drift")
            self.run([mode, flag, "off"])
            if mapping["edge_port"] in ports(self.snapshot()):
                raise RuntimeFailure("tailscale_unconfirmed")

    def discard(self, mapping: dict[str, Any]) -> None:
        """Switch off the entry of this mapping, but only when it is provably MVD's own.

        Provably ours: the handler is exactly the proxy target MVD pairs with this port and
        the Funnel flag matches the access type. An entry on that port that is anything else
        (foreign, ambiguous, a port that was repurposed) is never touched: the call raises
        ``edge_conflict``. A port with no entry is already as wanted. A journal that names a
        port is not proof of ownership: MVD records a port before it checks that it is free.
        """
        doc = self.snapshot()
        if mapping["edge_port"] not in ports(doc):
            return
        if not owned(doc, mapping):
            raise RuntimeFailure("edge_conflict")
        try:
            self.change(mapping, False)  # checks again and confirms the entry is gone
        except RuntimeFailure as problem:
            if problem.code == "tailscale_drift":  # it changed between the two readings
                raise RuntimeFailure("edge_conflict") from None
            raise

    def orphans(self, state: model.State) -> list[int]:
        """Tailscale ports with an entry of MVD's shape that no stored route accounts for."""
        known = {m["edge_port"] for m in model.ingress(state.routes)}
        return sorted(mvd_ports(self.snapshot()) - known)
