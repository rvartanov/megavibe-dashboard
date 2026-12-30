"""What the agent reads on its machine, read only (ADR 0006 decision 4).

- The sites of the local Caddy, from its admin interface (``GET /config/``), with the
  upstreams they proxy to. Nothing is changed.
- The listening TCP ports (``ss -Hltnp``).
- Per site host, the certificate the local Caddy presents (issuer, validity), over a TLS
  handshake with that name to the machine itself.
- The Tailscale Serve and Funnel entries (``tailscale serve status --json``).

Each reader returns what it could read; a reader that fails gives an empty result, so one
missing tool never stops a report. Parsing is split from running a program, for the tests.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import subprocess
import urllib.request
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

MAX_ITEMS = 500
TIMEOUT = 10


def _run(argv: list[str]) -> str | None:
    done = _done(argv)
    return done.stdout if done is not None and done.returncode == 0 else None


def said(argv: list[str]) -> str | None:
    """What a program printed, also when its exit code only says what the answer was."""
    done = _done(argv)
    return None if done is None else done.stdout


def _done(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(  # noqa: S603 - fixed argument lists, no shell
            argv,
            capture_output=True,
            text=True,
            errors="replace",  # a name can be cut in the middle of a character
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


# -- Caddy ------------------------------------------------------------------------------


def caddy_config(admin: str) -> dict[str, Any] | None:
    """The running configuration from Caddy's admin interface, or None."""
    if not admin.startswith(("http://127.0.0.1:", "http://localhost:", "http://[::1]:")):
        return None  # the admin interface is only read on this machine
    try:
        with urllib.request.urlopen(admin.rstrip("/") + "/config/", timeout=TIMEOUT) as answer:  # noqa: S310
            body = json.loads(answer.read(4 * 1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return body if isinstance(body, dict) else None


def _hosts(route: dict[str, Any]) -> list[str]:
    return [
        h
        for m in route.get("match") or []
        if isinstance(m, dict)
        for h in m.get("host") or []
        if isinstance(h, str)
    ]


def _walk(routes: Any, inherited: list[str], by_host: dict[str, set[str]], depth: int = 0) -> None:
    """Visit routes and the routes of their subroute handlers.

    A route's own host matcher applies to everything below it; without one it inherits the
    hosts of the route around it. Each reverse proxy's upstreams belong to those hosts.
    """
    if depth > 16 or not isinstance(routes, list):
        return
    for route in routes:
        if not isinstance(route, dict):
            continue
        hosts = _hosts(route) or inherited
        for host in hosts:
            by_host.setdefault(host[:253], set())
        for handler in route.get("handle") or []:
            if not isinstance(handler, dict):
                continue
            if handler.get("handler") == "reverse_proxy":
                for upstream in handler.get("upstreams") or []:
                    if isinstance(upstream, dict) and isinstance(upstream.get("dial"), str):
                        for host in hosts:
                            by_host[host[:253]].add(upstream["dial"][:200])
            _walk(handler.get("routes"), hosts, by_host, depth + 1)  # subroute


def sites(config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every host name the configuration routes, with its upstreams, sorted by host."""
    if not config:
        return []
    servers = ((config.get("apps") or {}).get("http") or {}).get("servers") or {}
    by_host: dict[str, set[str]] = {}
    for server in servers.values() if isinstance(servers, dict) else []:
        if isinstance(server, dict):
            _walk(server.get("routes"), [], by_host)
    return [
        {"host": host, "managed": False, "upstreams": sorted(ups)[:20]}
        for host, ups in sorted(by_host.items())
    ][:MAX_ITEMS]


def caddy_version(caddy: str | None) -> str | None:
    if not caddy:
        return None
    out = _run([caddy, "version"])
    return out.split()[0][:80] if out and out.split() else None


# -- listeners --------------------------------------------------------------------------


def parse_ss(text: str) -> list[dict[str, Any]]:
    """Lines of ``ss -Hltnp``: state, queues, local address:port, peer, process."""
    found: dict[tuple[str, int], str | None] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        bind, _, port = local.rpartition(":")
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            continue
        bind = bind.strip("[]").split("%", 1)[0] or "*"
        process = None
        rest = " ".join(parts[5:])
        if 'users:(("' in rest:
            process = rest.split('users:(("', 1)[1].split('"', 1)[0][:64] or None
        found.setdefault((bind[:64], int(port)), process)
    return [
        {"bind": bind, "port": port, "process": process}
        for (bind, port), process in sorted(found.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ][:MAX_ITEMS]


def listeners() -> list[dict[str, Any]] | None:
    """None when they could not be read; a machine without a single one is one like that."""
    return parse_ss(_run(["ss", "-Hltnp"]) or "") or None


# -- certificates -----------------------------------------------------------------------


def _name(rdns: Any) -> str | None:
    for rdn in rdns or ():
        for key, value in rdn:
            if key in ("organizationName", "commonName"):
                return str(value)[:200]
    return None


NO_CHECK_TIME = 0x200000  # OpenSSL's X509_V_FLAG_NO_CHECK_TIME; the ssl module has no name


def _presented(host: str, port: int, context: ssl.SSLContext, *, binary: bool = False) -> Any:
    with (
        socket.create_connection(("127.0.0.1", port), timeout=TIMEOUT) as raw,
        context.wrap_socket(raw, server_hostname=host) as tls,
    ):
        return tls.getpeercert(binary_form=binary)


def _unverified(host: str, port: int) -> dict[str, Any] | None:
    """The fields of the certificate presented for ``host`` whoever issued it and however old
    it is. The ssl module only gives the fields of a certificate it accepted, so a second
    handshake accepts exactly the one the first saw; it must still be for this name."""
    anyone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    anyone.check_hostname = False
    anyone.verify_mode = ssl.CERT_NONE  # only to read it: nothing is sent or trusted
    exactly = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    exactly.load_verify_locations(cadata=_presented(host, port, anyone, binary=True))
    exactly.verify_flags |= ssl.VerifyFlags.VERIFY_X509_PARTIAL_CHAIN | NO_CHECK_TIME
    peer: dict[str, Any] | None = _presented(host, port, exactly)
    return peer


def certificate(host: str, port: int = 443) -> dict[str, Any]:
    """The certificate this machine presents for ``host``: issuer, validity, and whether it
    verifies with the system's trust store. One that does not verify (expired, or from an
    authority this machine does not trust) is reported all the same, so an expiry is seen;
    ``verified`` is None and the rest unknown when there is none for this name."""
    found: dict[str, Any] = {
        "host": host,
        "issuer": None,
        "not_before": None,
        "not_after": None,
        "verified": None,
    }
    verified = True
    try:
        try:
            peer = _presented(host, port, ssl.create_default_context())
        except ssl.SSLCertVerificationError:
            verified = False
            peer = _unverified(host, port)
    except (OSError, ValueError):
        return found
    if peer:
        found["verified"] = verified
        found["issuer"] = _name(peer.get("issuer"))
        for key, field in (("not_before", "notBefore"), ("not_after", "notAfter")):
            value = peer.get(field)
            if isinstance(value, str):
                stamp = ssl.cert_time_to_seconds(value)
                found[key] = datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")
    return found


def certificates(hosts: Iterable[str]) -> list[dict[str, Any]]:
    """One entry per public-looking host name (no wildcard, no address)."""
    named = [h for h in hosts if "." in h and "*" not in h and not h.replace(".", "").isdigit()]
    return [certificate(h) for h in named[:MAX_ITEMS]]


# -- Tailscale --------------------------------------------------------------------------


def _serve_scope(scope: dict[str, Any], found: list[dict[str, Any]]) -> None:
    funnel = {
        str(key).rpartition(":")[2]
        for key, on in (scope.get("AllowFunnel") or {}).items()
        if on is True
    }
    web_entries = scope.get("Web") or {}
    for name_port, web in web_entries.items() if isinstance(web_entries, dict) else ():
        port = str(name_port).rpartition(":")[2]
        if not port.isdigit() or not 1 <= int(port) <= 65535 or not isinstance(web, dict):
            continue
        handlers = web.get("Handlers") or {}
        for path, handler in handlers.items() if isinstance(handlers, dict) else ():
            if isinstance(handler, dict):
                target = handler.get("Proxy") or handler.get("Path") or handler.get("Text") or ""
                found.append(
                    {
                        "port": int(port),
                        "target": f"{path} -> {target}"[:200],
                        "funnel": port in funnel,
                    }
                )
    tcp_entries = scope.get("TCP") or {}
    for port, tcp in tcp_entries.items() if isinstance(tcp_entries, dict) else ():
        if (
            str(port).isdigit()
            and 1 <= int(port) <= 65535
            and isinstance(tcp, dict)
            and not tcp.get("HTTPS")
        ):
            target = tcp.get("TCPForward") or tcp.get("TerminateTLS") or ""
            found.append(
                {
                    "port": int(port),
                    "target": f"tcp -> {target}"[:200],
                    "funnel": str(port) in funnel,
                }
            )


def parse_serve(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Serve and Funnel entries from ``tailscale serve status --json``: port, target, funnel.

    Entries live at the top level and inside the ``Foreground`` and ``Services`` scopes; each
    scope has its own Funnel flags.
    """
    if not status:
        return []
    found: list[dict[str, Any]] = []
    _serve_scope(status, found)
    for key in ("Foreground", "Services"):
        scopes = status.get(key) or {}
        for scope in scopes.values() if isinstance(scopes, dict) else ():
            if isinstance(scope, dict):
                _serve_scope(scope, found)
    unique = {(e["port"], e["target"]): e for e in found}
    return sorted(unique.values(), key=lambda e: (e["port"], e["target"]))[:MAX_ITEMS]


def tailscale_entries(tailscale: str | None) -> list[dict[str, Any]]:
    if not tailscale:
        return []
    out = _run([tailscale, "serve", "status", "--json"])
    try:
        return parse_serve(json.loads(out)) if out else []
    except ValueError:
        return []
