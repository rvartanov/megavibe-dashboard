"""Routes, access types, validation and the native Caddy configuration.

Pure code with no side effects. A route sends one host and path to one service on the same
machine (``127.0.0.1:<port>``, loopback only). The access type says who can reach it:

- ``local_http``: the same machine, plain HTTP on loopback.
- ``local_https``: the same machine, HTTPS with Caddy's own local CA.
- ``tailnet``: clients allowed by the tailnet policy (Tailscale Serve, own ``.ts.net`` name).
- ``funnel``: anyone on the internet through Tailscale Funnel.
- ``public``: anyone on the internet, directly, with an ACME certificate for your domain.

``funnel`` and ``public`` make a route public: they need the risky action
``system.route.publish``.
"""

from __future__ import annotations

import difflib
import hashlib
import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from mvd.system.errors import RouteError

LOCAL_HTTP = "local_http"
LOCAL_HTTPS = "local_https"
TAILNET = "tailnet"
FUNNEL = "funnel"
PUBLIC = "public"
# Tailnet clients only, served by a machine's own Caddy with that Caddy's certificate (no
# Tailscale Serve, no edge port). Only routes per machine have it, not the built-in runtime.
TAILNET_HTTPS = "tailnet_https"
ACCESS = (LOCAL_HTTP, LOCAL_HTTPS, TAILNET, FUNNEL, PUBLIC, TAILNET_HTTPS)
PUBLIC_ACCESS = (FUNNEL, PUBLIC)
EDGE_ACCESS = (TAILNET, FUNNEL)
TRANSPORT = ("http", "https")
DOMAIN_MODES = ("existing", "new")

# Names that never get a public certificate.
_RESERVED_PUBLIC = (
    "localhost",
    "local",
    "test",
    "internal",
    "invalid",
    "example",
    "onion",
    "arpa",
    "lan",
    "ts.net",  # Tailscale's own names: those go through tailnet and funnel, never direct public
    "example.com",
    "example.net",
    "example.org",
)
FUNNEL_PORTS = (8443, 10000)  # 443 is intentionally outside this domain's scope.
EDGE_BACKEND_OFFSET = 20_000
EDGE_MIN, EDGE_MAX = 1024, 65_535 - EDGE_BACKEND_OFFSET
ADMIN_PORTS = (2019, 2375, 2376)  # Caddy's and Docker's own admin interfaces
MAX_ROUTES = 200

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_SEGMENT = re.compile(r"[A-Za-z0-9._~-]{1,120}", re.ASCII)
ROUTE_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)


@dataclass(frozen=True)
class Route:
    id: str
    domain: str
    path: str
    port: int
    transport: str
    access: str
    edge_port: int | None

    @property
    def public(self) -> bool:
        return self.access in PUBLIC_ACCESS

    @property
    def tls(self) -> str:
        """Who manages the HTTPS certificate: ``off``, ``internal``, ``tailscale``, ``acme``
        or ``machine`` (the machine's own Caddy)."""
        return {
            LOCAL_HTTP: "off",
            LOCAL_HTTPS: "internal",
            PUBLIC: "acme",
            TAILNET_HTTPS: "machine",
        }.get(self.access, "tailscale")

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "domain": self.domain,
            "path": self.path,
            "port": self.port,
            "transport": self.transport,
            "access": self.access,
            "edge_port": self.edge_port,
            "public": self.public,
            "tls": self.tls,
        }

    def stored(self) -> dict[str, Any]:
        """What the store keeps: the fields, nothing derived."""
        return {
            "id": self.id,
            "domain": self.domain,
            "path": self.path,
            "port": self.port,
            "transport": self.transport,
            "access": self.access,
            "edge_port": self.edge_port,
        }


@dataclass(frozen=True)
class State:
    """The routes of one revision. Revision 0 is the empty start."""

    revision: int = 0
    routes: tuple[Route, ...] = ()

    def by_id(self) -> dict[str, Route]:
        return {r.id: r for r in self.routes}


@dataclass(frozen=True)
class Change:
    """One edit of the routes: ``save_route``, ``remove_route`` or ``rollback``."""

    action: str
    route: Mapping[str, Any] | None = None
    route_id: str | None = None


# -- field checks --------------------------------------------------------------------------


def host(value: object) -> str:
    if not isinstance(value, str) or not value.isascii() or not 1 <= len(value) <= 253:
        raise RouteError("host_invalid")
    name = value.lower()
    if any(not _HOST_LABEL.fullmatch(label) for label in name.split(".")):
        raise RouteError("host_invalid")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if name.rsplit(".", 1)[-1].isdigit():
            raise RouteError("host_invalid") from None
    else:
        raise RouteError("host_invalid")
    return name


def path(value: object) -> str:
    if value == "/":
        return "/"
    if not isinstance(value, str) or not value.startswith("/") or not 2 <= len(value) <= 255:
        raise RouteError("path_invalid")
    for segment in value[1:].split("/"):
        if not _SEGMENT.fullmatch(segment) or segment in (".", ".."):
            raise RouteError("path_invalid")
    return value


def port(value: object, code: str = "port_invalid", low: int = 1, high: int = 65_535) -> int:
    if type(value) is not int or not low <= value <= high:
        raise RouteError(code)
    return value


def route_id(value: object) -> str:
    if not isinstance(value, str) or not ROUTE_ID.fullmatch(value):
        raise RouteError("route_id_invalid")
    return value


def _choice(value: object, options: tuple[str, ...], code: str) -> str:
    if not isinstance(value, str) or value not in options:
        raise RouteError(code)
    return value


def parse_route(values: Mapping[str, Any], rid: str) -> Route:
    """A route from user input; every field is checked, nothing is guessed."""
    name = host(values.get("domain"))
    where = path(values.get("path", "/"))
    target = port(values.get("port"))
    transport = _choice(values.get("transport", "http"), TRANSPORT, "transport_invalid")
    access = _choice(values.get("access"), ACCESS, "access_invalid")
    given = values.get("edge_port")
    edge: int | None = None
    if access == TAILNET:
        edge = port(given, "edge_port_invalid", EDGE_MIN, EDGE_MAX)
    elif access == FUNNEL:
        edge = port(given, "edge_port_invalid")
        if edge not in FUNNEL_PORTS:
            raise RouteError("funnel_port_invalid")
    elif given is not None:
        raise RouteError("edge_port_not_allowed")
    if access == PUBLIC and (
        "." not in name or any(name == n or name.endswith("." + n) for n in _RESERVED_PUBLIC)
    ):
        raise RouteError("public_name_needed")
    return Route(rid, name, where, target, transport, access, edge)


def check_state(routes: tuple[Route, ...]) -> None:
    """The rules over all routes together."""
    if len(routes) > MAX_ROUTES:
        raise RouteError("too_many_routes")
    ids: set[str] = set()
    keys: set[tuple[str, str, str]] = set()
    edge_ports: set[int] = set()
    for r in routes:
        key = (r.access, r.domain, r.path.casefold())
        if r.id in ids or key in keys:
            raise RouteError("route_duplicate")
        ids.add(r.id)
        keys.add(key)
        if r.edge_port is not None:
            if r.edge_port in edge_ports:
                raise RouteError("edge_port_taken")
            edge_ports.add(r.edge_port)
        if r.port in ADMIN_PORTS:
            raise RouteError("admin_port")
    # Caddy picks one certificate policy per name, and one HTTPS site per name.
    seen: dict[str, str] = {}
    for r in routes:
        https = r.access in (LOCAL_HTTPS, PUBLIC, TAILNET_HTTPS)
        if https and seen.setdefault(r.domain, r.access) != r.access:
            raise RouteError("tls_conflict")
    # No recursion through the dedicated listeners for Tailscale.
    forwarded = {e + EDGE_BACKEND_OFFSET for e in edge_ports}
    if any(r.port in forwarded for r in routes):
        raise RouteError("port_reserved")


def propose(state: State, change: Change) -> State:
    """The next state for a change; the given state is not touched."""
    routes = list(state.routes)
    if change.action == "save_route":
        values = change.route or {}
        rid = values.get("id")
        if rid in (None, ""):
            # Not random: a reviewed change must produce the same new route when it is applied.
            seed = json.dumps([state.revision, sorted(values.items())], default=str)
            routes.append(parse_route(values, hashlib.sha256(seed.encode()).hexdigest()[:32]))
        else:
            rid = route_id(rid)
            for i, current in enumerate(routes):
                if current.id == rid:
                    routes[i] = parse_route(values, rid)
                    break
            else:
                raise RouteError("route_unknown")
    elif change.action == "remove_route":
        rid = route_id(change.route_id)
        if not any(r.id == rid for r in routes):
            raise RouteError("route_unknown")
        routes = [r for r in routes if r.id != rid]
    else:
        raise RouteError("access_invalid")
    result = tuple(routes)
    check_state(result)
    return replace(state, revision=state.revision + 1, routes=result)


def exposed(old: State, new: State) -> bool:
    """Whether the change decides what the public sees (so it needs the publish action).

    That is the case when a route is public that was not exactly this public before, and when
    a direct public route is removed or made private while its host keeps another direct
    public route: a request for the removed path then falls through to the less specific route
    that is left. Only direct public routes (access ``public``) can shadow each other on a
    host; a funnel route has its own Tailscale port and shadows nothing.
    """
    before = old.by_id()
    if any(r.public and before.get(r.id) != r for r in new.routes):
        return True
    after = new.by_id()
    still_public = {r.domain for r in new.routes if r.access == PUBLIC}
    for r in old.routes:
        kept = after.get(r.id)
        if (
            r.access == PUBLIC
            and (kept is None or kept.access != PUBLIC)
            and r.domain in still_public
        ):
            return True
    return False


def diff(old: State, new: State) -> str:
    """A unified diff of the two route lists, for the preview."""

    def lines(state: State) -> list[str]:
        doc = [r.stored() for r in sorted(state.routes, key=lambda r: r.id)]
        return (json.dumps(doc, indent=2, sort_keys=True) + "\n").splitlines(True)

    return "".join(difflib.unified_diff(lines(old), lines(new), "active", "proposal"))[:28000]


# -- the Caddy configuration ---------------------------------------------------------------


def ingress(routes: tuple[Route, ...]) -> list[dict[str, Any]]:
    """The edge-to-loopback mappings of the Tailscale routes; informational."""
    return [
        {
            "route_id": r.id,
            "access": r.access,
            "edge_port": r.edge_port,
            "backend_port": (r.edge_port or 0) + EDGE_BACKEND_OFFSET,
            "path": r.path,
            "domain": r.domain,
        }
        for r in sorted(routes, key=lambda x: x.edge_port or 0)
        if r.edge_port is not None
    ]


def _proxy_route(route: Route, name: str | None = None) -> dict[str, Any]:
    matcher: dict[str, Any] = {}
    if name:
        matcher["host"] = [name]
    matcher["path"] = [route.path, route.path + "/*"] if route.path != "/" else ["/*"]
    proxy: dict[str, Any] = {
        "handler": "reverse_proxy",
        "upstreams": [{"dial": f"127.0.0.1:{route.port}"}],
    }
    if route.transport == "https":
        # The upstream must present a certificate valid for 127.0.0.1; no skip-verify.
        proxy["transport"] = {"protocol": "http", "tls": {}}
    return {"match": [matcher], "handle": [proxy], "terminal": True}


def _server(
    listen_port: int, routes: list[dict[str, Any]], bind: str = "127.0.0.1"
) -> dict[str, Any]:
    # A rejected host or path must never fall back to another site's backend.
    closing = {"handle": [{"handler": "static_response", "status_code": "404"}], "terminal": True}
    return {
        "listen": [f"{bind}:{listen_port}"],
        "protocols": ["h1", "h2"],
        "automatic_https": {"disable": True},
        "routes": [*routes, closing],
    }


def _order(r: Route) -> tuple[str, int, str]:
    return (r.domain, -len(r.path), r.path)


def render_caddy(
    routes: tuple[Route, ...],
    local_port: int,
    *,
    public_http_port: int | None = None,
    public_https_port: int | None = None,
) -> dict[str, Any]:
    """The native Caddy JSON for the routes (the admin socket is added by the runtime).

    Only loopback listeners, unless direct public routes exist and the installation gave
    both public ports; then those two listen on all interfaces. Delivering TCP 80 and 443 to
    them is the operator's job.
    """
    check_state(routes)
    if any(r.access == TAILNET_HTTPS for r in routes):
        raise RouteError("access_runtime")  # only a machine's own Caddy serves these
    local = port(local_port, "ports_clash", 1024)
    internal = [r for r in routes if r.access == LOCAL_HTTPS]
    direct = sorted((r for r in routes if r.access == PUBLIC), key=_order)
    edges = ingress(routes)
    listeners = {local}
    pub_http = pub_https = 0
    if direct:
        if public_http_port is None or public_https_port is None:
            raise RouteError("public_not_enabled")
        pub_http = port(public_http_port, "ports_clash", 1024)
        pub_https = port(public_https_port, "ports_clash", 1024)
        if pub_http == pub_https or {pub_http, pub_https} & listeners:
            raise RouteError("ports_clash")
        listeners.update((pub_http, pub_https))
    local_tls = 0
    if internal:
        local_tls = port(local + 1, "ports_clash")
        if local_tls in listeners:
            raise RouteError("ports_clash")
        listeners.add(local_tls)
    for edge in edges:
        backend = int(edge["backend_port"])
        if backend in listeners or int(edge["edge_port"]) in listeners:
            raise RouteError("ports_clash")
        listeners.add(backend)
    if any(r.port in listeners for r in routes):
        raise RouteError("port_reserved")

    plain = sorted((r for r in routes if r.access == LOCAL_HTTP), key=_order)
    servers: dict[str, Any] = {"local": _server(local, [_proxy_route(r, r.domain) for r in plain])}
    apps: dict[str, Any] = {"http": {"servers": servers}}
    if internal:
        secure = [_proxy_route(r, r.domain) for r in sorted(internal, key=_order)]
        servers["local_https"] = _server(local_tls, secure)
        servers["local_https"].update(
            automatic_https={"disable_redirects": True},
            tls_connection_policies=[{}],
            strict_sni_host=True,
        )
        apps["tls"] = {
            "automation": {
                "policies": [
                    {
                        "subjects": sorted({r.domain for r in internal}),
                        "issuers": [{"module": "internal"}],
                    }
                ]
            }
        }
        apps["pki"] = {"certificate_authorities": {"local": {"install_trust": False}}}
    if direct:
        apps["http"].update(http_port=pub_http, https_port=pub_https)
        redirects = [
            {
                "match": _proxy_route(r, r.domain)["match"],
                "handle": [
                    {
                        "handler": "static_response",
                        "status_code": "308",
                        "headers": {"Location": [f"https://{r.domain}" + "{http.request.uri}"]},
                    }
                ],
                "terminal": True,
            }
            for r in direct
        ]
        servers["public_http"] = _server(pub_http, redirects, bind="0.0.0.0")  # noqa: S104
        servers["public_https"] = _server(
            pub_https,
            [_proxy_route(r, r.domain) for r in direct],
            bind="0.0.0.0",  # noqa: S104
        )
        servers["public_https"].update(
            automatic_https={"disable_redirects": True},
            tls_connection_policies=[{}],
            strict_sni_host=True,
        )
        tls = apps.setdefault("tls", {"automation": {"policies": []}})
        tls["automation"]["policies"].append(
            {
                "subjects": sorted({r.domain for r in direct}),
                "issuers": [
                    {
                        "module": "acme",
                        "challenges": {
                            "http": {"alternate_port": pub_http},
                            "tls-alpn": {"alternate_port": pub_https},
                        },
                    }
                ],
            }
        )
    by_id = {r.id: r for r in routes}
    for edge in edges:
        servers[f"edge_{edge['edge_port']}"] = _server(
            int(edge["backend_port"]), [_proxy_route(by_id[str(edge["route_id"])])]
        )
    return {"apps": apps}
