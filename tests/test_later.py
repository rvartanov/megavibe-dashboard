"""Setting aside what waits (ADR 0025 decision 16): for oneself, for a while, never for good.
Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.later import MOST, LaterError
from mvd.core.settings import TIMEZONE

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
# A Friday, 13:00 in Amsterdam; the clock there goes forward on the Sunday after it.
FRIDAY = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)
STATE = "0a1b2c"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def person(core: Core) -> Principal:
    return core.identities.add("person-a", Kind.PERSON)


def browser(core: Core, who: Principal) -> TestClient:
    client = TestClient(create_app(core), base_url=MVD)
    _, token = core.identities.issue_token(who.id, "test")
    assert client.post("/api/core/session", json={"token": token}, headers=ORIGIN).is_success
    return client


def whens(choices: list[dict[str, str]]) -> list[str]:
    return [c["when"] for c in choices]


def test_it_comes_back_at_eight_on_the_clock_of_the_server(core: Core, person: Principal) -> None:
    assert core.settings.text(TIMEZONE) == "Europe/Amsterdam"
    found = core.later.put(person.id, "tasks:T-1", STATE, "tomorrow", FRIDAY)
    assert found["items"][0]["until"] == "2026-03-28T07:00:00+00:00"
    # A week on it is summer time there.
    found = core.later.put(person.id, "tasks:T-1", STATE, "week", FRIDAY)
    (item,) = found["items"]
    assert (item["until"], item["since"]) == (
        "2026-04-03T06:00:00+00:00",
        "2026-03-27T12:00:00+00:00",
    )


def test_after_a_week_it_cannot_go_again(core: Core, person: Principal) -> None:
    def again(days: int, when: str = "tomorrow", state: str = STATE) -> list[str]:
        now = FRIDAY + timedelta(days=days)
        return whens(core.later.put(person.id, "cases:c1", state, when, now)["items"][0]["choices"])

    assert again(0) == ["tomorrow", "week"]
    assert again(2) == ["tomorrow"]
    # Taking it back in between does not start the week again.
    core.later.back(person.id, "cases:c1", FRIDAY + timedelta(days=3))
    with pytest.raises(LaterError):
        again(3, "week")
    assert again(6) == ["tomorrow"]
    with pytest.raises(LaterError) as refused:
        again(7)
    assert refused.value.code == "too_long"
    # Something changed on it: that is another thing to look at.
    assert again(9, state="ffff") == ["tomorrow", "week"]


def test_a_whole_week_ends_it_too(core: Core, person: Principal) -> None:
    core.later.put(person.id, "cases:c1", STATE, "week", FRIDAY)
    back = datetime(2026, 4, 3, 6, 0, tzinfo=UTC)
    (item,) = core.later.listed(person.id, back - timedelta(seconds=1))["items"]
    assert item["away"] is True
    (item,) = core.later.listed(person.id, back)["items"]
    assert (item["away"], item["choices"]) == (False, [])


def test_back_now(core: Core, person: Principal) -> None:
    core.later.put(person.id, "tasks:T-1", STATE, "week", FRIDAY)
    hour = FRIDAY + timedelta(hours=1)
    (item,) = core.later.back(person.id, "tasks:T-1", hour)["items"]
    assert (item["away"], item["until"]) == (False, "2026-03-27T13:00:00+00:00")
    assert core.later.back(person.id, "tasks:T-9", hour)["items"] == [item]


def test_the_list_stays_small(core: Core, person: Principal) -> None:
    for n in range(MOST):
        core.later.put(person.id, f"tasks:T-{n}", STATE, "tomorrow", FRIDAY)
    with pytest.raises(LaterError) as refused:
        core.later.put(person.id, "tasks:T-more", STATE, "tomorrow", FRIDAY)
    assert refused.value.code == "too_many"
    core.later.put(person.id, "tasks:T-1", STATE, "tomorrow", FRIDAY)
    # What came back leaves room, and is forgotten when it is long ago.
    core.later.back(person.id, "tasks:T-1", FRIDAY)
    core.later.put(person.id, "tasks:T-more", STATE, "tomorrow", FRIDAY)
    much_later = FRIDAY + timedelta(days=40)
    assert len(core.later.put(person.id, "tasks:T-n", STATE, "tomorrow", much_later)["items"]) == 1


@pytest.mark.parametrize(
    ("item", "state", "when"),
    [
        ("tasks", STATE, "tomorrow"),
        ("tasks:<b>", STATE, "tomorrow"),
        ("tasks:T-1", "the text of a message", "tomorrow"),
        ("tasks:T-1", STATE, "never"),
    ],
)
def test_only_keys_and_moments_are_kept(
    core: Core, person: Principal, item: str, state: str, when: str
) -> None:
    with browser(core, person) as client:
        body = {"item": item, "state": state, "when": when}
        assert client.post("/api/core/later", json=body, headers=ORIGIN).status_code == 422
    assert core.later.listed(person.id)["items"] == []


def test_each_person_has_their_own_list(core: Core, person: Principal) -> None:
    other = core.identities.add("person-b", Kind.PERSON)
    body = {"item": "tasks:T-1", "state": STATE, "when": "tomorrow"}
    with browser(core, person) as client:
        done = client.post("/api/core/later", json=body, headers=ORIGIN)
        assert done.status_code == 200
        assert [i["item"] for i in done.json()["items"]] == ["tasks:T-1"]
        assert client.get("/api/core/later").json() == done.json()
    with browser(core, other) as client:
        assert client.get("/api/core/later").json()["items"] == []
        back = client.post("/api/core/later/back", json={"item": "tasks:T-1"}, headers=ORIGIN)
        assert back.json()["items"] == []
    (kept,) = core.later.listed(person.id)["items"]
    assert kept["until"] > datetime.now(UTC).isoformat()


def test_only_a_person_in_their_own_browser(core: Core, person: Principal) -> None:
    body = {"item": "tasks:T-1", "state": STATE, "when": "tomorrow"}
    agent = core.identities.add("agent-a", Kind.AGENT)
    with TestClient(create_app(core), base_url=MVD) as client:
        assert client.get("/api/core/later").status_code == 401
        for who in (agent, person):
            _, token = core.identities.issue_token(who.id, "test")
            key = {"Authorization": f"Bearer {token}"}
            assert client.get("/api/core/later", headers=key).status_code == 403
            assert client.post("/api/core/later", json=body, headers=key).status_code == 403
    with browser(core, person) as client:
        assert client.post("/api/core/later", json=body).status_code == 403  # another site
    assert core.later.listed(person.id)["items"] == []
