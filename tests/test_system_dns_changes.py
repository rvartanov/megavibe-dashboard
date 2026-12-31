"""DNS changes by the Concierge (ADR 0006 decision 6): MCP tools only, managed records only,
preview, apply, read-back, publish for public records, audit without names."""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import threading
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from mvd.ai import claude as model
from mvd.app import build_core, create_app
from mvd.concierge import runner
from mvd.concierge.ai import PROVIDER
from mvd.concierge.threads import ASK, THREAD_READ, THREAD_REPLY, Threads
from mvd.core import aiport, mcp
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.core.permissions import Mode
from mvd.system import dns
from mvd.system.dns_changes import LOCK_FILE, DnsChanges
from mvd.system.errors import StateError
from mvd.system.web import STATUS

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ZONE = "example.test"
PRIVATE = {"name": "app", "type": "A", "content": "100.64.0.9", "ttl": 300}
PUBLIC = {"name": "www", "type": "A", "content": "198.51.100.9", "ttl": 300}


class Provider:
    """A fake TransIP with zones that change: checks signatures and token kinds."""

    def __init__(self) -> None:
        self.zones: dict[str, list[dict[str, Any]]] = {
            ZONE: [
                {"name": "@", "expire": 300, "type": "A", "content": "198.51.100.7"},
                {"name": "old", "expire": 300, "type": "A", "content": "100.64.0.1"},
            ],
            "example.nl": [],
        }
        self.tokens: dict[str, bool] = {}  # token -> read only
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.refuse_writes = False
        self.ignore_writes = False
        self.before_write: Callable[[], None] = lambda: None
        self.after_write: Callable[[], None] = lambda: None
        self.on_read: Callable[[], None] = lambda: None
        self.on_write_token: Callable[[], None] = lambda: None

    def __call__(self, request: urllib.request.Request) -> bytes:
        path = request.full_url.removeprefix(dns.API)
        if path == "/auth":
            body = request.data
            assert isinstance(body, bytes)
            signature = base64.b64decode(request.get_header("Signature") or "")
            KEY.public_key().verify(signature, body, padding.PKCS1v15(), hashes.SHA512())
            token = f"tok-{len(self.tokens)}"
            self.tokens[token] = json.loads(body)["read_only"]
            if not self.tokens[token]:
                self.on_write_token()
            return json.dumps({"token": token}).encode()
        token = (request.get_header("Authorization") or "").removeprefix("Bearer ")
        assert token in self.tokens
        if path == "/domains":
            return json.dumps({"domains": [{"name": n} for n in self.zones]}).encode()
        zone = path.removeprefix("/domains/").removesuffix("/dns")
        method = request.get_method()
        if method == "GET":
            self.on_read()
            return json.dumps({"dnsEntries": self.zones[zone]}).encode()
        assert self.tokens[token] is False, "a write needs a write token"
        if self.refuse_writes:
            raise StateError("dns_unavailable", "provider answered 406")
        assert isinstance(request.data, bytes)
        entry = json.loads(request.data)["dnsEntry"]
        self.before_write()
        self.writes.append((method, entry))
        if self.ignore_writes:
            return b""
        if method == "POST":
            same = [e for e in self.zones[zone] if e["name"] == entry["name"]]
            if same and "CNAME" in [entry["type"], *(e["type"] for e in same)]:
                raise StateError("dns_unavailable", "provider answered 406: a CNAME is alone")
            self.zones[zone].append(entry)
        elif method == "DELETE":
            if entry not in self.zones[zone]:
                raise StateError("dns_unavailable", "provider answered 404")
            self.zones[zone].remove(entry)
        self.after_write()
        return b""


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, TestClient, Provider]]:
    provider = Provider()
    key = tmp_path / "transip.pem"
    key.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key.chmod(0o600)
    monkeypatch.setenv("MVD_DNS_TRANSIP_LOGIN", "account-a")
    monkeypatch.setenv("MVD_DNS_TRANSIP_KEY_FILE", str(key))
    monkeypatch.setattr(dns, "_fetch", provider)
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core)), provider
    core.store.close()


class Who(dict[str, str]):
    """Bearer headers for the page, and the principal for the Concierge's tools."""

    def __init__(self, core: Core, principal: Principal, token: str) -> None:
        super().__init__({"Authorization": f"Bearer {token}"})
        self.core = core
        self.principal = principal


def person(core: Core, name: str, *patterns: str) -> Who:
    who = core.identities.add(name, Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return Who(core, who, core.identities.issue_token(who.id, "t")[1])


def operator(core: Core, name: str = "op", *extra: str) -> Who:
    return person(core, name, "system.dns.read", "system.dns.manage", *extra)


class Answer:
    """A tool result, read like an HTTP answer (status from the domain's error code)."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.text = result.content[0].text

    @property
    def status_code(self) -> int:
        if not self.result.is_error:
            return 200
        if self.text.startswith("not allowed"):
            return 403
        return STATUS.get(self.json()["detail"]["code"], 409)

    def json(self) -> Any:
        if not self.result.is_error:
            return self.result.structured_content
        try:
            return {"detail": json.loads(self.text)}
        except ValueError:
            return {"detail": {"code": self.text}}


def call(who: Who, name: str, args: dict[str, Any]) -> Answer:
    tool = tools_of(who.core)[name]
    return Answer(run_tool(who.core, who.principal, tool, args))


def change(client: TestClient | None, auth: Who, body: dict[str, Any], **apply: Any) -> Answer:
    plan = call(auth, "dns_change_preview", body)
    if plan.status_code != 200 or apply.get("preview_only"):
        return plan
    apply.pop("preview_only", None)
    return call(auth, "dns_change_apply", {**body, "plan_id": plan.json()["plan_id"], **apply})


def add(record: dict[str, Any], revision: int = 0) -> dict[str, Any]:
    return {"action": "add", "zone": ZONE, "record": record, "revision": revision}


def test_a_private_record_is_added_read_back_and_managed(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    plan = change(client, auth, add(PRIVATE), preview_only=True)
    assert plan.status_code == 200, plan.text
    assert plan.json()["public"] is False
    assert [r["name"] for r in plan.json()["add"]] == ["app"]
    done = change(client, auth, add(PRIVATE))
    assert done.status_code == 200, done.text
    assert done.json() == {
        "complete": True,
        "revision": 1,
        "added": 1,
        "removed": 0,
        "taken_over": 0,
        "forgotten": 0,
        "public": False,
    }
    assert {"name": "app", "expire": 300, "type": "A", "content": "100.64.0.9"} in provider.zones[
        ZONE
    ]
    managed = client.get("/api/system/dns/managed", headers=auth).json()
    assert managed["revision"] == 1
    assert managed["zones"][ZONE][0]["name"] == "app"
    # The audit has counts and the revision, never the name or the address.
    entries = [e for e in core.audit.recent(20) if e.action == "system.dns.manage"]
    assert entries
    assert all("100.64" not in e.target and "app" not in e.target for e in entries)


def test_a_public_record_needs_publish_and_an_acknowledgement(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    plain = operator(core)
    refused = change(client, plain, add(PUBLIC), preview_only=True)
    assert refused.status_code == 403
    publisher = operator(core, "pub", "system.dns.publish")
    plan = change(client, publisher, add(PUBLIC), preview_only=True)
    assert plan.json()["public"] is True
    unacknowledged = change(client, publisher, add(PUBLIC))
    assert unacknowledged.status_code == 409
    assert provider.writes == []
    done = change(client, publisher, add(PUBLIC), acknowledge_public=True)
    assert done.status_code == 200, done.text
    assert any(
        e.action == "system.dns.publish" and e.outcome == "ok" for e in core.audit.recent(20)
    )


def test_records_mvd_does_not_manage_are_left_alone(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    old = {"name": "old", "type": "A", "content": "100.64.0.1", "ttl": 300}
    removed = change(client, auth, {"action": "remove", "zone": ZONE, "old": old, "revision": 0})
    assert removed.status_code == 409
    assert removed.json()["detail"]["code"] == "dns_not_managed"
    # Same name and type next to an unmanaged record: refused, the name stays clean.
    clash = {"name": "old", "type": "A", "content": "100.64.0.2", "ttl": 300}
    assert change(client, auth, add(clash)).json()["detail"]["code"] == "dns_unmanaged_conflict"
    cname = {"name": "old", "type": "CNAME", "content": "example.test.", "ttl": 300}
    assert change(client, auth, add(cname)).status_code == 409
    assert provider.writes == []


def test_an_exact_copy_is_taken_over_without_a_write(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    old = {"name": "old", "type": "A", "content": "100.64.0.1", "ttl": 300}
    done = change(client, auth, add(old))
    assert done.json()["taken_over"] == 1
    assert provider.writes == []
    # Now it is managed: it can be replaced, new first, then the old one removed.
    new = {"name": "old", "type": "A", "content": "100.64.0.3", "ttl": 300}
    body = {"action": "replace", "zone": ZONE, "old": old, "record": new, "revision": 1}
    replaced = change(client, auth, body)
    assert replaced.status_code == 200, replaced.text
    assert [m for m, _ in provider.writes] == ["POST", "DELETE"]
    managed = client.get("/api/system/dns/managed", headers=auth).json()["zones"][ZONE]
    assert [r["content"] for r in managed] == ["100.64.0.3"]


def test_a_stale_preview_or_revision_is_refused(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()
    provider.zones[ZONE].append({"name": "x", "expire": 300, "type": "TXT", "content": "v"})
    answer = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert answer.json()["detail"]["code"] == "dns_plan_changed"
    assert change(client, auth, add(PRIVATE, revision=5)).json()["detail"]["code"] == (
        "dns_revision_changed"
    )
    assert provider.writes == []


def test_a_write_the_provider_ignores_is_reported_and_nothing_is_claimed(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    provider.ignore_writes = True
    answer = change(client, auth, add(PRIVATE))
    assert answer.status_code == 502
    assert answer.json()["detail"]["code"] == "dns_apply_incomplete"
    managed = client.get("/api/system/dns/managed", headers=auth).json()
    assert managed["zones"] == {}
    assert managed["revision"] == 1  # the attempt is a revision: a preview from before is stale
    assert any(e.outcome == "failed" for e in core.audit.recent(10))
    provider.ignore_writes = False
    provider.refuse_writes = True
    assert change(client, auth, add(PRIVATE, revision=1)).status_code == 502


def test_invalid_records_and_zones(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, _ = world
    auth = operator(core)
    for bad in (
        {**PRIVATE, "type": "NS"},
        {**PRIVATE, "content": "not-an-address"},
        {**PRIVATE, "type": "AAAA"},
        {**PRIVATE, "ttl": 7},
        {**PRIVATE, "name": "bad name"},
        {**PRIVATE, "content": "100.64.0.9\nx"},
    ):
        answer = change(client, auth, add(bad), preview_only=True)
        assert answer.json()["detail"]["code"] == "dns_invalid_record", bad
    other = {"action": "add", "zone": "example.org", "record": PRIVATE, "revision": 0}
    assert change(client, auth, other, preview_only=True).status_code == 404


def test_without_manage_nothing_is_asked(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, provider = world
    reader = person(core, "reader", "system.dns.read")
    assert change(client, reader, add(PRIVATE), preview_only=True).status_code == 403
    assert not provider.tokens


def test_a_replace_of_only_the_ttl_keeps_the_record_managed(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    longer = {**PRIVATE, "ttl": 3600}
    body = {"action": "replace", "zone": ZONE, "old": PRIVATE, "record": longer, "revision": 1}
    answer = change(client, auth, body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["complete"] is True
    managed = client.get("/api/system/dns/managed", headers=auth).json()
    assert [r["ttl"] for r in managed["zones"][ZONE]] == [3600]
    assert [e["expire"] for e in provider.zones[ZONE] if e["name"] == "app"] == [3600]


def test_a_failed_read_back_keeps_what_the_provider_acknowledged(
    world: tuple[Core, TestClient, Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()
    real = dns.TransIP.records

    def broken(self: dns.TransIP, zone: str) -> list[Any]:
        if provider.writes:
            raise StateError("dns_unavailable", "read timed out")
        return real(self, zone)

    monkeypatch.setattr(dns.TransIP, "records", broken)
    answer = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert answer.status_code == 502
    monkeypatch.setattr(dns.TransIP, "records", real)
    managed = client.get("/api/system/dns/managed", headers=auth).json()
    assert managed["revision"] == 1
    assert managed["zones"][ZONE][0]["name"] == "app"


def test_removing_a_managed_record_that_is_gone_only_forgets_it(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    provider.zones[ZONE] = [e for e in provider.zones[ZONE] if e["name"] != "app"]
    writes = len(provider.writes)
    body = {"action": "remove", "zone": ZONE, "old": PRIVATE, "revision": 1}
    plan = change(client, auth, body, preview_only=True).json()
    assert plan["forget"]
    assert not plan["remove"]
    answer = change(client, auth, body)
    assert answer.status_code == 200
    assert answer.json()["forgotten"] == 1
    assert len(provider.writes) == writes
    assert client.get("/api/system/dns/managed", headers=auth).json()["zones"] == {}


def test_a_ttl_changed_at_the_provider_stays_managed(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    for entry in provider.zones[ZONE]:
        if entry["name"] == "app":
            entry["expire"] = 3600
    edited = {**PRIVATE, "ttl": 3600}
    taken = change(client, auth, add(edited, revision=1), preview_only=True)
    assert taken.json()["detail"]["code"] == "dns_record_exists"
    body = {"action": "remove", "zone": ZONE, "old": PRIVATE, "revision": 1}
    plan = change(client, auth, body, preview_only=True).json()
    assert [r["ttl"] for r in plan["remove"]] == [3600]
    answer = change(client, auth, body)
    assert answer.status_code == 200, answer.text
    assert [e for e in provider.zones[ZONE] if e["name"] == "app"] == []
    assert client.get("/api/system/dns/managed", headers=auth).json()["zones"] == {}


def test_there_is_no_dns_editor_on_the_page(world: tuple[Core, TestClient, Provider]) -> None:
    core, client, _ = world
    auth = operator(core)
    for path in ("/api/system/dns/preview", "/api/system/dns/apply"):
        assert client.post(path, json=add(PRIVATE), headers=auth).status_code in (404, 405)


def test_a_public_change_through_the_concierge_waits_for_approval(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, _, provider = world
    admin = person(core, "admin").principal
    agent = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    for pattern in ("system.dns.read", "system.dns.manage"):
        core.permissions.grant(agent, by=admin, bootstrap=True, pattern=pattern)
    core.permissions.grant(
        agent, by=admin, bootstrap=True, pattern="system.dns.publish", mode=Mode.APPROVE
    )
    concierge = Who(core, agent, core.identities.issue_token(agent.id, "t")[1])
    answer = change(None, concierge, add(PUBLIC), acknowledge_public=True)
    assert answer.result.is_error
    assert answer.result.structured_content["status"] == "approval_required"
    assert provider.writes == []


def test_the_ai_changes_dns_for_a_person(
    world: tuple[Core, TestClient, Provider], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR 0023: a private record at once, a public one after an approval, and a change that was
    only half made is not called undone."""
    core, _, provider = world
    key = tmp_path / "ai.key"
    key.write_text("made-up-key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setenv("MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE", str(key))
    rights = ("system.dns.read", "system.dns.manage", "system.dns.publish")
    more = ("system.dns.publish", ASK, THREAD_READ, THREAD_REPLY)
    admin = operator(core, "admin", *more).principal
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.grant.manage")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.manage")
    role = core.roles.create_role("concierge", by=admin)
    for right in (THREAD_READ, THREAD_REPLY, *rights):
        core.permissions.grant_holder(role.holder, by=admin, pattern=right)
    agent = core.identities.add("concierge", Kind.AGENT, beside_role=True)
    core.roles.assign(role.id, by=admin, principal=agent)
    core.settings.save(PROVIDER, "anthropic", "person:admin")
    results: list[dict[str, Any]] = []

    def answer(body: dict[str, Any], *, public: bool) -> Any:
        """The model previews, applies with the plan it got, and says something."""

        def ask(_key: str, _name: str, **request: Any) -> aiport.Answer:
            last = request["messages"][-1]["content"]
            if isinstance(last, str):
                call = ("dns_change_preview", body)
            elif "plan_id" in last[0]["content"] and not results:
                plan = json.loads(last[0]["content"])["plan_id"]
                more = {"acknowledge_public": True} if public else {}
                call = ("dns_change_apply", {**body, "plan_id": plan, **more})
                results.append({})
            else:
                results.append(last[0])
                return aiport.Answer("end_turn", [], "that is it", (), 1, 1, 1)
            return aiport.Answer("tool_use", [], "", (("c", *call),), 1, 1, 1)

        return ask

    def ask_for(body: dict[str, Any], *, public: bool = False) -> list[str]:
        results.clear()
        monkeypatch.setattr(model, "ask", answer(body, public=public))
        threads = Threads(core.store, core.audit)
        thread, _ = threads.open(admin, "change it", own=True, instruction=True)
        assert runner.run_once(core) is True
        return [m.body for m in threads.messages(thread.id) if m.concierge]

    [said] = ask_for(add(PRIVATE))
    assert "Changed by the Concierge:\n- dns_change_apply:" in said
    assert len(provider.writes) == 1

    [said] = ask_for(add(PUBLIC, 1), public=True)
    assert "Waits for approval" in said
    assert len(provider.writes) == 1
    [waiting] = core.approvals.pending_for(admin)
    core.approvals.decide(waiting.id, admin, approve=True)
    assert runner.run_once(core) is True
    assert len(provider.writes) == 2

    provider.ignore_writes = True
    [said] = ask_for({"action": "remove", "zone": ZONE, "old": PRIVATE, "revision": 2})
    assert results[-1]["is_error"] is True
    assert "(it failed halfway: check whether this was done)" in said


def test_the_read_tool_names_the_revision_a_change_needs(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, _ = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    found = call(auth, "dns_records", {}).json()
    assert found["managed"]["revision"] == 1
    assert found["managed"]["zones"][ZONE][0]["name"] == "app"


def test_a_ttl_set_at_the_provider_outside_mvds_choices_can_still_be_removed(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    for entry in provider.zones[ZONE]:
        if entry["name"] == "app":
            entry["expire"] = 600
    body = {"action": "remove", "zone": ZONE, "old": PRIVATE, "revision": 1}
    answer = change(client, auth, body)
    assert answer.status_code == 200, answer.text
    assert [e for e in provider.zones[ZONE] if e["name"] == "app"] == []


def test_a_cname_target_is_replaced_by_removing_first(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core, "op", "system.dns.publish")
    alias = {"name": "docs", "type": "CNAME", "content": "server-a.example.test.", "ttl": 300}
    assert change(client, auth, add(alias), acknowledge_public=True).status_code == 200
    moved = {**alias, "content": "server-b.example.test."}
    body = {"action": "replace", "zone": ZONE, "old": alias, "record": moved, "revision": 1}
    answer = change(client, auth, body, acknowledge_public=True)
    assert answer.status_code == 200, answer.text
    assert [e["content"] for e in provider.zones[ZONE] if e["name"] == "docs"] == [
        "server-b.example.test."
    ]


class Crash(BaseException):
    """MVD stops here: no code of MVD catches it, so nothing after it is done."""


def lines(core: Core, action: str = "system.dns.manage") -> list[tuple[str, str]]:
    """What the audit log has of one action, oldest first."""
    return [(e.target, e.outcome) for e in core.audit.entries() if e.action == action]


def approved(core: Core, provider: Provider) -> tuple[Who, dict[str, Any], str]:
    """An agent, its public change and the approval a person gave for it."""
    admin = person(core, "admin", "system.dns.publish", "core.approval.decide").principal
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, bootstrap=True, pattern="system.dns.manage")
    core.permissions.grant(
        agent, by=admin, bootstrap=True, pattern="system.dns.publish", mode=Mode.APPROVE
    )
    auth = Who(core, agent, core.identities.issue_token(agent.id, "t")[1])
    plan = call(auth, "dns_change_preview", add(PUBLIC)).json()
    body = {**add(PUBLIC), "plan_id": plan["plan_id"], "acknowledge_public": True}
    asked = call(auth, "dns_change_apply", body).result.structured_content
    core.approvals.decide(asked["approval"], admin, approve=True)
    assert provider.writes == []
    return auth, {**body, "mvd_approval": asked["approval"]}, asked["approval"]


def status(core: Core, approval: str) -> str:
    found = core.approvals.get(approval)
    assert found is not None
    return found.status


def test_a_slow_provider_holds_up_no_other_write(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, _, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()
    free: list[str] = []

    def slow(step: str) -> Callable[[], None]:
        def look() -> None:
            # What another process of MVD meets while the provider is still busy.
            other = sqlite3.connect(core.store.path, timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            finally:
                other.close()
            # And another request in this process.
            note = threading.Thread(
                target=core.audit.append, args=("person:b", "core.note", "x", "ok"), daemon=True
            )
            note.start()
            note.join(5)
            assert not note.is_alive()
            free.append(step)

        return look

    provider.before_write, provider.on_read = slow("write"), slow("read")
    done = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert done.status_code == 200, done.text
    assert free == ["read", "write", "read"]
    assert lines(core) == [
        ("system dns revision=0 add=1 remove=0 take-over=0 forget=0 started", "ok"),
        ("system dns revision=1 complete=true", "ok"),
    ]


def test_two_at_once_write_once_and_the_approval_counts_once(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, _, provider = world
    auth, body, approval = approved(core, provider)
    second: list[Answer] = []

    def meanwhile() -> None:
        provider.before_write = lambda: None
        thread = threading.Thread(
            target=lambda: second.append(call(auth, "dns_change_apply", body)), daemon=True
        )
        thread.start()
        thread.join(5)
        assert not thread.is_alive(), "the second request waits for the provider"

    provider.before_write = meanwhile
    assert call(auth, "dns_change_apply", body).status_code == 200
    assert second[0].json()["detail"]["code"] == "busy"
    assert len(provider.writes) == 1
    assert status(core, approval) == "used"
    # And once more, after the first one is done.
    again = call(auth, "dns_change_apply", body)
    assert again.json()["detail"]["code"] == "dns_revision_changed"
    assert len(provider.writes) == 1


def test_a_change_that_lost_the_claim_writes_nothing(
    world: tuple[Core, TestClient, Provider],
) -> None:
    """The revision is taken in the transaction, so a preview read just before does not count."""
    core, _, provider = world
    auth, body, approval = approved(core, provider)

    def other_change() -> None:
        with core.store.unit() as conn:
            conn.execute("INSERT OR REPLACE INTO system_dns_state (id, revision) VALUES (1, 1)")

    provider.on_read = other_change
    answer = call(auth, "dns_change_apply", body)
    assert answer.json()["detail"]["code"] == "dns_revision_changed"
    assert provider.writes == []
    assert status(core, approval) == "approved"  # nothing was done with it


def test_a_crash_between_the_claim_and_the_result_is_never_repeated(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth, body, approval = approved(core, provider)

    def crash() -> None:
        raise Crash

    provider.after_write = crash
    with pytest.raises(Crash):
        call(auth, "dns_change_apply", body)
    provider.after_write = lambda: None
    assert status(core, approval) == "used"
    # "started" and nothing after it: the log does not claim an outcome.
    target, outcome = lines(core, "system.dns.publish")[-1]
    assert "started" in target
    assert outcome == "ok"
    again = call(auth, "dns_change_apply", body)
    assert again.json()["detail"]["code"] == "dns_revision_changed"
    assert len(provider.writes) == 1
    # A new preview shows the record that did arrive, and takes it over without a write.
    publisher = operator(core, "pub", "system.dns.publish")
    plan = change(client, publisher, add(PUBLIC, 1), preview_only=True).json()
    assert [r["name"] for r in plan["take_over"]] == ["www"]
    done = change(client, publisher, add(PUBLIC, 1), acknowledge_public=True)
    assert done.status_code == 200, done.text
    assert len(provider.writes) == 1


def test_a_record_changed_by_hand_after_the_claim_is_left_alone(
    world: tuple[Core, TestClient, Provider],
) -> None:
    """The zone is read once, just before the claim. What moves after it is not noticed
    beforehand, but MVD only removes exactly what it read."""
    core, client, provider = world
    auth = operator(core)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    body = {"action": "remove", "zone": ZONE, "old": PRIVATE, "revision": 1}
    plan = call(auth, "dns_change_preview", body).json()
    reads: list[int] = []
    provider.on_read = lambda: reads.append(len(provider.writes))

    def by_hand() -> None:
        assert reads == [1]
        for entry in provider.zones[ZONE]:
            if entry["name"] == "app":
                entry["content"] = "100.64.0.77"

    provider.on_write_token = by_hand
    answer = call(auth, "dns_change_apply", {**body, "plan_id": plan["plan_id"]})
    # What MVD read is gone, so it stops managing it; what the person made stays.
    assert answer.status_code == 200, answer.text
    assert [e["content"] for e in provider.zones[ZONE] if e["name"] == "app"] == ["100.64.0.77"]


def test_a_provider_that_fails_before_the_claim_costs_no_approval(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, _, provider = world
    auth, body, approval = approved(core, provider)
    reads: list[int] = []

    def hiccup() -> None:
        reads.append(1)
        if len(reads) == 1:
            raise StateError("dns_unavailable", "TimeoutError")

    provider.on_read = hiccup
    assert call(auth, "dns_change_apply", body).json()["detail"]["code"] == "dns_unavailable"
    assert status(core, approval) == "approved"
    assert call(auth, "dns_change_apply", body).status_code == 200
    assert len(reads) == 3  # the hiccup, the zone before the claim and the read-back


@pytest.mark.parametrize("ends", ["account", "credential", "within"])
def test_access_that_ends_while_the_zone_is_read_writes_nothing(
    world: tuple[Core, TestClient, Provider], ends: str
) -> None:
    core, _, provider = world
    auth, body, approval = approved(core, provider)
    outer = operator(core, "outer", "system.dns.publish").principal
    if ends == "within":
        auth.principal = replace(auth.principal, within=outer)
    signs_in = [True]

    def end() -> None:
        if ends == "credential":
            signs_in[0] = False
        else:
            core.identities.set_active((outer if ends == "within" else auth.principal).id, False)

    provider.on_read = end
    reset = mcp._still_valid.set(lambda: signs_in[0])
    try:
        answer = call(auth, "dns_change_apply", body)
    finally:
        mcp._still_valid.reset(reset)
    assert answer.status_code == 403, answer.text
    assert provider.writes == []
    assert status(core, approval) == "approved"
    assert lines(core, "system.dns.publish")[-1][1] == "denied"
    assert DnsChanges(core.store, dns.TransIP(dns.Settings("a", None))).revision() == 0


@pytest.mark.parametrize("audit_fails", [False, True])
def test_a_result_that_cannot_be_recorded_is_called_unknown(
    world: tuple[Core, TestClient, Provider],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    audit_fails: bool,
) -> None:
    core, _, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()

    def full(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("disk full near 100.64.0.9")

    def record(*_: object) -> None:
        if audit_fails:
            monkeypatch.setattr(core.audit, "append", full)
        full()

    monkeypatch.setattr(DnsChanges, "record", record)
    with caplog.at_level(logging.ERROR):
        answer = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert len(provider.writes) == 1
    assert answer.status_code == 502
    assert answer.json()["detail"]["code"] == "dns_outcome_unknown"
    assert "OperationalError" in caplog.text
    assert "100.64.0.9" not in caplog.text  # only the type of the error
    last = lines(core)[-1]
    if audit_fails:
        assert "started" in last[0]
    else:
        assert last == ("system dns revision=1 unknown", "failed")


def test_a_read_of_the_zones_does_not_keep_the_lock(
    world: tuple[Core, TestClient, Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client, _ = world
    auth = operator(core)
    free: list[bool] = []

    def forget(self: dns.Dns) -> None:
        # It waits for a read that is still going; another change can start meanwhile.
        assert self.client is not None
        with DnsChanges(core.store, self.client).lock():
            free.append(True)

    monkeypatch.setattr(dns.Dns, "forget", forget)
    assert change(client, auth, add(PRIVATE)).status_code == 200
    assert free == [True]


@pytest.mark.parametrize("wrong", ["mode", "symlink"])
def test_a_lock_file_that_is_not_private_is_named(
    world: tuple[Core, TestClient, Provider], tmp_path: Path, wrong: str
) -> None:
    core, client, provider = world
    auth = operator(core)
    path = core.store.path.parent / LOCK_FILE
    if wrong == "mode":
        path.touch()
        path.chmod(0o644)
    else:
        (tmp_path / "elsewhere").touch(0o600)
        path.symlink_to(tmp_path / "elsewhere")
    answer = change(client, auth, add(PRIVATE))
    assert answer.status_code == 503
    assert answer.json()["detail"]["code"] == "dns_lock_unusable"
    assert provider.writes == []


def test_a_change_the_read_back_shows_is_complete_though_its_answer_was_lost(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)

    def lost() -> None:
        raise StateError("dns_unavailable", "TimeoutError")

    provider.after_write = lost
    answer = change(client, auth, add(PRIVATE))
    assert answer.status_code == 200, answer.text
    assert answer.json()["complete"] is True
    assert lines(core)[-1] == ("system dns revision=1 complete=true", "ok")
    managed = client.get("/api/system/dns/managed", headers=auth).json()
    assert managed["zones"][ZONE][0]["name"] == "app"


def test_an_outcome_nobody_confirmed_is_called_unknown(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, client, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()

    def gone() -> None:
        raise StateError("dns_unavailable", "TimeoutError")

    def lost() -> None:
        provider.on_read = gone
        gone()

    provider.after_write = lost  # it arrived, but the answer did not come back
    answer = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert answer.status_code == 502
    assert answer.json()["detail"]["code"] == "dns_outcome_unknown"
    assert runner._halfway(answer.text)  # the Concierge tells the person to look
    assert lines(core)[-1] == ("system dns revision=1 complete=false unknown", "failed")
    assert client.get("/api/system/dns/managed", headers=auth).json()["zones"] == {}


def test_a_right_withdrawn_meanwhile_does_not_hide_what_was_done(
    world: tuple[Core, TestClient, Provider],
) -> None:
    core, _, provider = world
    auth = operator(core)
    plan = call(auth, "dns_change_preview", add(PRIVATE)).json()
    provider.after_write = lambda: core.identities.set_active(auth.principal.id, False)
    done = call(auth, "dns_change_apply", {**add(PRIVATE), "plan_id": plan["plan_id"]})
    assert done.status_code == 200, done.text
    assert lines(core)[-1] == ("system dns revision=1 complete=true", "ok")
