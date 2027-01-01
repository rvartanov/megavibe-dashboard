"""One search over conversations, wiki, registers, the log and tasks (#155): every domain
answers for its own data, and nothing the caller may not read shows, not even as a count.
Synthetic principals and texts only."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import tasks
from mvd.app import build_core, create_app
from mvd.communication import conversations as conv
from mvd.core import search
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.mcp import run_tool, tools_of
from mvd.docs.log import LOG_READ, Log
from mvd.docs.pages import PAGE_READ, Pages
from mvd.docs.registers import REGISTER_READ, Registers

MVD = "https://mvd.example.test"
ALL = (
    conv.READ,
    conv.CREATE,
    conv.WRITE,
    PAGE_READ,
    REGISTER_READ,
    LOG_READ,
    tasks.READ,
    tasks.CREATE,
)
KINDS = {"conversation", "page", "register", "log", "task"}


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def admin(core: Core) -> Principal:
    who = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.grant.manage")
    return who


def _someone(
    core: Core, admin: Principal, name: str, patterns: tuple[str, ...], scope: str | None = None
) -> Principal:
    who = core.identities.add(name, Kind.AGENT)
    for pattern in patterns:
        core.permissions.grant(who, by=admin, pattern=pattern, scope=scope)
    return who


@pytest.fixture
def filled(core: Core, admin: Principal) -> dict[str, Principal]:
    """The word ``walnut`` once in every kind of text, by agent-a."""
    a = _someone(core, admin, "agent-a", ALL)
    b = _someone(core, admin, "agent-b", ALL)
    talks = conv.Conversations(core.store)
    talk = talks.start(a, "Garden", members=[b.id])
    talks.post(a, talk, "The walnut tree needs water")
    Pages(core.store).write(a, "garden/trees", "# Trees\n\nOne walnut, two pears.", None)
    registers = Registers(core.store)
    fields = [
        {"name": "note", "type": "text"},
        {"name": "keeper", "type": "participant"},
    ]
    registers.define(a, "plants", "Plants", fields)
    registers.put(a, "plants", "tree-1", {"note": "walnut", "keeper": b.id}, 0)
    Log(core.store).add(a, "decision", "Keep the walnut", day="2026-03-04")
    tasks.Service(core, core.perform).create(a, "Prune the walnut")
    return {"a": a, "b": b, "admin": admin}


def _found(core: Core, who: Principal, text: str, **more: Any) -> dict[str, list[dict[str, str]]]:
    answer = search.ask(core, who, text, **more)
    return {g["kind"]: g["hits"] for g in answer["results"] if g["hits"]}


def test_one_word_finds_every_kind(core: Core, filled: dict[str, Principal]) -> None:
    found = _found(core, filled["a"], "WALNUT")
    assert set(found) == KINDS
    assert found["task"][0]["link"] == "#/tasks?id=T-1"
    assert found["page"][0]["link"] == "#/docs?page=garden/trees"
    assert found["register"][0]["ref"] == "plants/tree-1"
    assert found["log"][0]["when"] == "2026-03-04"
    assert "walnut" in found["conversation"][0]["snippet"]
    assert found["conversation"][0]["who"] == "agent-a"


def test_every_word_must_occur_and_signs_are_plain_text(
    core: Core, filled: dict[str, Principal]
) -> None:
    assert set(_found(core, filled["a"], "walnut pears")) == {"page"}
    assert _found(core, filled["a"], "wal_ut") == {}
    assert _found(core, filled["a"], "T-1")["task"][0]["ref"] == "T-1"


def test_capitals_do_not_matter_in_any_language(core: Core, filled: dict[str, Principal]) -> None:
    Pages(core.store).write(filled["a"], "menu", "# Menu\n\nÉÉN CAFÉ", None)
    assert set(_found(core, filled["a"], "één café")) == {"page"}


def test_a_date_in_a_register_is_found_and_shown_the_way_pages_show_it(core: Core) -> None:
    who = core.identities.add("keeper-c", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern=REGISTER_READ)
    registers = Registers(core.store)
    fields = [{"name": "until", "type": "date"}]
    registers.define(who, "lamps", "Lamps", fields)
    registers.put(who, "lamps", "lamp-1", {"until": "2026-01-02"}, 0)
    found = _found(core, who, "02-01-2026", kind="register")
    assert found["register"][0]["snippet"] == "02-01-2026"


def test_a_register_is_searched_on_values_and_names_not_on_ids(
    core: Core, filled: dict[str, Principal]
) -> None:
    # The register shows a principal by its id only, so a name needs its own right.
    assert _found(core, filled["a"], "agent-b", kind="register") == {}
    assert "agent-b" not in _found(core, filled["a"], "walnut")["register"][0]["snippet"]
    core.permissions.grant(filled["a"], by=filled["admin"], pattern="core.principal.read")
    assert set(_found(core, filled["a"], "agent-b", kind="register")) == {"register"}
    assert _found(core, filled["a"], filled["b"].id, kind="register") == {}
    assert _found(core, filled["a"], "keeper", kind="register") == {}


def test_a_conversation_is_only_for_its_members(core: Core, filled: dict[str, Principal]) -> None:
    c = _someone(core, filled["admin"], "agent-c", ALL)
    answer = search.ask(core, c, "walnut", kind="conversation")
    assert answer["results"] == [
        {"kind": "conversation", "label": "search.kind.conversation", "hits": [], "more": False}
    ]
    assert _found(core, c, "Garden", kind="conversation") == {}
    # A member whose key is for another space finds nothing either.
    talks = conv.Conversations(core.store)
    d = replace(
        _someone(core, filled["admin"], "agent-d", ()),
        restriction=Restriction((conv.READ,), "conversation:other"),
    )
    talk = talks.start(filled["a"], "Shed", members=[d.id])
    talks.post(filled["a"], talk, "walnut planks")
    assert _found(core, d, "walnut") == {}


def test_tasks_only_from_boards_the_caller_reads(core: Core, filled: dict[str, Principal]) -> None:
    service = tasks.Service(core, core.perform)
    service.store.add_board(filled["a"], "private", "Private", {})
    service.create(filled["a"], "Sell the walnut", board="private")
    only = _someone(core, filled["admin"], "agent-e", (tasks.READ,), scope="board:estate")
    answer = search.ask(core, only, "walnut")
    assert [k["kind"] for k in answer["kinds"]] == ["conversation", "task"]
    hits = {r["kind"]: [h["ref"] for h in r["hits"]] for r in answer["results"]}
    assert hits["task"] == ["T-1"]
    assert hits["conversation"] == []


def test_without_a_right_a_kind_is_not_named(core: Core, filled: dict[str, Principal]) -> None:
    nobody = replace(
        _someone(core, filled["admin"], "agent-f", ()),
        restriction=Restriction(("monitoring.status.read",)),
    )
    assert search.ask(core, nobody, "walnut") == {
        "kinds": [],
        "results": [],
        "failed": [],
    }
    with pytest.raises(search.SearchError) as unknown:
        search.ask(core, nobody, "walnut", kind="page")
    with pytest.raises(search.SearchError) as missing:
        search.ask(core, nobody, "walnut", kind="nonsense")
    assert str(unknown.value) == str(missing.value)
    # Reading one page is not reading the wiki, as on the wiki's own search.
    one = _someone(core, filled["admin"], "agent-g", (PAGE_READ,), scope="page:garden/trees")
    assert [r["kind"] for r in search.ask(core, one, "walnut")["results"]] == ["conversation"]


def test_filter_on_person(core: Core, filled: dict[str, Principal]) -> None:
    assert set(_found(core, filled["a"], "walnut", person="me")) == KINDS
    assert set(_found(core, filled["b"], "walnut", person="@agent-a")) == KINDS
    assert _found(core, filled["a"], "walnut", person="agent-b") == {}
    # Someone who does not exist gives the same answer as someone without results.
    assert search.ask(core, filled["a"], "walnut", person="agent-x") == search.ask(
        core, filled["a"], "walnut", person="agent-b"
    )


def test_filter_on_days(core: Core, filled: dict[str, Principal]) -> None:
    assert set(_found(core, filled["a"], "walnut", first="2026-03-04", last="2026-03-04")) == {
        "log"
    }
    assert set(_found(core, filled["a"], "walnut", first="2026-03-05")) == KINDS - {"log"}
    assert _found(core, filled["a"], "walnut", last="2026-03-03") == {}


def test_a_day_is_a_day_in_the_time_zone_of_the_server(
    core: Core, filled: dict[str, Principal]
) -> None:
    asked: list[search.Question] = []

    def find(who: Principal, question: search.Question) -> list[search.Hit]:
        asked.append(question)
        return []

    source = search.Source("x", "x", PAGE_READ, find)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(search, "sources", lambda core: [source])
        search.ask(core, filled["a"], "walnut", first="2026-07-01", last="2026-07-01")
    assert asked[0].since == "2026-06-30T22:00:00.000000+00:00"
    assert asked[0].until == "2026-07-01T22:00:00.000000+00:00"


def test_more_says_there_are_more(core: Core, filled: dict[str, Principal]) -> None:
    tasks.Service(core, core.perform).create(filled["a"], "Water the walnut")
    answer = search.ask(core, filled["a"], "walnut", kind="task", limit=1)
    assert (len(answer["results"][0]["hits"]), answer["results"][0]["more"]) == (1, True)
    answer = search.ask(core, filled["a"], "walnut", kind="task", limit=2)
    assert (len(answer["results"][0]["hits"]), answer["results"][0]["more"]) == (2, False)


def test_route_and_tool(core: Core, client: TestClient, filled: dict[str, Principal]) -> None:
    token = core.identities.issue_token(filled["a"].id, "t")[1]
    head = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/core/search?q=walnut").status_code == 401
    got = client.get("/api/core/search?q=walnut&kind=task&from=2026-01-01", headers=head).json()
    assert got["results"][0]["hits"][0]["ref"] == "T-1"
    for bad, code in (("q=%20", "no_words"), ("q=x&to=2026-13-01", "date"), ("q=x&kind=v", "kind")):
        answer = client.get(f"/api/core/search?{bad}", headers=head)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (400, code)
    tool = tools_of(core)["mvd_search"]
    answer = run_tool(core, filled["a"], tool, {"q": "walnut", "kind": "task"})
    assert answer.structured_content == got
    assert run_tool(core, filled["a"], tool, {"q": "?"}).is_error


def test_the_vault_offers_no_source(core: Core) -> None:
    assert {s.kind for s in search.sources(core)} == KINDS
