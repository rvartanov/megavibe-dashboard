"""DNS changes at the provider (ADR 0006 step 5): only managed records, preview, apply,
read-back, publish for public records, audit without names."""

from __future__ import annotations

import base64
import json
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import dns
from mvd.system.errors import StateError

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

    def __call__(self, request: urllib.request.Request) -> bytes:
        path = request.full_url.removeprefix(dns.API)
        if path == "/auth":
            body = request.data
            assert isinstance(body, bytes)
            signature = base64.b64decode(request.get_header("Signature") or "")
            KEY.public_key().verify(signature, body, padding.PKCS1v15(), hashes.SHA512())
            token = f"tok-{len(self.tokens)}"
            self.tokens[token] = json.loads(body)["read_only"]
            return json.dumps({"token": token}).encode()
        token = (request.get_header("Authorization") or "").removeprefix("Bearer ")
        assert token in self.tokens
        if path == "/domains":
            return json.dumps({"domains": [{"name": n} for n in self.zones]}).encode()
        zone = path.removeprefix("/domains/").removesuffix("/dns")
        method = request.get_method()
        if method == "GET":
            return json.dumps({"dnsEntries": self.zones[zone]}).encode()
        assert self.tokens[token] is False, "a write needs a write token"
        if self.refuse_writes:
            raise StateError("dns_unavailable", "provider answered 406")
        assert isinstance(request.data, bytes)
        entry = json.loads(request.data)["dnsEntry"]
        self.writes.append((method, entry))
        if self.ignore_writes:
            return b""
        if method == "POST":
            self.zones[zone].append(entry)
        elif method == "DELETE":
            self.zones[zone].remove(entry)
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


def person(core: Core, name: str, *patterns: str) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def operator(core: Core, name: str = "op", *extra: str) -> dict[str, str]:
    return person(core, name, "system.dns.read", "system.dns.manage", *extra)


def change(client: TestClient, auth: dict[str, str], body: dict[str, Any], **apply: Any) -> Any:
    plan = client.post("/api/system/dns/preview", json=body, headers=auth)
    if plan.status_code != 200 or apply.get("preview_only"):
        return plan
    apply.pop("preview_only", None)
    return client.post(
        "/api/system/dns/apply",
        json={**body, "plan_id": plan.json()["plan_id"], **apply},
        headers=auth,
    )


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
    plan = client.post("/api/system/dns/preview", json=add(PRIVATE), headers=auth).json()
    provider.zones[ZONE].append({"name": "x", "expire": 300, "type": "TXT", "content": "v"})
    answer = client.post(
        "/api/system/dns/apply", json={**add(PRIVATE), "plan_id": plan["plan_id"]}, headers=auth
    )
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
    plan = client.post("/api/system/dns/preview", json=add(PRIVATE), headers=auth).json()
    real = dns.TransIP.records

    def broken(self: dns.TransIP, zone: str) -> list[Any]:
        if provider.writes:
            raise StateError("dns_unavailable", "read timed out")
        return real(self, zone)

    monkeypatch.setattr(dns.TransIP, "records", broken)
    answer = client.post(
        "/api/system/dns/apply",
        json={**add(PRIVATE), "plan_id": plan["plan_id"]},
        headers=auth,
    )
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
