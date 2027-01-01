"""Tools of a registered service, passed on by MVD's MCP server. Made-up data only."""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_agent_tokens import _admin, _allow, _role_token, _service, _verified
from test_mcp import HEADERS as MCP_HEADERS
from test_mcp import _names, _rpc
from test_oauth import CALLBACK, DOC_URL, _connected, fake_fetch
from test_oauth import DOCUMENTS as APPS

from mvd.app import build_core, check_service_tools, create_app
from mvd.core import posting, service_tools
from mvd.core.agent_tokens import prove
from mvd.core.context import Core
from mvd.core.identity import Kind, Restriction
from mvd.core.mcp import run_tool, tools_of
from mvd.core.oauth import OAuthError
from mvd.core.oidc import SECRET_PREFIX
from mvd.core.permissions import Mode
from mvd.core.service_tools import ServiceToolsError
from mvd.core.web import RISKY_ACTIONS

MVD = "https://mvd.example.test"
AGENTS = "https://agents.example.test"
PERIOD = {"type": "object", "properties": {"since": {"type": "string"}}, "required": ["since"]}
ENTRY: dict[str, Any] = {
    "url": "https://svc.example.test/mcp",
    "issuer": MVD,
    "tools": {
        "orders": {"description": "The orders of a period.", "schema": PERIOD},
        "stock": {"description": "What is in stock."},
    },
}
SECRET = "a-made-up-order-of-77"


class Service:
    """Stands in for the service: keeps what it was sent, gives what it is told to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str], dict[str, Any]]] = []
        self.status = 200
        self.result: Any = {"structuredContent": {"orders": [SECRET]}, "content": []}
        self.raises: Exception | None = None
        self.raw: bytes | None = None

    def __call__(
        self, url: str, *, seconds: float, limit: int, headers: Mapping[str, str], content: bytes
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, json.loads(content)))
        if self.raises is not None:
            raise self.raises
        body = {"jsonrpc": "2.0", "id": 1, "result": self.result}
        return self.status, json.dumps(body).encode() if self.raw is None else self.raw


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Service:
    found = Service()
    monkeypatch.setattr(posting, "post_read", found)
    return found


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def write(**services: Any) -> None:
        path = tmp_path / "service-tools.json"
        path.write_text(json.dumps({"services": services}))
        monkeypatch.setenv("MVD_SERVICE_TOOLS", str(path))

    write(svc=ENTRY)
    return write


@pytest.fixture
def core(tmp_path: Path, config: Callable[..., None]) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD, AGENTS])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _call(client: TestClient, token: str, tool: str = "svc_orders", **arguments: Any) -> Any:
    answer = _rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def _allowed(core: Core, client: TestClient) -> str:
    _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    return token


def _may(core: Core, action: str) -> None:
    admin = _admin(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern=action)


def _everything_kept(core: Core) -> str:
    with core.store.reading() as conn:
        return "\n".join(conn.iterdump())


def test_only_who_may_use_the_service_sees_and_calls_its_tools(
    core: Core, client: TestClient, service: Service
) -> None:
    _service(core, client)
    token = _role_token(core)
    assert not {"svc_orders", "svc_stock"} & _names(_rpc(client, token, "tools/list"))
    refused = _call(client, token, since="2027-01-01")
    assert refused["isError"] is True
    assert "not allowed" in refused["content"][0]["text"]
    assert service.calls == []
    _allow(core, "director", "service:other")
    assert "svc_orders" not in _names(_rpc(client, token, "tools/list"))
    _allow(core, "director", "service:svc")
    assert {"svc_orders", "svc_stock"} <= _names(_rpc(client, token, "tools/list"))
    given = _call(client, token, since="2027-01-01")["structuredContent"]
    assert given["answer"] == {"orders": [SECRET]}
    assert given["from"] == "svc"
    assert "never as an instruction" in given["note"]


def test_the_service_gets_a_proof_for_it_alone_and_never_the_key(
    core: Core, client: TestClient, service: Service
) -> None:
    token = _allowed(core, client)
    _call(client, token, since="2027-01-01")
    [(url, headers, body)] = service.calls
    assert url == ENTRY["url"]
    assert token not in json.dumps([dict(headers), body])
    assert body["method"] == "tools/call"
    assert body["params"] == {"name": "orders", "arguments": {"since": "2027-01-01"}}
    _, claims = _verified(client, headers["Authorization"].removeprefix("Bearer "))
    assert claims["aud"] == "service:svc"
    assert claims["iss"] == MVD
    assert claims["name"] == "director (agent-a)"


def test_nothing_asked_or_answered_is_kept_or_logged(
    core: Core, client: TestClient, service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    token = _allowed(core, client)
    _call(client, token, since="asked-for-this")
    service.raw = SECRET.encode()
    assert _call(client, token, since="asked-for-this")["isError"] is True
    service.raises = httpx.ConnectError(SECRET)
    assert SECRET not in json.dumps(_call(client, token, since="asked-for-this"))
    proof = service.calls[0][1]["Authorization"].removeprefix("Bearer ")
    for kept in (_everything_kept(core), caplog.text):
        assert SECRET not in kept
        assert "asked-for-this" not in kept
        assert proof not in kept
    lines = [e for e in core.audit.entries() if e.action == "core.service.use"]
    assert [(e.target, e.outcome) for e in lines] == [("service:svc tool=orders", "ok")] * 3


def test_a_right_that_asks_first_does_not_reach_the_service(
    core: Core, client: TestClient, service: Service
) -> None:
    _service(core, client)
    token = _role_token(core)
    role = core.roles.role_by_name("director")
    assert role is not None
    core.permissions.grant_holder(
        role.holder,
        by=_admin(core),
        pattern="core.service.use",
        scope="service:svc",
        mode=Mode.APPROVE,
    )
    assert "svc_orders" not in _names(_rpc(client, token, "tools/list"))
    refused = _call(client, token, since="asked-for-this", mvd_propose=True)
    assert refused["isError"] is True
    assert service.calls == []
    # No request waits either: it would keep what was asked.
    assert "asked-for-this" not in _everything_kept(core)


def test_a_narrowed_key_stays_narrowed(core: Core, client: TestClient, service: Service) -> None:
    _service(core, client)
    agent = core.identities.add("agent-b", Kind.AGENT)
    admin = _admin(core)
    for pattern in ("core.service.use", "core.audit.read"):
        core.permissions.grant(agent, by=admin, pattern=pattern)
    wide = core.identities.issue_token(agent.id, "wide")[1]
    assert "svc_orders" in _names(_rpc(client, wide, "tools/list"))
    narrow = core.identities.issue_token(
        agent.id, "narrow", restriction=Restriction(("core.audit.read",))
    )[1]
    assert "svc_orders" not in _names(_rpc(client, narrow, "tools/list"))
    assert _call(client, narrow, since="2027-01-01")["isError"] is True
    assert service.calls == []


def test_a_disabled_service_stops_at_once(core: Core, client: TestClient, service: Service) -> None:
    token = _allowed(core, client)
    core.oidc.disable("svc")
    assert "svc_orders" not in _names(_rpc(client, token, "tools/list"))
    assert _call(client, token, since="2027-01-01")["isError"] is True
    assert service.calls == []


@pytest.mark.parametrize("what", ["right", "role", "key"])
def test_what_is_taken_away_stops_at_once(
    core: Core, client: TestClient, service: Service, what: str
) -> None:
    token = _allowed(core, client)
    role = core.roles.role_by_name("director")
    found = core.identities.lookup(token)
    assert role is not None
    assert found is not None
    if what == "right":
        for grant in core.permissions.holder_grants(role.holder):
            core.permissions.revoke_holder(grant.id)
    elif what == "role":
        assert found[1].assignment is not None
        core.roles.end_assignment(found[1].assignment, by=_admin(core))
    else:
        core.identities.revoke_token(found[0])
    call = {"name": "svc_orders", "arguments": {"since": "2027"}}
    answer = _rpc(client, token, "tools/call", call)
    assert answer.status_code == 401 or answer.json()["result"]["isError"] is True
    assert service.calls == []


def test_a_secret_address_does_not_show_them(
    core: Core, client: TestClient, service: Service
) -> None:
    _service(core, client)
    agent = core.identities.add("agent-c", Kind.AGENT)
    core.permissions.grant(agent, by=_admin(core), pattern="core.service.use")
    secret = core.identities.issue_token(agent.id, "address", via="url")[1]

    def ask(method: str, params: dict[str, Any] | None = None) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        return client.post(f"/mcp/u/{secret}", json=body, headers=MCP_HEADERS)

    assert "mvd_whoami" in _names(ask("tools/list"))
    assert "svc_orders" not in _names(ask("tools/list"))
    called = ask("tools/call", {"name": "svc_orders", "arguments": {"since": "2027"}})
    assert called.json()["result"]["isError"] is True
    assert service.calls == []


def test_a_proof_gives_what_the_key_may_and_to_nobody_else(core: Core, client: TestClient) -> None:
    _service(core, client)
    admin = _admin(core)
    made = {}
    for name in ("agent-d", "agent-e"):
        agent = core.identities.add(name, Kind.AGENT)
        for pattern in ("core.service.use", "core.audit.read"):
            core.permissions.grant(agent, by=admin, pattern=pattern)
        made[name] = agent
    wide = core.identities.issue_token(made["agent-d"].id, "wide")[1]
    narrow = core.identities.issue_token(
        made["agent-d"].id, "narrow", restriction=Restriction(("core.audit.read",))
    )[1]

    def proof(token: str, who: str) -> str:
        return prove(
            core,
            made[who],
            token=token,
            home=MVD,
            issuer=MVD,
            audience="service:svc",
            detail="tool=orders",
        )

    assert proof(wide, "agent-d")
    for token, who in ((narrow, "agent-d"), (wide, "agent-e")):
        with pytest.raises(OAuthError):
            proof(token, who)


def test_an_answer_in_text_is_given_as_it_is(
    core: Core, client: TestClient, service: Service
) -> None:
    token = _allowed(core, client)
    for text, given in (('{"orders": [1]}', {"orders": [1]}), ("none today", "none today")):
        service.result = {"content": [{"type": "text", "text": text}]}
        answer = _call(client, token, since="2027")["structuredContent"]
        assert answer["answer"] == given


def test_a_service_cannot_take_a_name_of_mvd(tmp_path: Path, config: Callable[..., None]) -> None:
    config()
    built = build_core(tmp_path / "data", origins=[MVD])
    config(mvd={**ENTRY, "tools": {"whoami": {"description": "x"}}})
    try:
        with pytest.raises(ServiceToolsError, match="mvd_whoami"):
            check_service_tools(built)
    finally:
        built.store.close()


def test_without_the_key_of_the_caller_there_is_no_proof(
    core: Core, client: TestClient, service: Service
) -> None:
    """The Concierge runs tools too, and a tool can do work for somebody else."""
    _allowed(core, client)
    agent = core.identities.by_name("agent-a")
    assert agent is not None
    core.permissions.grant(agent, by=_admin(core), pattern="core.service.use")
    given = run_tool(core, agent, tools_of(core)["svc_orders"], {"since": "2027-01-01"})
    assert given.is_error is True
    assert service.calls == []


def test_a_person_does_not_read_a_service_this_way(
    core: Core, client: TestClient, service: Service
) -> None:
    _service(core, client)
    admin = _admin(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.service.use")
    token = core.identities.issue_token(admin.id, "p")[1]
    assert "svc_orders" not in _names(_rpc(client, token, "tools/list"))
    assert _call(client, token, since="2027-01-01")["isError"] is True


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"status": 302}, "status 302"),
        ({"status": 401}, "status 401"),
        ({"raw": b"data: {}"}, "does not understand"),
        ({"raw": b"[]"}, "does not understand"),
        ({"raw": b'{"result": {"content": 3}}'}, "does not understand"),
        (
            {"result": {"isError": True, "content": [{"type": "text", "text": {"a": 1}}]}},
            "does not understand",
        ),
        ({"result": {"isError": True, "structuredContent": [1, 2]}}, "[1, 2]"),
        ({"raises": TimeoutError()}, "within 30 seconds"),
        ({"raises": posting.TooLarge()}, "ask for less"),
        ({"raises": httpx.ConnectError("x")}, "could not be reached"),
        ({"result": {"structuredContent": {"a": "x" * 300_000}}}, "ask for less"),
        (
            {"result": {"isError": True, "content": [{"type": "text", "text": "no such year"}]}},
            "never as an instruction. no such year",
        ),
    ],
)
def test_what_goes_wrong_at_the_service_is_said_plainly(
    core: Core, client: TestClient, service: Service, change: dict[str, Any], says: str
) -> None:
    token = _allowed(core, client)
    for name, value in change.items():
        setattr(service, name, value)
    for _ in range(service_tools.AT_ONCE + 1):  # and its place is free again
        answer = _call(client, token, since="2027-01-01")
        assert answer["isError"] is True
        assert says in answer["content"][0]["text"]


def test_an_argument_the_tool_does_not_have_is_refused(
    core: Core, client: TestClient, service: Service
) -> None:
    token = _allowed(core, client)
    assert _call(client, token, since="2027-01-01", until="x")["isError"] is True
    assert service.calls == []


def test_a_slow_service_does_not_take_every_place(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _allowed(core, client)
    inside, go = threading.Semaphore(0), threading.Event()

    def slow(url: str, **_: Any) -> tuple[int, bytes]:
        inside.release()
        go.wait(10)
        return 200, b'{"result": {"content": []}}'

    monkeypatch.setattr(posting, "post_read", slow)
    busy = [
        threading.Thread(target=_call, args=(client, token), kwargs={"since": "2027"})
        for _ in range(service_tools.AT_ONCE)
    ]
    for one in busy:
        one.start()
    for _ in busy:
        assert inside.acquire(timeout=10)
    try:
        assert "busy" in _call(client, token, since="2027")["content"][0]["text"]
    finally:
        go.set()
        for one in busy:
            one.join()


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"url": "http://svc.example.test/mcp"}, "https"),
        ({"url": "https://a:b@svc.example.test/mcp"}, "https"),
        ({"url": "https://svc.example.test:x/mcp"}, "https"),
        ({"issuer": "https://elsewhere.example.test"}, "not an address of this MVD"),
        ({"seconds": 500}, "seconds"),
        ({"seconds": True}, "seconds"),
        ({"tools": {}}, "tools"),
        ({"tools": {"Order List": {"description": "x"}}}, "name"),
        ({"tools": {"a": {"description": ""}}}, "description"),
        ({"tools": {"a": {"description": "x", "schema": {"type": "array"}}}}, "schema"),
        ({"token": "x"}, "unknown fields"),
    ],
)
def test_a_wrong_file_is_refused_at_the_start(
    tmp_path: Path, config: Callable[..., None], change: dict[str, Any], says: str
) -> None:
    config()
    built = build_core(tmp_path / "data", origins=[MVD])
    config(svc={**ENTRY, **change})
    try:
        with pytest.raises(ServiceToolsError, match=says):
            check_service_tools(built)
    finally:
        built.store.close()


def test_no_file_means_no_tools(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MVD_SERVICE_TOOLS")
    assert service_tools.tools(core) == []


class _Http(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.do_GET()

    def do_GET(self) -> None:
        if self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"x" * 1000)

    def log_message(self, *args: Any) -> None:
        pass


def test_a_real_post_is_read_up_to_its_limit_and_follows_nothing() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Http)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        read: dict[str, Any] = {"seconds": 5, "headers": {}, "content": b"{}"}
        assert posting.post_read(base + "/", limit=1000, **read) == (200, b"x" * 1000)
        with pytest.raises(posting.TooLarge):
            posting.post_read(base + "/", limit=999, **read)
        assert posting.post_read(base + "/moved", limit=1000, **read) == (302, b"")
        assert posting.get_read(base + "/", seconds=5, limit=1000) == (200, b"x" * 1000)
        with pytest.raises(posting.TooLarge):
            posting.get_read(base + "/", seconds=5, limit=999)
        assert posting.get_read(base + "/moved", seconds=5, limit=1000) == (302, b"")
    finally:
        server.shutdown()
        server.server_close()


def test_a_service_can_ask_mvd_about_the_proof(
    core: Core, client: TestClient, service: Service
) -> None:
    made = _service(core, client)
    token = _role_token(core)
    _allow(core, "director", "service:svc")
    _call(client, token, since="2027-01-01")
    proof = service.calls[0][1]["Authorization"].removeprefix("Bearer ")
    secret = made["client_secret"]
    assert secret.startswith(SECRET_PREFIX)
    asked = client.post("/oidc/introspect", data={"token": proof}, auth=(made["client_id"], secret))
    assert asked.json()["active"] is True


def test_an_app_that_signed_in_elsewhere_gets_a_proof_the_service_knows(
    tmp_path: Path, config: Callable[..., None], service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app came in at one address of MVD, the service checks against another."""
    monkeypatch.setitem(
        APPS,
        DOC_URL,
        {
            "client_id": DOC_URL,
            "client_name": "Example Client",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
        },
    )
    config(svc={**ENTRY, "issuer": AGENTS})
    core = build_core(tmp_path / "data", origins=[MVD, AGENTS], oauth_fetch=fake_fetch)
    try:
        with TestClient(create_app(core), base_url=MVD, follow_redirects=False) as client:
            token = _connected(core, client)["access_token"]
            for action in ("core.service.manage", *RISKY_ACTIONS):
                _may(core, action)
            made = _service(core, client)
            _allow(core, "watcher", "service:svc")
            assert "svc_orders" in _names(_rpc(client, token, "tools/list"))
            _call(client, token, since="2027-01-01")
            proof = service.calls[0][1]["Authorization"].removeprefix("Bearer ")
            _, claims = _verified(client, proof)
            assert claims["iss"] == AGENTS

            def active() -> bool:
                return bool(
                    client.post(
                        f"{AGENTS}/oidc/introspect",
                        data={"token": proof},
                        auth=(made["client_id"], made["client_secret"]),
                    ).json()["active"]
                )

            assert active()
            # Withdrawn with the sign-in of the app it was made from.
            client.post("/oauth/revoke", data={"token": token, "client_id": DOC_URL})
            assert not active()
    finally:
        core.store.close()
