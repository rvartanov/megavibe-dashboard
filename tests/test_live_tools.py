"""Tools that come and go while MVD runs, and the proof that goes with a call to a module (ADR
0027 decisions 8, 10 and 18). Made-up data only."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_agent_tokens import _admin, _role_token, _service
from test_mcp import HEADERS, _names, _rpc

from mvd.app import DOMAINS, build_core, create_app
from mvd.core.agent_tokens import _b64d, introspect
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import on_private
from mvd.core.module_calls import CALL_SECONDS, TYPE, sign_call
from mvd.core.tools import Tool

MVD = "https://mvd.example.test"
OPEN = "https://open.example.test"


class Live:
    """What the sample domain offers now."""

    def __init__(self) -> None:
        self.offer: Callable[[Principal], Sequence[Tool]] = lambda who: ()
        self.private: list[bool] = []

    def tool(self, name: str, action: str = "core.audit.read") -> Tool:
        def run(who: Principal, arguments: Mapping[str, Any]) -> str:
            self.private.append(on_private())
            return "done"

        return Tool(name, "x", run, action=action)


@pytest.fixture
def live() -> Live:
    return Live()


@pytest.fixture
def core(tmp_path: Path, live: Live) -> Iterator[Core]:
    sample = Domain(
        name="sample",
        label="domain.ai",
        icon="bot",
        live_tools=lambda core, who: live.offer(who),
    )
    built = build_core(
        tmp_path / "data", origins=[MVD, OPEN], public_origins=[OPEN], domains=(*DOMAINS, sample)
    )
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _agent(core: Core, name: str, *patterns: str) -> str:
    agent = core.identities.add(name, Kind.AGENT)
    for pattern in patterns:
        core.permissions.grant(agent, by=_admin(core), pattern=pattern)
    return core.identities.issue_token(agent.id, "t")[1]


def _call(client: TestClient, token: str, name: str) -> Any:
    return _rpc(client, token, "tools/call", {"name": name, "arguments": {}}).json()


def test_a_tool_comes_and_goes_without_a_restart(
    core: Core, client: TestClient, live: Live
) -> None:
    token = _agent(core, "agent-a", "core.audit.read")
    assert "sample_one" not in _names(_rpc(client, token, "tools/list"))
    live.offer = lambda who: [live.tool("sample_one")]
    assert "sample_one" in _names(_rpc(client, token, "tools/list"))
    assert _call(client, token, "sample_one")["result"]["content"][0]["text"] == '"done"'
    live.offer = lambda who: ()
    assert "sample_one" not in _names(_rpc(client, token, "tools/list"))
    assert "unknown tool" in _call(client, token, "sample_one")["error"]["message"]


def test_it_is_for_the_caller_who_may(core: Core, client: TestClient, live: Live) -> None:
    live.offer = lambda who: [live.tool("sample_one")] if who.name == "agent-a" else []
    other = _agent(core, "agent-b", "core.audit.read")
    assert "unknown tool" in _call(client, other, "sample_one")["error"]["message"]
    without = _agent(core, "agent-a")
    assert "sample_one" not in _names(_rpc(client, without, "tools/list"))


def test_it_never_takes_a_name_or_the_rest_down(core: Core, client: TestClient, live: Live) -> None:
    token = _agent(core, "agent-a", "core.audit.read")
    live.offer = lambda who: [
        live.tool("mvd_whoami"),
        live.tool("sample_bad", "sample.nothing.read"),
        live.tool("sample_one"),
        live.tool("sample_one"),
    ]
    listed = _rpc(client, token, "tools/list").json()["result"]["tools"]
    names = [t["name"] for t in listed]
    assert names.count("mvd_whoami") == names.count("sample_one") == 1
    assert "sample_bad" not in names
    assert "done" not in json.dumps(_call(client, token, "mvd_whoami"))

    def broken(who: Principal) -> Sequence[Tool]:
        raise RuntimeError("made up")

    live.offer = broken
    assert "mvd_whoami" in _names(_rpc(client, token, "tools/list"))


def test_a_tool_knows_whether_the_entrance_is_private(
    core: Core, client: TestClient, live: Live
) -> None:
    live.offer = lambda who: [live.tool("sample_one")]
    token = _agent(core, "agent-a", "core.audit.read")
    call = {"name": "sample_one", "arguments": {}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    for home in (MVD, OPEN):
        answer = client.post(
            f"{home}/mcp", json=body, headers={**HEADERS, "Authorization": f"Bearer {token}"}
        )
        assert answer.status_code == 200, answer.text
    assert live.private == [True, False]
    assert on_private() is False


def _claims(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    head, payload, _ = token.split(".")
    return json.loads(_b64d(head)), json.loads(_b64d(payload))


def test_the_proof_is_for_one_call(core: Core, client: TestClient) -> None:
    _service(core, client)
    service = core.oidc.service("svc")
    assert service is not None
    found = core.identities.lookup(_role_token(core))
    assert found is not None
    body = b'{"days": 7}'
    token = sign_call(
        core, found[1], service, issuer=MVD, action="usage_read", call="c-1", body=body
    )
    head, claims = _claims(token)
    assert head["typ"] == TYPE
    assert (claims["iss"], claims["aud"]) == (MVD, "module:svc")
    assert (claims["mvd_action"], claims["mvd_call"]) == ("usage_read", "c-1")
    assert claims["mvd_body"] == hashlib.sha256(body).hexdigest()
    assert claims["exp"] - claims["iat"] == CALL_SECONDS
    assert claims["mvd_role"] == "director"
    assert claims["act"]["name"] == "agent-a"
    assert claims["act"]["sub"] != claims["sub"]
    assert found[1].id not in token


def test_the_proof_is_no_sign_in(core: Core, client: TestClient) -> None:
    _service(core, client)
    service = core.oidc.service("svc")
    assert service is not None
    who = core.identities.add("agent-a", Kind.AGENT)
    token = sign_call(core, who, service, issuer=MVD, action="a", call="c-1", body=b"{}")
    assert introspect(core, service, token, issuer=MVD) == {"active": False}
    assert _rpc(client, token, "tools/list").status_code == 401
    answer = client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 401
    assert _claims(token)[1]["sub"] == _claims(token)[1]["act"]["sub"]


def test_no_proof_for_who_acts_for_somebody_else(core: Core, client: TestClient) -> None:
    _service(core, client)
    service = core.oidc.service("svc")
    assert service is not None
    person = core.identities.add("person-b", Kind.PERSON)
    acting = core.on_behalf(person.id, "agent:agent-a")
    assert acting is not None
    with pytest.raises(ValueError, match="who makes it"):
        sign_call(core, acting, service, issuer=MVD, action="a", call="c-1", body=b"{}")
