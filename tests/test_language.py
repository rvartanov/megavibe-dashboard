"""The language a person picks on Account, kept for every browser. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
URL = "/api/core/account/language"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def _browser(core: Core, principal_id: str) -> TestClient:
    client = TestClient(create_app(core), base_url=MVD)
    link = core.sessions.new_link(principal_id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    return client


def test_the_choice_follows_the_person_to_another_browser(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    other = core.identities.add("person-b", Kind.PERSON)
    first, second = _browser(core, who.id), _browser(core, who.id)
    assert first.get("/api/core/me").json()["language"] is None
    assert first.put(URL, json={"language": "nl"}, headers=ORIGIN).json() == {"language": "nl"}
    assert second.get("/api/core/me").json()["language"] == "nl"
    assert _browser(core, other.id).get("/api/core/me").json()["language"] is None
    assert second.put(URL, json={"language": "en"}, headers=ORIGIN).is_success
    assert first.get("/api/core/me").json()["language"] == "en"
    # Back to following the browser.
    assert first.put(URL, json={"language": None}, headers=ORIGIN).is_success
    assert second.get("/api/core/me").json()["language"] is None
    found = [e.target for e in core.audit.entries() if e.action == "core.account.language"]
    assert found == [f"principal:{who.id} {c}" for c in ("nl", "en", "browser")]


def test_a_refused_choice_changes_nothing(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = _browser(core, who.id)
    assert client.put(URL, json={"language": "de"}, headers=ORIGIN).status_code == 422
    assert client.put(URL, json={}, headers=ORIGIN).status_code == 422
    foreign = client.put(URL, json={"language": "nl"}, headers={"Origin": "https://x.test"})
    assert foreign.status_code == 403
    _, token = core.identities.issue_token(who.id, "script")
    bearer = {"Authorization": f"Bearer {token}"}
    fresh = TestClient(create_app(core), base_url=MVD)
    assert fresh.put(URL, json={"language": "nl"}, headers=bearer).status_code == 403
    assert client.get("/api/core/me").json()["language"] is None


def test_me_says_how_this_browser_is_signed_in(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    client = _browser(core, who.id)
    session = client.get("/api/core/me").json()["session"]
    assert session["strong"] is False
    assert session["started_at"]
    _, token = core.identities.issue_token(who.id, "script")
    by_token = client.get("/api/core/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert by_token["session"] is None
