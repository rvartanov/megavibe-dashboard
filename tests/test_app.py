"""The assembled app: health, sign-in, the menu, one path per action with audit."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import DOMAINS, build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core))


def _token(core: Core, name: str, *grants: dict[str, str]) -> str:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, **grant)
    return core.identities.issue_token(who.id, "test")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_is_public_and_has_the_shared_shape(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert set(body) >= {"status", "reason", "time", "version"}


def test_every_page_carries_the_security_headers(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "'unsafe-eval'" not in response.headers["content-security-policy"]
    assert "'unsafe-inline'" not in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_api_needs_a_token(client: TestClient) -> None:
    assert client.get("/api/core/me").status_code == 401
    assert client.get("/api/core/me", headers=_auth("mvd_wrong")).status_code == 401


def test_the_menu_shows_only_what_the_caller_may_see(core: Core, client: TestClient) -> None:
    nobody = _token(core, "nobody")
    assert client.get("/api/core/nav", headers=_auth(nobody)).json() == []
    viewer = _token(core, "viewer", {"role": "viewer"})
    names = [d["domain"] for d in client.get("/api/core/nav", headers=_auth(viewer)).json()]
    assert names[0] == "ui"
    assert {"monitoring", "communication", "security"} <= set(names)


def test_a_refused_write_is_403_and_audited(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    response = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(viewer)
    )
    assert response.status_code == 403
    last = core.audit.entries()[-1]
    assert (last.actor, last.action, last.outcome) == (
        "person:viewer",
        "core.principal.manage",
        "denied",
    )


def test_an_allowed_write_is_audited(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"})
    response = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(admin)
    )
    assert response.status_code == 201
    assert core.audit.entries()[-1].outcome == "ok"
    assert core.audit.verify().ok


def test_tokens_and_grants_need_an_explicit_risky_grant(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"})
    target = core.identities.add("agent-y", Kind.AGENT)
    url = f"/api/core/principals/{target.id}/tokens"
    assert client.post(url, json={"label": "x"}, headers=_auth(admin)).status_code == 403
    owner = _token(core, "owner", {"role": "admin"}, {"pattern": "core.*"})
    issued = client.post(url, json={"label": "x"}, headers=_auth(owner))
    assert issued.status_code == 201
    assert core.identities.authenticate(issued.json()["token"]) == target


def test_the_concierge_answers_without_ai(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    answer = client.post("/api/concierge/ask", json={"text": "hello"}, headers=_auth(viewer))
    assert answer.status_code == 200
    assert answer.json()["reply"] == "concierge.no_ai"
    assert any(p["path"] == "/monitoring" for p in answer.json()["places"])


def test_reception_lists_the_estate_domains(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    rows = client.get("/api/ui/reception", headers=_auth(viewer)).json()
    assert {r["domain"] for r in rows} == {
        d.name for d in DOMAINS if d.name not in ("core", "ui", "concierge")
    }
    assert all(r["status"] == "ok" and not r["moved"] for r in rows)


def test_every_label_and_action_text_exists_in_both_languages(client: TestClient) -> None:
    en = client.get("/api/ui/i18n/en").json()
    nl = client.get("/api/ui/i18n/nl").json()
    for domain in DOMAINS:
        keys = [domain.label, *(a.label for a in domain.actions), *(n.label for n in domain.nav)]
        for key in keys:
            assert key in en, key
            assert key in nl, key
