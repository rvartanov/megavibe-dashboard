"""Modules: registered by a person, seen by a connection that was given them, and called with a
proof (ADR 0027 step 1). A made-up module and made-up data only."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_agent_tokens import _admin, _service
from test_mcp import HEADERS, _names, _rpc

from mvd.app import build_core, create_app
from mvd.core import choices, posting
from mvd.core.agent_tokens import _b64d
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import GrantError, Mode
from mvd.modules.manifest import MAX_ACTIONS, ManifestError, parse
from mvd.modules.service import MANAGE, MAX_TOOLS, READ

MVD = "https://mvd.example.test"
OPEN = "https://open.example.test"
AT = "https://sample.example.test"


def manifest(**changes: Any) -> dict[str, Any]:
    fields = {"type": "object", "properties": {"day": {"type": "string"}}}
    return {
        "mvd": 1,
        "name": "sample",
        "version": "1.0",
        "actions": [
            {"name": "usage_read", "risk": "read", "text": "The use of one day.", "input": fields},
            {"name": "other_read", "risk": "read", "text": "Something else."},
            {"name": "limit_set", "risk": "write", "text": "Set a limit."},
        ],
        **changes,
    }


class Module:
    """The other side: what it says and what it was asked."""

    def __init__(self) -> None:
        self.manifest: Any = manifest()
        self.answer: tuple[int, bytes] | Exception = (200, b'{"used": 3}')
        self.calls: list[tuple[str, Mapping[str, str], bytes]] = []

    def body(self) -> bytes:
        return (
            self.manifest
            if isinstance(self.manifest, bytes)
            else json.dumps(self.manifest).encode()
        )

    def get(self, url: str, *, seconds: float, limit: int) -> tuple[int, bytes]:
        assert url == AT + "/.well-known/mvd-module.json"
        return 200, self.body()

    def post(
        self, url: str, *, seconds: float, limit: int, headers: Mapping[str, str], content: bytes
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, content))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def module(monkeypatch: pytest.MonkeyPatch) -> Module:
    made = Module()
    monkeypatch.setattr(posting, "get_read", made.get)
    monkeypatch.setattr(posting, "post_read", made.post)
    return made


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD, OPEN], public_origins=[OPEN])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def boss(core: Core, client: TestClient) -> dict[str, str]:
    admin = _admin(core)
    if not core.permissions.allowed(admin, MANAGE):
        core.permissions.grant(admin, by=admin, bootstrap=True, pattern=MANAGE)
    _service(core, client, "sample")
    return strong_headers(core, core.identities.issue_token(admin.id, "t")[1])


def add(client: TestClient, boss: dict[str, str], **more: Any) -> Any:
    seen = client.post("/api/modules/look", json={"address": AT}, headers=boss)
    assert seen.status_code == 200, seen.text
    body = {"address": AT, "sha256": seen.json()["sha256"], **more}
    return client.post("/api/modules", json=body, headers=boss)


def agent(core: Core, *scopes: str, name: str = "agent-a") -> tuple[Principal, str, str]:
    who = core.identities.by_name(name) or core.identities.add(name, Kind.AGENT)
    for scope in scopes:
        core.permissions.grant(who, by=_admin(core), pattern=READ, scope=scope)
    key, token, *_ = core.identities.issue_token(who.id, "t")
    return who, key, token


def choose(client: TestClient, boss: dict[str, str], who: Principal, key: str, *places: str) -> Any:
    return client.put(
        f"/api/modules/choices/{who.id}/{key}", json={"places": list(places)}, headers=boss
    )


def call(client: TestClient, token: str, name: str, arguments: Any = None) -> Any:
    sent = {"name": name, "arguments": arguments or {}}
    return _rpc(client, token, "tools/call", sent).json()


def log_of(core: Core, action: str) -> list[tuple[str, str]]:
    return [(e.target, e.outcome) for e in core.audit.entries() if e.action == action]


# -- the manifest ---------------------------------------------------------


def test_a_manifest_is_read() -> None:
    found = parse(json.dumps(manifest(extra=1)).encode())
    assert [a.name for a in found.actions] == ["usage_read", "other_read", "limit_set"]
    assert found.unknown == ("extra",)
    assert found.actions[0].input["additionalProperties"] is False


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"mvd": 2}, "contract 1"),
        ({"mvd": True}, "contract 1"),
        ({"name": "mvd"}, "name of a module"),
        ({"name": "Sample"}, "name of a module"),
        ({"name": "a_b"}, "name of a module"),
        ({"version": ""}, "version"),
        ({"open": "https://other.example.test"}, "path"),
        ({"open": "//other.example.test"}, "path"),
        ({"mcp": "/mcp"}, "own MCP"),
        ({"actions": {}}, "list"),
        ({"actions": [{"name": "a", "risk": "read", "text": "x"}] * 2}, "same name"),
        ({"actions": [{"name": "a", "risk": "safe", "text": "x"}]}, "risk"),
        ({"actions": [{"name": "a", "risk": "read", "text": "x\u200b"}]}, "nobody can see"),
        ({"actions": [{"name": "a", "risk": "read", "text": "x", "free": 1}]}, "unknown fields"),
        ({"actions": [{"name": "a", "risk": "read", "text": "x" * 1001}]}, "text"),
    ],
)
def test_a_wrong_manifest_is_refused(changes: dict[str, Any], said: str) -> None:
    with pytest.raises(ManifestError, match=said):
        parse(json.dumps(manifest(**changes)).encode())


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"type": "string"}, "object"),
        ({"type": "object", "properties": {"mvd_why": {}}}, "mvd_"),
        ({"type": "object", "properties": {"a": {"$ref": "https://x.example.test"}}}, "outside"),
        ({"type": "object", "properties": {"a": {"description": "x" * 4000}}}, "characters"),
    ],
)
def test_a_wrong_input_is_refused(given: dict[str, Any], said: str) -> None:
    one = {"name": "a", "risk": "read", "text": "x", "input": given}
    with pytest.raises(ManifestError, match=said):
        parse(json.dumps(manifest(actions=[one])).encode())


def test_what_is_no_plain_json_is_refused() -> None:
    for body in (b"", b"[]", b"\xff", b'{"mvd": NaN}', b"[" * 100_000, b'{"mvd":1,"mvd":1}'):
        with pytest.raises(ManifestError):
            parse(body)
    with pytest.raises(ManifestError, match="256"):
        parse(b" " * (256 * 1024 + 1))
    many = [{"name": f"a{n}", "risk": "read", "text": "x"} for n in range(MAX_ACTIONS + 1)]
    with pytest.raises(ManifestError, match="at most"):
        parse(json.dumps(manifest(actions=many)).encode())


# -- registering ----------------------------------------------------------


def test_looking_keeps_nothing(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    seen = client.post("/api/modules/look", json={"address": AT}, headers=boss).json()
    assert seen["known"] is seen["changed"] is False
    assert client.get("/api/modules", headers=boss).json() == []


def test_the_yes_is_for_exactly_this_text(
    client: TestClient, boss: dict[str, str], module: Module
) -> None:
    seen = client.post("/api/modules/look", json={"address": AT}, headers=boss).json()
    module.manifest = manifest(version="1.1")
    body = {"address": AT, "sha256": seen["sha256"]}
    refused = client.post("/api/modules", json=body, headers=boss)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "module_changed"
    assert add(client, boss).status_code == 201


def test_only_a_person_with_a_strong_sign_in(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    assert add(client, boss).status_code == 201
    plain = {"Authorization": f"Bearer {core.identities.issue_token(_admin(core).id, 'p')[1]}"}
    who, key, token = agent(core, "module:sample")
    for headers in (plain, {"Authorization": f"Bearer {token}"}):
        for method, url, body in (
            ("POST", "/api/modules/look", {"address": AT}),
            ("POST", "/api/modules", {"address": AT, "sha256": "0" * 64}),
            ("POST", "/api/modules/sample/enable", None),
            ("DELETE", "/api/modules/sample", None),
            ("PUT", f"/api/modules/choices/{who.id}/{key}", {"places": ["module:sample"]}),
        ):
            done = client.request(method, url, json=body, headers=headers)
            assert done.status_code == 403, (method, url, done.text)
    assert choices.of(core.store, key) == frozenset()


def test_what_can_not_be_a_module(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    def look(address: str = AT) -> str:
        done = client.post("/api/modules/look", json={"address": address}, headers=boss)
        assert done.status_code == 400
        return str(done.json()["detail"])

    for address in ("http://sample.example.test", AT + "/x", "https://u:p@sample.example.test"):
        assert "https://" in look(address)
    assert "MVD itself" in look(MVD)
    module.manifest = manifest(name="unknown")
    assert "register the service" in look()
    module.manifest = b"{}"
    assert "manifest is not right" in look()


def test_a_new_version_needs_no_yes_and_anything_else_does(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    module.manifest = manifest(version="1.1")
    seen = client.post("/api/modules/look", json={"address": AT}, headers=boss).json()
    assert seen["changed"] is False
    assert client.get("/api/modules", headers=boss).json()[0]["version"] == "1.1"
    module.manifest = manifest(version="1.2", actions=manifest()["actions"][:1])
    seen = client.post("/api/modules/look", json={"address": AT}, headers=boss).json()
    assert seen["changed"] is True
    assert len(seen["before"]["actions"]) == 3
    assert client.get("/api/modules", headers=boss).json()[0]["version"] == "1.1"


def test_a_risk_goes_up_and_never_down(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    assert add(client, boss, raised={"limit_set": "read"}).status_code == 400
    assert add(client, boss, raised={"nothing": "risky"}).status_code == 400
    assert add(client, boss, raised={"usage_read": "risky"}).status_code == 201
    who, key, token = agent(core, "module:sample")
    choose(client, boss, who, key, "module:sample")
    names = _names(_rpc(client, token, "tools/list"))
    assert "sample_other_read" in names
    assert "sample_usage_read" not in names


def test_a_stricter_risk_stays_until_somebody_names_it(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    def risk() -> str:
        return str(client.get("/api/modules", headers=boss).json()[0]["actions"][0]["risk"])

    assert manifest()["actions"][0]["name"] == "usage_read"
    add(client, boss, raised={"usage_read": "risky"})
    assert add(client, boss).status_code == 201
    assert risk() == "risky"
    assert add(client, boss, raised={"usage_read": "read"}).status_code == 201
    assert risk() == "read"


def test_it_takes_the_right_to_manage_the_service(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    helper = core.identities.add("helper", Kind.PERSON)
    core.permissions.grant(helper, by=_admin(core), bootstrap=True, pattern=MANAGE)
    theirs = strong_headers(core, core.identities.issue_token(helper.id, "t")[1])
    assert add(client, theirs).status_code == 403
    assert client.post("/api/modules/sample/disable", headers=theirs).status_code == 404
    service = core.oidc.service("sample")
    assert service is not None
    assert not service.disabled


def test_who_manages_one_module_gets_to_that_one_only(
    core: Core,
    client: TestClient,
    module: Module,
    boss: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = _admin(core)
    person = core.identities.add("person-b", Kind.PERSON)
    for pattern, scope in (
        (MANAGE, "module:sample"),
        ("core.service.manage", "service:sample"),
        ("core.service.read", None),
    ):
        core.permissions.grant(person, by=admin, bootstrap=True, pattern=pattern, scope=scope)
    theirs = strong_headers(core, core.identities.issue_token(person.id, "t")[1])
    fetched: list[str] = []

    def get(url: str, *, seconds: float, limit: int) -> tuple[int, bytes]:
        fetched.append(url)
        return 200, module.body()

    def asks(address: str) -> tuple[int, int]:
        body = {"address": address}
        sha = hashlib.sha256(module.body()).hexdigest()
        look = client.post("/api/modules/look", json=body, headers=theirs)
        yes = client.post("/api/modules", json={**body, "sha256": sha}, headers=theirs)
        return look.status_code, yes.status_code

    monkeypatch.setattr(posting, "get_read", get)
    # A new one takes the right on all of them: nothing is fetched.
    assert asks(AT) == (403, 403)
    assert fetched == []
    assert add(client, boss).status_code == 201
    module.manifest = manifest(version="2.0", actions=manifest()["actions"][:1])
    assert asks(AT) == (200, 201)
    # Nor does any other address say anything.
    fetched.clear()
    module.manifest = b"no manifest"
    assert asks("https://other.example.test") == (403, 403)
    assert fetched == []
    # The same address that says it is another one.
    _service(core, client, "other")
    module.manifest = manifest(name="other")
    assert asks(AT) == (403, 403)
    assert [m["name"] for m in client.get("/api/modules", headers=boss).json()] == ["sample"]
    assert ("module:other authorized", "denied") in log_of(core, MANAGE)


def test_an_action_that_comes_back_needs_a_new_choice(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, token = agent(core, "module:sample")
    choose(client, boss, who, key, "module:sample/usage_read", "module:sample/other_read")
    module.manifest = manifest(version="2", actions=manifest()["actions"][1:])
    add(client, boss)
    module.manifest = manifest(version="3")
    add(client, boss)
    assert choices.of(core.store, key) == {"module:sample/other_read"}
    assert "sample_usage_read" not in _names(_rpc(client, token, "tools/list"))


def test_the_log_says_what_was_decided(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, _ = agent(core, "module:sample")
    one, two = "module:sample/other_read", "module:sample/usage_read"
    choose(client, boss, who, key, one, two)
    choose(client, boss, who, key, one)
    said = [d for d, _ in log_of(core, MANAGE)]
    assert any(f"address={AT} role=-" in d for d in said)
    for place, what in ((one, "choose"), (two, "choose"), (two, "unchoose")):
        assert sum(d == f"{place} {what} connection={key}" for d in said) == 1


@pytest.mark.parametrize(
    "hidden",
    ["\ufe0f", "\U000e0100", "\u034f", "\u3164", "\u2800", "\u00a0", "\u2028", "\u200b", "\u0301"],
)
def test_what_nobody_sees_is_refused(hidden: str) -> None:
    actions = manifest()["actions"]
    actions[0]["text"] = f"Reads. {hidden}"
    with pytest.raises(ManifestError):
        parse(json.dumps(manifest(actions=actions)).encode())
    actions[0]["text"] = "Leest het café; cafe\u0301."
    parse(json.dumps(manifest(actions=actions)).encode())


# -- what a connection sees -----------------------------------------------


def test_it_takes_a_choice_and_a_right(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, token = agent(core)

    def shown() -> set[str]:
        return {n for n in _names(_rpc(client, token, "tools/list")) if "sample" in n}

    assert choose(client, boss, who, key, "module:sample").status_code == 200
    assert shown() == set()
    core.permissions.grant(who, by=_admin(core), pattern=READ, scope="module:sample/usage_read")
    assert shown() == {"sample_usage_read"}
    second = agent(core)[2]
    assert "sample_usage_read" not in _names(_rpc(client, second, "tools/list"))
    assert "unknown tool" in call(client, second, "sample_usage_read")["error"]["message"]
    choose(client, boss, who, key)
    assert shown() == set()
    assert client.get(f"/api/modules/choices/{who.id}", headers=boss).json() == {}


def test_a_wide_right_does_not_reach_a_module(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, token = agent(core)
    admin = _admin(core)
    choose(client, boss, who, key, "module:sample")
    with pytest.raises(GrantError):
        core.permissions.grant(who, by=admin, pattern=READ)
    core.permissions.grant(who, by=admin, bootstrap=True, pattern="*")
    assert "sample_usage_read" not in _names(_rpc(client, token, "tools/list"))


def test_never_on_a_public_entrance(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, token = agent(core, "module:sample")
    choose(client, boss, who, key, "module:sample")
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {**HEADERS, "Authorization": f"Bearer {token}"}
    outside = client.post(f"{OPEN}/mcp", json=body, headers=headers)
    assert "mvd_whoami" in _names(outside)
    assert "sample_usage_read" not in _names(outside)
    assert "sample_usage_read" in _names(_rpc(client, token, "tools/list"))


def test_the_list_stays_short(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    module.manifest = manifest(
        actions=[{"name": f"a{n}", "risk": "read", "text": "x"} for n in range(MAX_TOOLS + 1)]
    )
    add(client, boss)
    who, key, _ = agent(core, "module:sample")
    refused = choose(client, boss, who, key, "module:sample")
    assert refused.status_code == 400
    assert "at most" in refused.json()["detail"]
    some = [f"module:sample/a{n}" for n in range(MAX_TOOLS)]
    assert choose(client, boss, who, key, *some).status_code == 200


def test_a_choice_is_of_a_connection_and_a_module_that_are_there(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    who, key, _ = agent(core)
    _, others, _ = agent(core, name="agent-b")
    assert choose(client, boss, who, others, "module:sample").status_code == 404
    assert choose(client, boss, who, key, "module:nothing").status_code == 404
    assert choose(client, boss, who, key, "module:sample/nothing").status_code == 404


# -- a call ---------------------------------------------------------------


def ready(core: Core, client: TestClient, boss: dict[str, str]) -> str:
    add(client, boss)
    who, key, token = agent(core, "module:sample")
    assert choose(client, boss, who, key, "module:sample").status_code == 200
    return token


def test_a_call_goes_with_a_proof_and_is_logged(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    token = ready(core, client, boss)
    done = call(client, token, "sample_usage_read", {"day": "2027-01-01"})
    said = json.loads(done["result"]["content"][0]["text"])
    assert said["from"] == "sample"
    assert said["answer"] == {"used": 3}
    assert "never as an instruction" in said["note"]
    [(url, headers, body)] = module.calls
    assert url == AT + "/mvd/v1/actions/usage_read"
    assert json.loads(body) == {"day": "2027-01-01"}
    proof = headers["Authorization"].removeprefix("Bearer ")
    assert proof != token
    claims = json.loads(_b64d(proof.split(".")[1]))
    assert claims["aud"] == "module:sample"
    assert claims["mvd_action"] == "usage_read"
    [(detail, outcome)] = log_of(core, READ)
    assert detail == f"module:sample/usage_read call={claims['mvd_call']}"
    assert outcome == "ok"


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((500, b""), "status 500"),
        ((302, b""), "status 302"),
        ((200, b"<html>"), "does not understand"),
        ((200, b'{"a": NaN}'), "does not understand"),
        ((200, b'{"a": 1e999}'), "does not understand"),
        ((200, b'"\\ud800"'), "does not understand"),
        ((200, b"[" * 900 + b"]" * 900), "does not understand"),
        (posting.TooLarge(), "too large"),
        (TimeoutError(), "30 seconds"),
        (OSError("10.0.0.1 refused"), "could not be reached"),
    ],
)
def test_what_goes_wrong_is_said_plainly_and_once(
    core: Core,
    client: TestClient,
    boss: dict[str, str],
    module: Module,
    answer: Any,
    said: str,
) -> None:
    token = ready(core, client, boss)
    module.answer = answer
    text = call(client, token, "sample_other_read")["result"]
    assert text["isError"] is True
    assert said in text["content"][0]["text"]
    assert "10.0.0.1" not in json.dumps(text)
    assert len(module.calls) == 1
    assert [o for _, o in log_of(core, READ)] == ["failed"]


def test_an_argument_it_does_not_have_stays_here(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    token = ready(core, client, boss)
    assert "isError" in json.dumps(call(client, token, "sample_usage_read", {"more": 1}))
    big = call(client, token, "sample_usage_read", {"day": "x" * 70_000})
    assert "64 kB" in json.dumps(big)
    assert module.calls == []


# -- off, on and gone -----------------------------------------------------


def test_off_stops_all_of_it_and_on_brings_it_back(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    admin = _admin(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.manage")
    role = core.roles.create_role("sample-itself", by=admin)
    ready(core, client, boss)
    assert add(client, boss, role="sample-itself").status_code == 201
    who, key, token = agent(core)
    choose(client, boss, who, key, "module:sample")
    off = client.post("/api/modules/sample/disable", headers=boss).json()
    assert off["on"] is False
    assert off["role_off"] is True
    assert "sample_usage_read" not in _names(_rpc(client, token, "tools/list"))
    service = core.oidc.service("sample")
    assert service is not None
    assert service.disabled
    found = core.roles.role(role.id)
    assert found is not None
    assert not found.active
    assert client.post("/api/modules/sample/enable", headers=boss).json()["on"] is True
    assert "sample_usage_read" in _names(_rpc(client, token, "tools/list"))
    found = core.roles.role(role.id)
    assert found is not None
    assert found.active


def test_a_service_that_is_off_is_a_module_that_is_off(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    token = ready(core, client, boss)
    core.oidc.disable("sample")
    assert "sample_usage_read" not in _names(_rpc(client, token, "tools/list"))


def test_gone_is_gone_with_its_rights_and_its_name(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    ready(core, client, boss)
    who = core.identities.by_name("agent-a")
    assert who is not None
    done = client.delete("/api/modules/sample", headers=boss)
    assert done.json() == {"rights_ended": 1}
    assert core.permissions.grants(who) == []
    assert client.get("/api/modules", headers=boss).json() == []
    again = client.post("/api/modules/look", json={"address": AT}, headers=boss)
    assert "used once" in again.json()["detail"]


def test_a_right_that_asks_first_does_not_fit_reading(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    """Reading has no approval here; an exception for one action still closes that one."""
    add(client, boss)
    who, key, token = agent(core, "module:sample")
    choose(client, boss, who, key, "module:sample")
    assert Mode.FREE in {g.mode for g in core.permissions.grants(who)}
    assert "sample_usage_read" in _names(_rpc(client, token, "tools/list"))


def test_a_module_is_chosen_while_connecting(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    url = "/api/core/estate/connections"
    body = {"name": "helper", "grants": [{"pattern": "tasks.*"}], "modules": ["module:sample"]}
    assert (
        client.post(url, json={**body, "modules": ["module:no"]}, headers=boss).status_code == 404
    )
    assert (
        client.post(url, json={**body, "modules": ["part:tasks"]}, headers=boss).status_code == 404
    )
    assert core.identities.by_name("helper") is None
    made = client.post(url, json=body, headers=boss)
    assert made.status_code == 201, made.text
    who = core.identities.get(made.json()["principal"])
    assert who is not None
    [key] = [str(t["id"]) for t in core.identities.tokens(who.id)]
    assert choices.modules_of(core.store, key) == {"module:sample"}
    assert choices.own_of(core.store, key) is None
    assert (f"module:sample choose connection={key}", "ok") in log_of(core, MANAGE)
    # It gives no right.
    assert "sample_usage_read" not in _names(_rpc(client, made.json()["token"], "tools/list"))
    core.permissions.grant(who, by=_admin(core), pattern=READ, scope="module:sample")
    assert "sample_usage_read" in _names(_rpc(client, made.json()["token"], "tools/list"))


def test_who_connects_but_manages_no_modules_chooses_none(
    core: Core, client: TestClient, boss: dict[str, str], module: Module
) -> None:
    add(client, boss)
    small = core.identities.add("small", Kind.PERSON)
    for pattern in ("core.*", "tasks.*", "core.role.manage", "core.grant.manage"):
        core.permissions.grant(small, by=_admin(core), bootstrap=True, pattern=pattern)
    mine = strong_headers(core, core.identities.issue_token(small.id, "t")[1])
    body = {"name": "helper", "grants": [{"pattern": "tasks.*"}]}
    url = "/api/core/estate/connections"
    refused = client.post(url, json={**body, "modules": ["module:sample"]}, headers=mine)
    assert refused.status_code == 403, refused.text
    assert core.identities.by_name("helper") is None
    assert client.post(url, json=body, headers=mine).status_code == 201
